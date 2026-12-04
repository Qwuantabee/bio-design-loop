"""Typer CLI for executing, inspecting, and replaying closed-loop biodesign workflows."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Annotated, Any

import typer

from .graph import Edge, Graph, GraphValidationError, LoopDidNotConverge, Node
from .provenance import RunManifest, build_manifest
from .provenance import replay as verify_manifest

logger = logging.getLogger(__name__)

app = typer.Typer(
    name="bio-design-loop",
    help="Typed deterministic DAG orchestrator for closed-loop biodesign.",
    no_args_is_help=True,
)


class DesignQCFailed(RuntimeError):
    """Raised when a synthesized DNA sequence fails the buildability QC gate."""


def _parse_protein_input(protein_arg: str | None, default_fasta: Path) -> tuple[str, Path | None]:
    """Resolve --protein as either an amino acid sequence or a FASTA path."""
    if protein_arg is None:
        if not default_fasta.exists():
            raise typer.BadParameter(
                f"Default protein FASTA not found at '{default_fasta}'. "
                "Pass --protein or run scripts/generate_benchmark_data.py --out data."
            )
        return _read_first_fasta_seq(default_fasta), default_fasta

    candidate = Path(protein_arg)
    if candidate.exists() and candidate.is_file():
        return _read_first_fasta_seq(candidate), candidate

    seq = "".join(protein_arg.strip().split()).upper()
    if not seq:
        raise typer.BadParameter("Protein sequence cannot be empty.")
    return seq, None


def _read_first_fasta_seq(path: Path) -> str:
    lines: list[str] = []
    saw_seq = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            if saw_seq:
                break
            continue
        saw_seq = True
        lines.append(line)
    seq = "".join(lines).upper()
    if not seq:
        raise ValueError(f"No sequence found in FASTA file '{path}'.")
    return seq


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    return path


def _write_dna_fasta(path: Path, header: str, seq: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wrapped = "\n".join(seq[i : i + 70] for i in range(0, len(seq), 70))
    path.write_text(f">{header}\n{wrapped}\n", encoding="utf-8")
    return path


def _load_adapters_module() -> Any:
    return import_module("bio_design_loop.adapters")


def _deterministic_codon_repair(dna_seq: str, repair_round: int) -> str:
    """Apply a deterministic synonymous third-base wobble adjustment for repair retries."""
    seq = dna_seq.upper()
    if len(seq) < 6:
        return seq
    # Standard genetic code synonymous 4-fold/2-fold safe wobble pairs to break local repeats/GC.
    synonymous_map = {
        "GCT": "GCC",
        "GCC": "GCA",
        "GCA": "GCG",
        "GCG": "GCT",
        "CCT": "CCC",
        "CCC": "CCA",
        "CCA": "CCG",
        "CCG": "CCT",
        "ACT": "ACC",
        "ACC": "ACA",
        "ACA": "ACG",
        "ACG": "ACT",
        "GTT": "GTC",
        "GTC": "GTA",
        "GTA": "GTG",
        "GTG": "GTT",
        "GGT": "GGC",
        "GGC": "GGA",
        "GGA": "GGG",
        "GGG": "GGT",
        "TTT": "TTC",
        "TTC": "TTT",
        "TAT": "TAC",
        "TAC": "TAT",
        "CAT": "CAC",
        "CAC": "CAT",
        "AAT": "AAC",
        "AAC": "AAT",
        "GAT": "GAC",
        "GAC": "GAT",
        "AAA": "AAG",
        "AAG": "AAA",
        "GAA": "GAG",
        "GAG": "GAA",
        "CAA": "CAG",
        "CAG": "CAA",
    }
    codons = [seq[i : i + 3] for i in range(0, len(seq) - (len(seq) % 3), 3)]
    stride = max(1, repair_round + 2)
    repaired = []
    for idx, codon in enumerate(codons):
        if idx > 0 and idx % stride == 0 and codon in synonymous_map:
            repaired.append(synonymous_map[codon])
        else:
            repaired.append(codon)
    tail = seq[len(codons) * 3 :]
    return "".join(repaired) + tail


def build_pipeline_graph(
    *,
    optimize_fn: Callable[[str, str], str],
    score_fn: Callable[[str], dict[str, Any]],
    panel_fn: Callable[[Path, Path, str | float | int], dict[str, Any]],
    rank_fn: Callable[[Path], list[dict[str, Any]]],
    out_dir: Path,
    max_iters: int = 4,
    min_score: float = 0.0,
) -> Graph:
    """Construct the closed-loop biodesign Graph from typed adapter callables."""

    def node_optimize(ctx: dict[str, Any]) -> dict[str, Any]:
        dna_seq = optimize_fn(ctx["protein"], ctx["host"])
        repair_round = int(ctx.get("repair_round", 0))
        if repair_round > 0:
            dna_seq = _deterministic_codon_repair(dna_seq, repair_round)
        fasta_path = _write_dna_fasta(
            out_dir / "optimized_gene.fasta",
            f"optimized_gene host={ctx['host']} repair_round={repair_round}",
            dna_seq,
        )
        return {"dna_seq": dna_seq, "dna_fasta_path": str(fasta_path)}

    def node_buildcheck(ctx: dict[str, Any]) -> dict[str, Any]:
        report = score_fn(ctx["dna_seq"])
        _write_json(out_dir / "qc_report.json", report)
        severity = str(report.get("severity", "pass")).lower()
        score_val = float(report.get("score", 1.0))
        if severity in {"fail", "error", "critical"} or score_val < min_score:
            raise DesignQCFailed(
                f"Buildcheck failed (score={score_val:.3f}, severity={severity}, "
                f"violations={report.get('violations', [])})"
            )
        return {"qc_report": report}

    def node_repair(ctx: dict[str, Any]) -> dict[str, Any]:
        next_round = int(ctx.get("repair_round", 0)) + 1
        return {
            "repair_round": next_round,
            "repair_note": (
                f"Applied synonymous wobble pass {next_round} after {ctx.get('last_error')}"
            ),
        }

    def node_panel(ctx: dict[str, Any]) -> dict[str, Any]:
        panel_report = panel_fn(Path(ctx["bed"]), Path(ctx["fasta"]), ctx["tiling"])
        _write_json(out_dir / "panel_design.json", panel_report)
        return {"panel_report": panel_report}

    def node_panning(ctx: dict[str, Any]) -> dict[str, Any]:
        ranked = rank_fn(Path(ctx["counts"]))
        _write_json(out_dir / "ranked_leads.json", ranked)
        return {"ranked_leads": ranked}

    def node_summarize(ctx: dict[str, Any]) -> dict[str, Any]:
        summary = {
            "host": ctx["host"],
            "protein_length": len(ctx["protein"]),
            "dna_length": len(ctx["dna_seq"]),
            "repair_rounds": int(ctx.get("repair_round", 0)),
            "qc_report": ctx["qc_report"],
            "panel_report": ctx["panel_report"],
            "top_leads": ctx["ranked_leads"][:5],
            "total_leads": len(ctx["ranked_leads"]),
        }
        _write_json(out_dir / "summary.json", summary)
        return {"summary": summary}

    nodes = [
        Node(
            name="optimize_gene",
            fn=node_optimize,
            inputs=["protein", "host"],
            outputs=["dna_seq", "dna_fasta_path"],
            max_attempts=1,
        ),
        Node(
            name="score_gene",
            fn=node_buildcheck,
            inputs=["dna_seq"],
            outputs=["qc_report"],
            max_attempts=1,
            on_fail="repair_design",
        ),
        Node(
            name="repair_design",
            fn=node_repair,
            inputs=["dna_seq"],
            outputs=["repair_round", "repair_note"],
            max_attempts=1,
        ),
        Node(
            name="design_panel",
            fn=node_panel,
            inputs=["bed", "fasta", "tiling"],
            outputs=["panel_report"],
            max_attempts=1,
        ),
        Node(
            name="rank_leads",
            fn=node_panning,
            inputs=["counts"],
            outputs=["ranked_leads"],
            max_attempts=1,
        ),
        Node(
            name="summarize",
            fn=node_summarize,
            inputs=["host", "protein", "dna_seq", "qc_report", "panel_report", "ranked_leads"],
            outputs=["summary"],
            max_attempts=1,
        ),
    ]
    edges = [Edge(source="repair_design", target="optimize_gene", back_edge=True)]
    return Graph(
        nodes=nodes,
        edges=edges,
        initial_inputs=["protein", "host", "bed", "fasta", "tiling", "counts"],
        max_iters=max_iters,
    )


def _format_node_table(nodes: list[dict[str, Any]]) -> str:
    headers = ("NODE", "STATUS", "ATTEMPTS", "INPUT_KEYS", "OUTPUT_KEYS")
    rows: list[tuple[str, str, str, str, str]] = []
    for entry in nodes:
        in_keys = ",".join(sorted(entry.get("input_hashes", {}).keys())) or "-"
        out_keys = ",".join(sorted(entry.get("output_hashes", {}).keys())) or "-"
        rows.append(
            (
                str(entry["name"]),
                str(entry["status"]),
                str(entry["attempts"]),
                in_keys,
                out_keys,
            )
        )
    widths = [
        max(len(headers[col]), *(len(row[col]) for row in rows)) if rows else len(headers[col])
        for col in range(5)
    ]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    lines = [fmt.format(*headers), fmt.format(*("-" * w for w in widths))]
    lines.extend(fmt.format(*row) for row in rows)
    return "\n".join(lines)


@app.callback()
def main_callback() -> None:
    """Closed-loop biodesign DAG orchestrator with cryptographic provenance."""


@app.command()
def run(
    protein: Annotated[
        str | None,
        typer.Option(
            "--protein",
            help=(
                "Protein sequence string or path to FASTA (defaults to data/target_protein.fasta)."
            ),
        ),
    ] = None,
    host: Annotated[str, typer.Option("--host", help="Target expression host.")] = "ecoli",
    bed: Annotated[
        Path, typer.Option("--bed", help="Target intervals BED.")
    ] = Path("data/targets.bed"),
    fasta: Annotated[
        Path, typer.Option("--fasta", help="Reference FASTA.")
    ] = Path("data/reference.fasta"),
    tiling: Annotated[
        str, typer.Option("--tiling", help="Probe tiling density (1x, 2x, 4x).")
    ] = "2x",
    counts: Annotated[
        Path, typer.Option("--counts", help="Panning counts CSV.")
    ] = Path("data/panning_counts.csv"),
    out: Annotated[Path, typer.Option("--out", help="Output run directory.")] = Path("runs/r1"),
    max_iters: Annotated[
        int, typer.Option("--max-iters", min=1, help="Maximum repair loop iterations.")
    ] = 4,
    min_score: Annotated[
        float, typer.Option("--min-score", help="Minimum buildability score to pass QC gate.")
    ] = 0.0,
) -> None:
    """Execute the full closed-loop biodesign graph and write manifest.json."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    protein_seq, protein_path = _parse_protein_input(protein, Path("data/target_protein.fasta"))

    adapters = _load_adapters_module()
    graph = build_pipeline_graph(
        optimize_fn=adapters.optimize_gene,
        score_fn=adapters.score_gene,
        panel_fn=adapters.design_panel,
        rank_fn=adapters.rank_leads,
        out_dir=out,
        max_iters=max_iters,
        min_score=min_score,
    )

    out.mkdir(parents=True, exist_ok=True)
    context: dict[str, Any] = {
        "protein": protein_seq,
        "host": host,
        "bed": bed.as_posix(),
        "fasta": fasta.as_posix(),
        "tiling": tiling,
        "counts": counts.as_posix(),
    }

    try:
        result = graph.run(context)
    except (LoopDidNotConverge, GraphValidationError, adapters.AdapterUnavailable) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    input_artifacts: dict[str, Path | str] = {
        "bed": bed,
        "fasta": fasta,
        "counts": counts,
    }
    if protein_path is not None:
        input_artifacts["protein_fasta"] = protein_path

    output_artifacts: dict[str, Path | str] = {
        "optimized_gene": out / "optimized_gene.fasta",
        "qc_report": out / "qc_report.json",
        "panel_design": out / "panel_design.json",
        "ranked_leads": out / "ranked_leads.json",
        "summary": out / "summary.json",
    }

    manifest = build_manifest(
        graph,
        result,
        input_artifacts=input_artifacts,
        output_artifacts=output_artifacts,
        run_dir=out,
    )
    manifest_path = manifest.write(out / "manifest.json")

    typer.echo(f"iterations: {manifest.iterations}")
    typer.echo(_format_node_table(manifest.nodes))
    typer.echo(f"manifest: {manifest_path.as_posix()}")
    typer.echo(f"manifest_hash: {manifest.manifest_hash}")


@app.command()
def inspect(
    manifest: Annotated[Path, typer.Option("--manifest", help="Path to manifest.json.")],
) -> None:
    """Inspect a run manifest and print its node execution table."""
    if not manifest.exists():
        typer.echo(f"ERROR: Manifest not found: {manifest}", err=True)
        raise typer.Exit(code=1)
    loaded = RunManifest.read(manifest)
    typer.echo(f"schema_version: {loaded.schema_version}")
    typer.echo(f"iterations: {loaded.iterations}")
    typer.echo(f"manifest_hash: {loaded.manifest_hash}")
    typer.echo(_format_node_table(loaded.nodes))


@app.command()
def replay(
    manifest: Annotated[Path, typer.Option("--manifest", help="Path to manifest.json.")],
) -> None:
    """Re-verify manifest_hash and all recorded input/output artifact SHA-256 hashes."""
    if not manifest.exists():
        typer.echo(f"ERROR: Manifest not found: {manifest}", err=True)
        raise typer.Exit(code=1)
    report = verify_manifest(manifest)
    status = "PASS" if report.passed else "FAIL"
    typer.echo(
        f"replay: {status} | checked_artifacts={report.checked_artifacts} "
        f"| manifest_hash_match={report.manifest_hash_match}"
    )
    for mismatch in report.mismatches:
        typer.echo(
            f"  MISMATCH [{mismatch['kind']}] {mismatch['target']}: "
            f"expected={mismatch['expected']} actual={mismatch['actual']}",
            err=True,
        )
    if not report.passed:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
