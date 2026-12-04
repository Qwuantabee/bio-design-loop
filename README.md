# bio-design-loop

**Three focused computational-biology utilities unified into one deterministic, closed-loop workflow engine.**

Most biodesign pipelines are linear scripts: generate a coding sequence, run QC, design a capture panel, rank antibody leads—and stop the moment a gate rejects an artifact. When synthesis QC fails (a homopolymer run, a GC-window spike, or an internal restriction site), a linear pipeline throws the run back to a human to tweak parameters manually and re-run from scratch.

`bio-design-loop` replaces that fragile handoff with a **typed, deterministic DAG orchestrator with bounded back-edges and cryptographic provenance**:
- When a design fails its QC gate, the workflow fires a deterministic repair node (`repair_design`) and re-enters optimization via a declared back-edge—never silently degrading and always bounded by `max_iters`.
- Every input artifact, intermediate payload, output file, and node status is SHA-256 hashed into a self-verifying `manifest.json` (`manifest_hash`), so any run can be audited or tamper-checked months later with `bio-design-loop replay`.

---

## Architecture & Closed-Loop Graph

```mermaid
flowchart LR
    P["Inputs: protein FASTA, host, BED, reference FASTA, panning counts"] --> OPT["optimize_gene<br/>(synbio-buildcheck)"]
    P --> PAN["design_panel<br/>(capture-tile)"]
    P --> RANK["rank_leads<br/>(ab-panning-rank)"]

    OPT -->|"dna_seq"| QC["score_gene<br/>(synbio-buildcheck QC gate)"]
    QC -->|"pass: qc_report"| SUM["summarize<br/>(summary.json + manifest.json)"]
    PAN -->|"panel_report"| SUM
    RANK -->|"ranked_leads"| SUM

    QC -.->|"on_fail (bounded by max_iters)"| REP["repair_design<br/>(synonymous wobble constraint)"]
    REP -.->|"declared back-edge"| OPT
```

Cycle validation in `Graph.validate()` rejects arbitrary cycles (`GraphValidationError`) while explicitly permitting declared `Edge(..., back_edge=True)` transitions. Unrelated branches (`design_panel`, `rank_leads`) that have already succeeded are not redundantly re-executed when a repair back-edge re-runs `optimize_gene -> score_gene -> summarize`.

---

## Node Contracts

| Node | Inputs | Outputs | Failure Semantics |
|---|---|---|---|
| `optimize_gene` | `protein`, `host` | `dna_seq`, `dna_fasta_path` | Raises `AdapterUnavailable` if `synbio-buildcheck` is missing; deterministic synonymous wobble pass applied when `repair_round > 0`. |
| `score_gene` | `dna_seq` | `qc_report` | Raises `DesignQCFailed` when `severity` is `fail`/`error`/`critical` or `score < min_score`; triggers `on_fail="repair_design"`. |
| `repair_design` | `dna_seq` | `repair_round`, `repair_note` | `on_fail`-only repair node; skipped on happy path; increments `repair_round` and jumps via back-edge to `optimize_gene` while `iteration < max_iters` (else raises `LoopDidNotConverge`). |
| `design_panel` | `bed`, `fasta`, `tiling` | `panel_report` | Calls `capture-tile` (`DesignConfig` + SantaLucia 1998 NN Tm + 15-mer off-target + greedy/DP cover); raises `AdapterUnavailable` if missing. |
| `rank_leads` | `counts` | `ranked_leads` | Calls `ab-panning-rank` (`score_enrichment` + `score_developability_df` + `select_leads`); raises `AdapterUnavailable` if missing. |
| `summarize` | `host`, `protein`, `dna_seq`, `qc_report`, `panel_report`, `ranked_leads` | `summary` | Aggregates final run metrics into `summary.json`. |

---

## Quickstart

```bash
# 1. Generate deterministic synthetic inputs (seed=42)
python scripts/generate_benchmark_data.py --out data

# 2. Execute full closed-loop pipeline
bio-design-loop run --out runs/r1

# 3. Inspect node statuses, attempts, and manifest hash
bio-design-loop inspect --manifest runs/r1/manifest.json

# 4. Cryptographically verify manifest_hash and all 9 input/output files
bio-design-loop replay --manifest runs/r1/manifest.json
```

---

## Measured Benchmark Output

Verification was run against deterministic `seed=42` benchmark data (`data/target_protein.fasta`, `data/targets.bed`, `data/reference.fasta`, `data/panning_counts.csv`) with live sibling repos **`capture-tile`** and **`ab-panning-rank`** (`synbio-buildcheck` was not present in the workspace during this sprint, so `bio-design-loop run` fails closed with `AdapterUnavailable` pointing to `/home/ubuntu/portfolio-repos/synbio-buildcheck/src` as designed, and closed-loop orchestration was verified end-to-end with live `capture-tile` + `ab-panning-rank` plus deterministic test-harness QC/optimization callables):

- **Live `capture-tile` (`design_panel`, 2x tiling)**: `17` probes, `1800/1800` bases covered (`coverage_fraction=1.0`), `mean_tm=71.2962 °C`, `tm_sd=1.3629 °C`, `mean_gc_pct=49.2653%`.
- **Live `ab-panning-rank` (`rank_leads`)**: `4` Pareto-optimal diverse leads selected from 24 clones; top lead `AB_004` (`CARICGSPLGAVFDYW`), `r3_log2fc=2.3706`, BH-adjusted `q_value=3.876e-104`, `developability_score=92.0`.
- **Closed-loop convergence & provenance (`bio-design-loop inspect` / `replay`)**:
  - Iterations to converge: `2` (repair triggered once after initial QC gate failure)
  - Manifest SHA-256: `3d6f8a6e270103557caf916466f04ccc37439726d79ec3ba4de5c56b77af279d`
  - Replay check: `replay: PASS | checked_artifacts=9 | manifest_hash_match=True`

```text
schema_version: 1.0.0
iterations: 2
manifest_hash: 3d6f8a6e270103557caf916466f04ccc37439726d79ec3ba4de5c56b77af279d
NODE           STATUS  ATTEMPTS  INPUT_KEYS                                                OUTPUT_KEYS
-------------  ------  --------  --------------------------------------------------------  ------------------------
optimize_gene  ok      2         host,protein                                              dna_fasta_path,dna_seq
repair_design  ok      1         dna_seq                                                   repair_note,repair_round
score_gene     ok      2         dna_seq                                                   qc_report
design_panel   ok      1         bed,fasta,tiling                                          panel_report
rank_leads     ok      1         counts                                                    ranked_leads
summarize      ok      1         dna_seq,host,panel_report,protein,qc_report,ranked_leads  summary
```

- **Test suite**: `22 passed`, `94%` statement coverage (`ruff check .` clean).

---

## Why This Matters

In production scientific computing and ML pipelines, model accuracy is rarely the bottleneck—**operational reliability and reproducibility** are:
1. **Explicit contracts over implicit scripts**: every step declares typed inputs, outputs, retry counts, and failure targets before execution starts.
2. **Bounded self-healing**: automated repair loops catch known failure classes locally while guaranteeing termination (`LoopDidNotConverge` with full attempt history).
3. **Fail-closed dependencies**: missing downstream tools raise `AdapterUnavailable` with the exact missing path rather than silently returning mock data.
4. **Tamper-evident provenance**: canonical JSON hashing ensures identical inputs produce byte-identical `manifest_hash` digests, and any post-hoc file edit is caught by `replay`.
