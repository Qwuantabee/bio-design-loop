"""Cryptographic provenance, canonical manifest serialization, and replay verification."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

from .graph import Graph, GraphRunResult

SCHEMA_VERSION = "1.0.0"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Path):
        return obj.as_posix()
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def sha256_file(path: Path | str) -> str:
    """Compute the SHA-256 hex digest of a file using fixed-size binary reads."""
    file_path = Path(path)
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def hash_payload(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical JSON."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=_json_default,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class NodeManifestRecord:
    """Deterministic per-node execution and hash record inside RunManifest."""

    name: str
    status: str
    attempts: int
    input_hashes: dict[str, str]
    output_hashes: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "attempts": self.attempts,
            "input_hashes": dict(sorted(self.input_hashes.items())),
            "output_hashes": dict(sorted(self.output_hashes.items())),
        }


@dataclass
class RunManifest:
    """Self-verifying deterministic run manifest."""

    schema_version: str
    graph: dict[str, Any]
    execution_order: list[str]
    iterations: int
    nodes: list[dict[str, Any]]
    input_artifacts: dict[str, str] = field(default_factory=dict)
    output_artifacts: dict[str, str] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    manifest_hash: str = ""

    def body_dict(self) -> dict[str, Any]:
        """Return the manifest payload covered by manifest_hash."""
        return {
            "schema_version": self.schema_version,
            "graph": self.graph,
            "execution_order": list(self.execution_order),
            "iterations": self.iterations,
            "nodes": list(self.nodes),
            "input_artifacts": dict(sorted(self.input_artifacts.items())),
            "output_artifacts": dict(sorted(self.output_artifacts.items())),
            "history": list(self.history),
        }

    def compute_hash(self) -> str:
        """Compute canonical SHA-256 over the manifest body."""
        return hash_payload(self.body_dict())

    def finalize(self) -> RunManifest:
        """Compute and populate manifest_hash."""
        self.manifest_hash = self.compute_hash()
        return self

    def to_dict(self) -> dict[str, Any]:
        """Serialize full manifest including manifest_hash."""
        payload = self.body_dict()
        payload["manifest_hash"] = self.manifest_hash
        return payload

    def write(self, path: Path | str) -> Path:
        """Write canonical manifest JSON to disk."""
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.manifest_hash:
            self.finalize()
        out_path.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
        return out_path

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunManifest:
        """Load RunManifest from a parsed JSON dictionary."""
        return cls(
            schema_version=str(data["schema_version"]),
            graph=dict(data["graph"]),
            execution_order=list(data["execution_order"]),
            iterations=int(data["iterations"]),
            nodes=list(data["nodes"]),
            input_artifacts=dict(data.get("input_artifacts", {})),
            output_artifacts=dict(data.get("output_artifacts", {})),
            history=list(data.get("history", [])),
            manifest_hash=str(data.get("manifest_hash", "")),
        )

    @classmethod
    def read(cls, path: Path | str) -> RunManifest:
        """Read RunManifest from a JSON file."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)


@dataclass(frozen=True)
class ReplayReport:
    """Result of verifying a manifest and all its recorded artifacts."""

    passed: bool
    manifest_path: str
    expected_manifest_hash: str
    actual_manifest_hash: str
    manifest_hash_match: bool
    checked_artifacts: int
    mismatches: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "manifest_path": self.manifest_path,
            "expected_manifest_hash": self.expected_manifest_hash,
            "actual_manifest_hash": self.actual_manifest_hash,
            "manifest_hash_match": self.manifest_hash_match,
            "checked_artifacts": self.checked_artifacts,
            "mismatches": list(self.mismatches),
        }


def _normalize_artifact_map(
    artifacts: dict[str, Path | str] | None,
    *,
    run_dir: Path | None,
) -> dict[str, str]:
    if not artifacts:
        return {}
    result: dict[str, str] = {}
    resolved_run_dir = run_dir.resolve() if run_dir is not None else None
    for _, raw_path in sorted(artifacts.items()):
        path = Path(raw_path)
        key = path.as_posix()
        if resolved_run_dir is not None:
            try:
                rel = path.resolve().relative_to(resolved_run_dir)
                key = rel.as_posix()
            except ValueError:
                key = path.as_posix()
        result[key] = sha256_file(path)
    return result


def build_manifest(
    graph: Graph,
    result: GraphRunResult,
    *,
    input_artifacts: dict[str, Path | str] | None = None,
    output_artifacts: dict[str, Path | str] | None = None,
    run_dir: Path | str | None = None,
) -> RunManifest:
    """Build a deterministic, finalized RunManifest from a graph and its run result."""
    base_dir = Path(run_dir) if run_dir is not None else None
    in_art_hashes = _normalize_artifact_map(input_artifacts, run_dir=base_dir)
    out_art_hashes = _normalize_artifact_map(output_artifacts, run_dir=base_dir)

    node_records: list[dict[str, Any]] = []
    for node_name in result.executed_order:
        inp_map = result.node_inputs.get(node_name, {})
        out_map = result.node_outputs.get(node_name, {})
        inp_hashes = {k: hash_payload(v) for k, v in sorted(inp_map.items())}
        out_hashes = {k: hash_payload(v) for k, v in sorted(out_map.items())}
        rec = NodeManifestRecord(
            name=node_name,
            status=result.node_statuses.get(node_name, "unknown"),
            attempts=result.node_attempts.get(node_name, 0),
            input_hashes=inp_hashes,
            output_hashes=out_hashes,
        )
        node_records.append(rec.to_dict())

    manifest = RunManifest(
        schema_version=SCHEMA_VERSION,
        graph=graph.describe(),
        execution_order=list(result.executed_order),
        iterations=result.iterations,
        nodes=node_records,
        input_artifacts=in_art_hashes,
        output_artifacts=out_art_hashes,
        history=[rec.to_dict() for rec in result.history],
    )
    return manifest.finalize()


def _resolve_artifact_path(artifact_key: str, manifest_dir: Path) -> Path:
    candidate = Path(artifact_key)
    if candidate.is_absolute():
        return candidate
    rel_candidate = manifest_dir / candidate
    if rel_candidate.exists():
        return rel_candidate
    return candidate


def replay(manifest_path: Path | str) -> ReplayReport:
    """Re-derive manifest_hash and every artifact file hash, returning a diff report."""
    m_path = Path(manifest_path)
    manifest = RunManifest.read(m_path)
    actual_manifest_hash = manifest.compute_hash()
    manifest_hash_match = actual_manifest_hash == manifest.manifest_hash

    mismatches: list[dict[str, str]] = []
    if not manifest_hash_match:
        mismatches.append(
            {
                "target": "manifest_hash",
                "kind": "manifest_hash",
                "expected": manifest.manifest_hash,
                "actual": actual_manifest_hash,
            }
        )

    checked = 0
    manifest_dir = m_path.parent
    combined_artifacts = [
        *sorted(manifest.input_artifacts.items()),
        *sorted(manifest.output_artifacts.items()),
    ]
    for artifact_key, expected_hash in combined_artifacts:
        checked += 1
        resolved = _resolve_artifact_path(artifact_key, manifest_dir)
        if not resolved.exists():
            mismatches.append(
                {
                    "target": artifact_key,
                    "kind": "missing_file",
                    "expected": expected_hash,
                    "actual": "<missing>",
                }
            )
            continue
        actual_hash = sha256_file(resolved)
        if actual_hash != expected_hash:
            mismatches.append(
                {
                    "target": artifact_key,
                    "kind": "hash_mismatch",
                    "expected": expected_hash,
                    "actual": actual_hash,
                }
            )

    return ReplayReport(
        passed=(manifest_hash_match and len(mismatches) == 0),
        manifest_path=m_path.as_posix(),
        expected_manifest_hash=manifest.manifest_hash,
        actual_manifest_hash=actual_manifest_hash,
        manifest_hash_match=manifest_hash_match,
        checked_artifacts=checked,
        mismatches=mismatches,
    )
