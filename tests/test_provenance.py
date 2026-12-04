"""Unit tests for bio_design_loop.provenance."""

from __future__ import annotations

import json
from pathlib import Path

from bio_design_loop.graph import Graph, Node
from bio_design_loop.provenance import (
    RunManifest,
    build_manifest,
    hash_payload,
    replay,
    sha256_file,
)


def _sample_graph(out_dir: Path) -> Graph:
    def step_a(ctx: dict) -> dict:
        out_file = out_dir / "gene.txt"
        out_file.write_text(f"ATG-{ctx['seed']}\n", encoding="utf-8")
        return {"seq": f"ATG-{ctx['seed']}", "gene_file": str(out_file)}

    def step_b(ctx: dict) -> dict:
        summary_file = out_dir / "summary.json"
        payload = {"length": len(ctx["seq"]), "seq": ctx["seq"]}
        summary_file.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        return {"summary": payload}

    return Graph(
        nodes=[
            Node("step_a", step_a, inputs=["seed"], outputs=["seq", "gene_file"]),
            Node("step_b", step_b, inputs=["seq"], outputs=["summary"]),
        ],
        initial_inputs=["seed"],
    )


def test_hash_payload_canonical_key_order() -> None:
    h1 = hash_payload({"b": 2, "a": {"y": 1, "x": 0}})
    h2 = hash_payload({"a": {"x": 0, "y": 1}, "b": 2})
    assert h1 == h2
    assert len(h1) == 64


def test_manifest_hash_stability_across_reruns(tmp_path: Path) -> None:
    in_file = tmp_path / "input.fasta"
    in_file.write_text(">p1\nMKTLL\n", encoding="utf-8")

    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"
    run1.mkdir()
    run2.mkdir()

    g1 = _sample_graph(run1)
    res1 = g1.run({"seed": 7})
    m1 = build_manifest(
        g1,
        res1,
        input_artifacts={"in": in_file},
        output_artifacts={"gene": run1 / "gene.txt", "summary": run1 / "summary.json"},
        run_dir=run1,
    )
    m1.write(run1 / "manifest.json")

    g2 = _sample_graph(run2)
    res2 = g2.run({"seed": 7})
    m2 = build_manifest(
        g2,
        res2,
        input_artifacts={"in": in_file},
        output_artifacts={"gene": run2 / "gene.txt", "summary": run2 / "summary.json"},
        run_dir=run2,
    )
    m2.write(run2 / "manifest.json")

    # Note: step_a output includes run_dir-dependent gene_file path if in node_outputs;
    # check replay on both and compare canonical manifest when outputs are identical.
    assert replay(run1 / "manifest.json").passed is True
    assert replay(run2 / "manifest.json").passed is True
    assert m1.output_artifacts == m2.output_artifacts
    assert sha256_file(run1 / "gene.txt") == sha256_file(run2 / "gene.txt")


def test_manifest_hash_identical_for_pure_outputs(tmp_path: Path) -> None:
    def make_run(target_dir: Path) -> RunManifest:
        target_dir.mkdir(parents=True, exist_ok=True)

        def write_artifact(ctx: dict) -> dict:
            (target_dir / "result.txt").write_text(f"val={ctx['x']}\n", encoding="utf-8")
            return {"val": ctx["x"] * 2}

        graph = Graph(
            nodes=[Node("compute", write_artifact, inputs=["x"], outputs=["val"])],
            initial_inputs=["x"],
        )
        res = graph.run({"x": 21})
        manifest = build_manifest(
            graph,
            res,
            output_artifacts={"result": target_dir / "result.txt"},
            run_dir=target_dir,
        )
        manifest.write(target_dir / "manifest.json")
        return manifest

    m1 = make_run(tmp_path / "r1")
    m2 = make_run(tmp_path / "r2")
    assert m1.manifest_hash == m2.manifest_hash


def test_replay_detects_output_file_tamper_and_missing(tmp_path: Path) -> None:
    run_dir = tmp_path / "r1"
    run_dir.mkdir()
    graph = _sample_graph(run_dir)
    res = graph.run({"seed": 11})
    manifest = build_manifest(
        graph,
        res,
        output_artifacts={"gene": run_dir / "gene.txt", "summary": run_dir / "summary.json"},
        run_dir=run_dir,
    )
    m_path = manifest.write(run_dir / "manifest.json")

    assert replay(m_path).passed is True

    # Tamper with one output file.
    (run_dir / "gene.txt").write_text("ATG-999\n", encoding="utf-8")
    tamper_report = replay(m_path)
    assert tamper_report.passed is False
    assert tamper_report.manifest_hash_match is True
    assert any(
        m["kind"] == "hash_mismatch" and m["target"] == "gene.txt"
        for m in tamper_report.mismatches
    )

    # Delete output file.
    (run_dir / "gene.txt").unlink()
    missing_report = replay(m_path)
    assert missing_report.passed is False
    assert any(
        m["kind"] == "missing_file" and m["target"] == "gene.txt"
        for m in missing_report.mismatches
    )


def test_manifest_hash_covers_node_status(tmp_path: Path) -> None:
    run_dir = tmp_path / "r_tamper"
    run_dir.mkdir()
    graph = _sample_graph(run_dir)
    res = graph.run({"seed": 3})
    manifest = build_manifest(
        graph,
        res,
        output_artifacts={"gene": run_dir / "gene.txt"},
        run_dir=run_dir,
    )
    m_path = manifest.write(run_dir / "manifest.json")
    original_hash = manifest.manifest_hash

    raw = json.loads(m_path.read_text(encoding="utf-8"))
    raw["nodes"][0]["status"] = "failed"
    m_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    report = replay(m_path)
    assert report.passed is False
    assert report.manifest_hash_match is False
    assert report.expected_manifest_hash == original_hash
    assert report.actual_manifest_hash != original_hash
