"""Unit and sibling-integration tests for bio_design_loop.adapters."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

from bio_design_loop import adapters
from bio_design_loop.adapters import (
    AdapterUnavailable,
    design_panel,
    optimize_gene,
    rank_leads,
    score_gene,
    sibling_src_path,
)
from scripts.generate_benchmark_data import generate_all


def _clear_pkg(monkeypatch: pytest.MonkeyPatch, prefix: str) -> None:
    for name in list(sys.modules):
        if name == prefix or name.startswith(f"{prefix}."):
            monkeypatch.delitem(sys.modules, name, raising=False)


def test_adapter_unavailable_carries_exact_missing_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_root = tmp_path / "missing_portfolio"
    monkeypatch.setattr(adapters, "_PORTFOLIO_ROOT", fake_root)
    monkeypatch.setattr(adapters, "sys", sys)

    # Ensure none of the sibling packages are cached or findable on sys.path.
    for pkg in ("synbio_buildcheck", "capture_tile", "ab_panning_rank"):
        _clear_pkg(monkeypatch, pkg)

    def fail_import(name: str, *args: object, **kwargs: object) -> object:
        raise ModuleNotFoundError(f"No module named '{name}'")

    monkeypatch.setattr(importlib, "import_module", fail_import)

    expected_synbio = fake_root / "synbio-buildcheck" / "src"
    with pytest.raises(AdapterUnavailable) as exc1:
        optimize_gene("MKTL", "ecoli")
    assert str(expected_synbio) in str(exc1.value)
    assert exc1.value.expected_path == expected_synbio

    with pytest.raises(AdapterUnavailable) as exc2:
        score_gene("ATGAAAACCCTG")
    assert str(expected_synbio) in str(exc2.value)

    expected_capture = fake_root / "capture-tile" / "src"
    with pytest.raises(AdapterUnavailable) as exc3:
        design_panel(tmp_path / "a.bed", tmp_path / "a.fa", "2x")
    assert str(expected_capture) in str(exc3.value)

    expected_panning = fake_root / "ab-panning-rank" / "src"
    with pytest.raises(AdapterUnavailable) as exc4:
        rank_leads(tmp_path / "counts.csv")
    assert str(expected_panning) in str(exc4.value)


def test_adapters_call_through_stub_modules_on_sys_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_src = tmp_path / "stub_src"

    # 1. synbio_buildcheck stub package
    sb_dir = stub_src / "synbio_buildcheck"
    sb_dir.mkdir(parents=True)
    (sb_dir / "__init__.py").write_text("", encoding="utf-8")
    (sb_dir / "optimizer.py").write_text(
        "CALLS = []\n"
        "def optimize_sequence(protein, host='ecoli'):\n"
        "    CALLS.append((protein, host))\n"
        "    return 'ATG' * len(protein)\n",
        encoding="utf-8",
    )
    (sb_dir / "biophysical.py").write_text(
        "from enum import Enum\n"
        "class Severity(Enum):\n"
        "    PASS = 'PASS'\n"
        "class Report:\n"
        "    def __init__(self, seq):\n"
        "        self.score = 91.5\n"
        "        self.severity = Severity.PASS\n"
        "        self.violations = []\n"
        "CALLS = []\n"
        "def score_sequence(seq):\n"
        "    CALLS.append(seq)\n"
        "    return Report(seq)\n",
        encoding="utf-8",
    )

    # 2. capture_tile stub package
    ct_dir = stub_src / "capture_tile"
    ct_dir.mkdir(parents=True)
    (ct_dir / "__init__.py").write_text("", encoding="utf-8")
    (ct_dir / "designer.py").write_text(
        "from dataclasses import dataclass\n"
        "CALLS = []\n"
        "@dataclass\n"
        "class DesignConfig:\n"
        "    tiling: str = '2x'\n"
        "@dataclass\n"
        "class DesignResult:\n"
        "    probes: list\n"
        "    mean_tm_c: float\n"
        "    tm_sd_c: float\n"
        "    coverage_fraction: float\n"
        "    mean_gc_pct: float\n"
        "    total_target_bases: int\n"
        "    covered_target_bases: int\n"
        "def design_panel(bed, fasta, config=None):\n"
        "    CALLS.append((str(bed), str(fasta), config.tiling))\n"
        "    return DesignResult([1, 2, 3], 71.5, 1.2, 1.0, 52.0, 360, 360)\n",
        encoding="utf-8",
    )

    # 3. ab_panning_rank stub package
    ap_dir = stub_src / "ab_panning_rank"
    ap_dir.mkdir(parents=True)
    (ap_dir / "__init__.py").write_text("", encoding="utf-8")
    (ap_dir / "enrichment.py").write_text(
        "CALLS = []\n"
        "def score_enrichment(df):\n"
        "    CALLS.append(len(df))\n"
        "    out = df.copy()\n"
        "    out['r3_log2fc'] = 2.5\n"
        "    out['q_value'] = 0.001\n"
        "    return out\n",
        encoding="utf-8",
    )
    (ap_dir / "developability.py").write_text(
        "def score_developability_df(df, seq_col='cdr3_aa'):\n"
        "    out = df.copy()\n"
        "    out['developability_score'] = 95.0\n"
        "    return out\n",
        encoding="utf-8",
    )
    (ap_dir / "pareto.py").write_text(
        "def select_leads(df, cdr3_col='cdr3_aa'):\n"
        "    return df.head(2)\n",
        encoding="utf-8",
    )

    for pkg in ("synbio_buildcheck", "capture_tile", "ab_panning_rank"):
        _clear_pkg(monkeypatch, pkg)
    monkeypatch.setattr(adapters, "_PORTFOLIO_ROOT", tmp_path / "nonexistent_root")
    monkeypatch.syspath_prepend(str(stub_src))

    dna = optimize_gene("MKTL", "yeast")
    assert dna == "ATGATGATGATG"
    assert sys.modules["synbio_buildcheck.optimizer"].CALLS == [("MKTL", "yeast")]

    qc = score_gene(dna)
    assert qc == {"score": 91.5, "severity": "pass", "violations": []}
    biophys_calls = sys.modules["synbio_buildcheck.biophysical"].CALLS
    assert biophys_calls == [dna]
    json.dumps(qc)

    bed_p = tmp_path / "t.bed"
    fa_p = tmp_path / "r.fa"
    panel = design_panel(bed_p, fa_p, 2.0)
    assert panel["probe_count"] == 3
    assert panel["mean_tm"] == 71.5
    assert panel["tm_sd"] == 1.2
    designer_calls = sys.modules["capture_tile.designer"].CALLS
    assert designer_calls == [(str(bed_p), str(fa_p), "2x")]
    json.dumps(panel)

    counts_csv = tmp_path / "counts.csv"
    counts_csv.write_text(
        "clone_id,cdr3_aa,round0,round1,round2,round3\n"
        "AB_1,CARAAFDYW,10,50,150,400\n"
        "AB_2,CARBBFDYW,20,60,120,240\n",
        encoding="utf-8",
    )
    leads = rank_leads(counts_csv)
    assert len(leads) == 2
    assert leads[0]["clone_id"] == "AB_1"
    assert leads[0]["developability_score"] == 95.0
    json.dumps(leads)


def test_live_sibling_capture_tile_and_ab_panning_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    paths = generate_all(data_dir, seed=42)

    capture_src = sibling_src_path("capture-tile")
    if (capture_src / "capture_tile").exists():
        _clear_pkg(monkeypatch, "capture_tile")
        panel = design_panel(paths["targets_bed"], paths["reference_fasta"], "2x")
        assert panel["probe_count"] > 0
        assert panel["coverage_fraction"] >= 0.99
        assert 50.0 < panel["mean_tm"] < 90.0
        json.dumps(panel)

    panning_src = sibling_src_path("ab-panning-rank")
    if (panning_src / "ab_panning_rank").exists():
        _clear_pkg(monkeypatch, "ab_panning_rank")
        leads = rank_leads(paths["panning_counts"])
        assert len(leads) >= 1
        assert "clone_id" in leads[0]
        json.dumps(leads)


def test_adapter_helpers_and_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert adapters._normalize_tiling("4x") == "4x"
    assert adapters._normalize_tiling("1") == "1x"
    assert adapters._normalize_tiling(1.0) == "1x"
    assert adapters._normalize_tiling(4) == "4x"
    with pytest.raises(ValueError, match="Unsupported tiling"):
        adapters._normalize_tiling("99x")

    assert adapters._to_json_safe(float("nan")) is None
    assert adapters._to_json_safe(float("inf")) is None
    assert adapters._to_json_safe((1, 2.5, True)) == [1, 2.5, True]

    class ModelObj:
        def model_dump(self) -> dict:
            return {"k": 1}

    assert adapters._to_json_safe(ModelObj()) == {"k": 1}

    # Test top-level pkg.optimize_gene and dict score_gene, plus missing entrypoints.
    stub_src = tmp_path / "stub2"
    sb_dir = stub_src / "synbio_buildcheck"
    sb_dir.mkdir(parents=True)
    (sb_dir / "__init__.py").write_text(
        "def optimize_gene(p, h):\n    return 'ATGCCC'\n"
        "def score_gene(s):\n    return {'score': 88.0, 'severity': 'PASS', 'violations': []}\n",
        encoding="utf-8",
    )
    _clear_pkg(monkeypatch, "synbio_buildcheck")
    monkeypatch.setattr(adapters, "_PORTFOLIO_ROOT", tmp_path / "missing")
    monkeypatch.syspath_prepend(str(stub_src))

    assert optimize_gene("MP", "ecoli") == "ATGCCC"
    assert score_gene("ATGCCC") == {"score": 88.0, "severity": "pass", "violations": []}

    # Empty submodules without expected entrypoints raise AdapterUnavailable.
    stub_bad = tmp_path / "stub_bad"
    sb_bad = stub_bad / "synbio_buildcheck"
    sb_bad.mkdir(parents=True)
    (sb_bad / "__init__.py").write_text("", encoding="utf-8")
    (sb_bad / "optimizer.py").write_text("X = 1\n", encoding="utf-8")
    (sb_bad / "biophysical.py").write_text("X = 1\n", encoding="utf-8")

    _clear_pkg(monkeypatch, "synbio_buildcheck")
    monkeypatch.syspath_prepend(str(stub_bad))
    with pytest.raises(AdapterUnavailable):
        optimize_gene("MP", "ecoli")
    with pytest.raises(AdapterUnavailable):
        score_gene("ATGCCC")

