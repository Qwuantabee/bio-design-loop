"""Typed thin adapters bridging bio-design-loop to the three sibling repositories."""

from __future__ import annotations

import importlib
import math
import sys
from pathlib import Path
from typing import Any

import pandas as pd

_PORTFOLIO_ROOT = Path(__file__).resolve().parents[3]


class AdapterUnavailable(ImportError):
    """Raised when a sibling repository package cannot be imported."""

    def __init__(self, package_name: str, expected_path: Path, cause: BaseException | None = None):
        self.package_name = package_name
        self.expected_path = expected_path
        message = (
            f"Sibling adapter '{package_name}' is unavailable. "
            f"Expected source path: {expected_path}"
        )
        if cause is not None:
            message = f"{message} ({cause})"
        super().__init__(message)


def sibling_src_path(repo_name: str) -> Path:
    """Resolve ../../<repo_name>/src relative to the bio-design-loop repository root."""
    return _PORTFOLIO_ROOT / repo_name / "src"


def _import_sibling(package_name: str, repo_name: str) -> Any:
    expected_src = sibling_src_path(repo_name)
    if expected_src.exists() and str(expected_src) not in sys.path:
        sys.path.append(str(expected_src))
    try:
        return importlib.import_module(package_name)
    except ImportError as exc:
        raise AdapterUnavailable(package_name, expected_src, cause=exc) from exc


def _to_json_safe(value: Any) -> Any:
    """Convert numpy/pandas/pydantic/dataclass objects into plain JSON-safe Python values."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if hasattr(value, "item") and callable(value.item):
        return _to_json_safe(value.item())
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _to_json_safe(value.model_dump())
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_safe(v) for v in value]
    if hasattr(value, "value"):
        return _to_json_safe(value.value)
    return str(value)


def _normalize_tiling(tiling: str | float | int) -> str:
    if isinstance(tiling, str):
        cleaned = tiling.strip().lower()
        if cleaned in {"1x", "2x", "4x"}:
            return cleaned
        if cleaned in {"1", "2", "4", "1.0", "2.0", "4.0"}:
            return f"{int(float(cleaned))}x"
        raise ValueError(f"Unsupported tiling '{tiling}'; expected one of 1x, 2x, 4x.")
    num = float(tiling)
    if num <= 1.0:
        return "1x"
    if num <= 2.0:
        return "2x"
    return "4x"


def optimize_gene(protein: str, host: str) -> str:
    """Optimize codons for `protein` in `host` via synbio-buildcheck."""
    pkg = _import_sibling("synbio_buildcheck", "synbio-buildcheck")

    if hasattr(pkg, "optimize_gene"):
        result = pkg.optimize_gene(protein, host)
        return str(result)

    expected_src = sibling_src_path("synbio-buildcheck")
    try:
        optimizer_mod = importlib.import_module("synbio_buildcheck.optimizer")
    except ImportError as exc:
        raise AdapterUnavailable("synbio_buildcheck.optimizer", expected_src, cause=exc) from exc

    for fn_name in ("optimize_gene", "optimize_sequence", "optimize_codons", "optimize"):
        fn = getattr(optimizer_mod, fn_name, None)
        if callable(fn):
            out = fn(protein, host=host)
            if isinstance(out, dict):
                return str(out.get("optimized") or out.get("sequence") or out["dna"])
            if hasattr(out, "optimized"):
                return str(out.optimized)
            if hasattr(out, "sequence"):
                return str(out.sequence)
            return str(out)

    raise AdapterUnavailable(
        "synbio_buildcheck.optimizer",
        expected_src,
        cause=AttributeError("No optimize entrypoint found in synbio_buildcheck.optimizer"),
    )


def score_gene(seq: str) -> dict[str, Any]:
    """Score synthesis buildability for a DNA sequence via synbio-buildcheck."""
    pkg = _import_sibling("synbio_buildcheck", "synbio-buildcheck")

    raw_report: Any
    if hasattr(pkg, "score_gene"):
        raw_report = pkg.score_gene(seq)
    else:
        expected_src = sibling_src_path("synbio-buildcheck")
        try:
            biophys_mod = importlib.import_module("synbio_buildcheck.biophysical")
        except ImportError as exc:
            raise AdapterUnavailable(
                "synbio_buildcheck.biophysical", expected_src, cause=exc
            ) from exc

        scorer_fn = None
        for fn_name in ("score_gene", "score_sequence", "analyze_sequence", "check_sequence"):
            candidate = getattr(biophys_mod, fn_name, None)
            if callable(candidate):
                scorer_fn = candidate
                break
        if scorer_fn is None:
            raise AdapterUnavailable(
                "synbio_buildcheck.biophysical",
                expected_src,
                cause=AttributeError(
                    "No scoring entrypoint found in synbio_buildcheck.biophysical"
                ),
            )
        raw_report = scorer_fn(seq)

    if isinstance(raw_report, dict):
        return {
            "score": float(raw_report.get("score", 0.0)),
            "severity": str(_to_json_safe(raw_report.get("severity", "pass"))).lower(),
            "violations": _to_json_safe(list(raw_report.get("violations", []))),
        }

    score_val = float(getattr(raw_report, "score", 0.0))
    sev_raw = getattr(raw_report, "severity", "pass")
    severity = str(_to_json_safe(sev_raw)).lower()
    violations = _to_json_safe(list(getattr(raw_report, "violations", [])))
    return {
        "score": score_val,
        "severity": severity,
        "violations": violations,
    }


def design_panel(
    bed: str | Path,
    fasta: str | Path,
    tiling: str | float | int = "2x",
) -> dict[str, Any]:
    """Design a 120-mer hybrid-capture probe panel via capture-tile."""
    _import_sibling("capture_tile", "capture-tile")
    expected_src = sibling_src_path("capture-tile")
    try:
        designer_mod = importlib.import_module("capture_tile.designer")
    except ImportError as exc:
        raise AdapterUnavailable("capture_tile.designer", expected_src, cause=exc) from exc

    tiling_str = _normalize_tiling(tiling)
    cfg = designer_mod.DesignConfig(tiling=tiling_str)
    result = designer_mod.design_panel(Path(bed), Path(fasta), config=cfg)

    return {
        "probe_count": int(len(result.probes)),
        "mean_tm": round(float(result.mean_tm_c), 4),
        "tm_sd": round(float(result.tm_sd_c), 4),
        "coverage_fraction": round(float(result.coverage_fraction), 6),
        "mean_gc_pct": round(float(result.mean_gc_pct), 4),
        "total_target_bases": int(result.total_target_bases),
        "covered_target_bases": int(result.covered_target_bases),
    }


def rank_leads(counts: str | Path) -> list[dict[str, Any]]:
    """Score panning enrichment, developability, and select Pareto leads via ab-panning-rank."""
    _import_sibling("ab_panning_rank", "ab-panning-rank")
    expected_src = sibling_src_path("ab-panning-rank")
    try:
        enrichment_mod = importlib.import_module("ab_panning_rank.enrichment")
        dev_mod = importlib.import_module("ab_panning_rank.developability")
        pareto_mod = importlib.import_module("ab_panning_rank.pareto")
    except ImportError as exc:
        raise AdapterUnavailable("ab_panning_rank", expected_src, cause=exc) from exc

    counts_df = pd.read_csv(Path(counts))
    scored = enrichment_mod.score_enrichment(counts_df)

    seq_col = "aa_seq" if "aa_seq" in scored.columns else "cdr3_aa"
    if seq_col in scored.columns:
        scored = dev_mod.score_developability_df(scored, seq_col=seq_col)

    cdr3_col = "cdr3_aa" if "cdr3_aa" in scored.columns else seq_col
    leads_df = pareto_mod.select_leads(scored, cdr3_col=cdr3_col)

    records = leads_df.to_dict(orient="records")
    return [_to_json_safe(row) for row in records]
