"""CLI and benchmark data generator tests."""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from bio_design_loop import cli
from scripts.generate_benchmark_data import generate_all

runner = CliRunner()


def _install_fake_adapters(monkeypatch: pytest.MonkeyPatch, *, fail_first_qc: bool = False) -> None:
    calls = {"score": 0}

    class AdapterUnavailable(RuntimeError):
        pass

    def optimize_gene(protein: str, host: str) -> str:
        # Deterministic codon mapping (3 nt per aa).
        codon_table = {"M": "ATG", "K": "AAA", "T": "ACC", "L": "CTG", "A": "GCC"}
        return "".join(codon_table.get(aa, "GGT") for aa in protein)

    def score_gene(seq: str) -> dict:
        calls["score"] += 1
        if fail_first_qc and calls["score"] == 1:
            return {"score": 0.25, "severity": "fail", "violations": ["homopolymer_risk"]}
        return {"score": 0.94, "severity": "pass", "violations": []}

    def design_panel(bed: Path, fasta: Path, tiling: float) -> dict:
        return {"probe_count": 18, "mean_tm": 62.4, "tm_sd": 1.1, "tiling": tiling}

    def rank_leads(counts: Path) -> list[dict]:
        return [{"clone_id": "AB_001", "score": 9.5}, {"clone_id": "AB_002", "score": 7.1}]

    mod = types.SimpleNamespace(
        AdapterUnavailable=AdapterUnavailable,
        optimize_gene=optimize_gene,
        score_gene=score_gene,
        design_panel=design_panel,
        rank_leads=rank_leads,
    )
    monkeypatch.setattr(cli, "_load_adapters_module", lambda: mod)


def test_cli_help() -> None:
    res = runner.invoke(cli.app, ["--help"])
    assert res.exit_code == 0
    assert "run" in res.stdout
    assert "inspect" in res.stdout
    assert "replay" in res.stdout


def test_generate_benchmark_data_deterministic(tmp_path: Path) -> None:
    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    p1 = generate_all(d1, seed=42)
    p2 = generate_all(d2, seed=42)

    assert set(p1.keys()) == {"protein_fasta", "reference_fasta", "targets_bed", "panning_counts"}
    for key in p1:
        assert p1[key].read_text(encoding="utf-8") == p2[key].read_text(encoding="utf-8")


def test_cli_run_inspect_replay_with_repair_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    generate_all(data_dir, seed=42)
    _install_fake_adapters(monkeypatch, fail_first_qc=True)

    run_dir = tmp_path / "runs" / "r1"
    res = runner.invoke(
        cli.app,
        [
            "run",
            "--protein",
            str(data_dir / "target_protein.fasta"),
            "--host",
            "ecoli",
            "--bed",
            str(data_dir / "targets.bed"),
            "--fasta",
            str(data_dir / "reference.fasta"),
            "--counts",
            str(data_dir / "panning_counts.csv"),
            "--out",
            str(run_dir),
            "--max-iters",
            "3",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "iterations: 2" in res.stdout
    manifest_path = run_dir / "manifest.json"
    assert manifest_path.exists()

    inspect_res = runner.invoke(cli.app, ["inspect", "--manifest", str(manifest_path)])
    assert inspect_res.exit_code == 0
    assert "optimize_gene" in inspect_res.stdout
    assert "repair_design" in inspect_res.stdout

    replay_res = runner.invoke(cli.app, ["replay", "--manifest", str(manifest_path)])
    assert replay_res.exit_code == 0
    assert "replay: PASS" in replay_res.stdout

    # Tamper with summary.json and ensure replay exits 1.
    summary_path = run_dir / "summary.json"
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    payload["tampered"] = True
    summary_path.write_text(json.dumps(payload), encoding="utf-8")

    bad_replay = runner.invoke(cli.app, ["replay", "--manifest", str(manifest_path)])
    assert bad_replay.exit_code == 1
    assert "replay: FAIL" in bad_replay.stdout


def test_cli_run_non_convergence_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    generate_all(data_dir, seed=42)

    class AdapterUnavailable(RuntimeError):
        pass

    mod = types.SimpleNamespace(
        AdapterUnavailable=AdapterUnavailable,
        optimize_gene=lambda p, h: "ATGAAACCC",
        score_gene=lambda s: {"score": 0.1, "severity": "fail", "violations": ["always_bad"]},
        design_panel=lambda b, f, t: {"probe_count": 5, "mean_tm": 60.0, "tm_sd": 0.5},
        rank_leads=lambda c: [{"clone_id": "AB_001", "score": 1.0}],
    )
    monkeypatch.setattr(cli, "_load_adapters_module", lambda: mod)

    res = runner.invoke(
        cli.app,
        [
            "run",
            "--protein",
            "MKTLA",
            "--host",
            "ecoli",
            "--bed",
            str(data_dir / "targets.bed"),
            "--fasta",
            str(data_dir / "reference.fasta"),
            "--counts",
            str(data_dir / "panning_counts.csv"),
            "--out",
            str(tmp_path / "runs" / "fail_run"),
            "--max-iters",
            "2",
        ],
    )
    assert res.exit_code == 1
    assert "did not converge" in res.output.lower()


def test_cli_missing_manifest_and_default_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "nope.json"
    assert runner.invoke(cli.app, ["inspect", "--manifest", str(missing)]).exit_code == 1
    assert runner.invoke(cli.app, ["replay", "--manifest", str(missing)]).exit_code == 1

    monkeypatch.chdir(tmp_path)
    generate_all(tmp_path / "data", seed=42)
    _install_fake_adapters(monkeypatch, fail_first_qc=False)

    res = runner.invoke(cli.app, ["run", "--out", str(tmp_path / "runs" / "auto")])
    assert res.exit_code == 0, res.stdout
    assert "iterations: 1" in res.stdout

