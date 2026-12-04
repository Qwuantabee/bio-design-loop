# bio-design-loop

**Run a design pipeline that retries itself instead of handing failures back to a human.**

## What this does, in plain English

Most bioinformatics tools stop at "here is a score." The expensive part in real work is what happens *after* the score: a designed gene fails its own quality check, so somebody has to notice, decide what to change, and start over. Do that by hand a hundred times and you have a pipeline that runs at human speed with human mistakes.

This is the piece that closes that loop. It chains the three design tools — optimize a gene, check it, design a panel, rank leads — as an explicit graph where a failed check sends work *back* to the step that can fix it, with a hard cap so it cannot spin forever. Every artifact gets a hash, so months later you can prove exactly what inputs produced a result.

## Who this is for

| If you are... | This gets you... |
| :--- | :--- |
| Running a design-build-test cycle | Failures repaired automatically, not queued for a human |
| A lab with an audit requirement | Cryptographic proof of what produced each result |
| An ML/data engineer joining a bio team | Familiar pipeline semantics: DAG, retries, manifests |
| Anyone who has debugged "which run made this file?" | A manifest that answers it exactly |

## The problem it solves

Pipelines are usually written as a straight line. When step 3 fails, everything downstream is wasted and a person re-runs the whole thing by hand. That is tolerable once. It is not tolerable as a nightly job.

The alternative is to make "failed its own check" a normal, expected event that the graph handles:

![Pipeline graph](figures/pipeline-graph.png)

A QC failure feeds back to `optimize_gene` with the offending constraint tightened — and `max_iters` guarantees termination. This is the same shape as a retry loop in any production system, applied to sequence design.

## What a run actually produces

One real end-to-end run against the live sibling packages (`seed=42`):

| Node | Attempts | Inputs | Outputs |
| :--- | ---: | :--- | :--- |
| `optimize_gene` | 1 | protein, host | `dna_seq`, `dna_fasta_path` |
| `score_gene` | 1 | `dna_seq` | `qc_report` |
| `design_panel` | 1 | bed, fasta, tiling | `panel_report` |
| `rank_leads` | 1 | counts | `ranked_leads` |
| `summarize` | 1 | all of the above | `summary` |

![Run outcome](figures/run-outcome.png)

**Converged in 1 iteration** — the first optimized gene passed QC, so the repair back-edge never fired. That is the happy path; the tests cover the unhappy one by forcing a QC failure and asserting the loop repairs and re-converges.

## Provenance: the part that makes it auditable

Every run writes a `manifest.json`. Every artifact is hashed. `replay` re-derives all of them and fails loudly if anything changed.

![Provenance replay](figures/provenance-replay.png)

| Property | Implementation |
| :--- | :--- |
| Artifact identity | SHA-256 over file bytes |
| Payload identity | Canonical JSON, sorted keys, then SHA-256 |
| Manifest integrity | `manifest_hash` covers node results, so editing a status changes the hash |
| Tamper detection | `replay` reports which artifact no longer matches |

That is the difference between "I think this is the run that produced the file" and knowing it.

## Architecture

```mermaid
flowchart LR
    P[protein + host] --> O[graph.py<br/>topological run]
    O --> N1[optimize_gene]
    N1 --> N2[score_gene QC]
    N2 -->|PASS| N3[design_panel]
    N2 -->|FAIL| N1
    N3 --> N4[rank_leads]
    N4 --> N5[summarize]
    N5 --> M[provenance.py<br/>manifest + hashes]
```

`adapters.py` is deliberately thin: it calls the three sibling packages through their public functions and raises `AdapterUnavailable` with the exact missing path if one is absent — it never silently degrades or returns fake data.

## Quickstart

```bash
pip install -e ".[dev]"

bio-design-loop run     --out runs/r1        # execute the full graph
bio-design-loop inspect --manifest runs/r1/manifest.json
bio-design-loop replay  --manifest runs/r1/manifest.json   # exits 1 on tamper
```

## Reproducing every number here

```bash
python scripts/generate_benchmark_data.py --out data   # seed=42, offline
python scripts/make_figures.py                         # regenerates figures/
python -m pytest -q --cov=src --cov-report=term-missing
```

| Claim | Source |
| :--- | :--- |
| 5 nodes, 1 iteration to converge | `bio-design-loop run` stdout + manifest |
| Replay PASS, 9 artifacts verified | `bio-design-loop replay` output |
| 22 tests, 94% coverage | `pytest --cov=src` |

## Conclusions

**What this demonstrates.** Typed node contracts (declared inputs and outputs, enforced), bounded repair back-edges with a proven termination guarantee, cycle detection that permits exactly the loops you declared and rejects the ones you did not, and SHA-256 provenance with verified replay. These are the properties that separate a pipeline from a pile of scripts, and they are the same properties any production data system needs.

**What it is honest about.** The repair loop is simple: it re-runs with tightened constraints, it does not do sophisticated search over *which* constraint to relax. The manifest proves what happened; it does not prove the design was good. And the adapter layer needs the three sibling repos present — a standalone install will correctly refuse to run rather than pretend.

**What would come next.** Parallel node execution for independent branches, a richer repair policy (choose the cheapest constraint to relax based on failure history), and persistent run history so you can diff two design campaigns.

## Limits

- `max_iters` bounds iterations count, not wall-clock; a pathological node still needs its own timeout.
- The manifest records hashes, not sizes or timestamps, so two byte-identical artifacts from different runs are intentionally indistinguishable.
- Adapters are coupled to the sibling packages' current public functions; a breaking change there surfaces as `AdapterUnavailable`, not silent wrong data.

## License

MIT
