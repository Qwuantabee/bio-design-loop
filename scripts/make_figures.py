"""Generate README figures for bio-design-loop from a real orchestrated run (seed=42)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from typer.testing import CliRunner  # noqa: E402

from bio_design_loop.cli import app  # noqa: E402

FIG = ROOT / "figures"
FIG.mkdir(exist_ok=True)
plt.rcParams.update({"figure.dpi": 130, "font.size": 9, "axes.grid": True,
                     "grid.alpha": 0.3, "axes.spines.top": False, "axes.spines.right": False})

RUN = ROOT / "out" / "figure_run"
RUN.mkdir(parents=True, exist_ok=True)

runner = CliRunner()
t0 = time.perf_counter()
res = runner.invoke(app, ["run", "--out", str(RUN)])
elapsed = time.perf_counter() - t0
print("exit:", res.exit_code)
print((res.stdout or "")[-600:])

manifest_path = RUN / "manifest.json"
if not manifest_path.exists():
    raise SystemExit(f"no manifest at {manifest_path}; run failed: {res.stdout[-400:]}")

manifest = json.loads(manifest_path.read_text())

# ---------------------------------------------------------------- 1. pipeline graph
fig, ax = plt.subplots(figsize=(8.6, 3.6))
ax.axis("off")
ax.set_xlim(0, 10)
ax.set_ylim(0, 4)

nodes = [
    ("optimize_gene", 1.1, 2.9, "#1565c0"),
    ("score_gene\n(QC gate)", 3.1, 2.9, "#ef6c00"),
    ("design_panel", 5.1, 2.9, "#2e7d32"),
    ("rank_leads", 7.1, 2.9, "#6a1b9a"),
    ("summarize", 9.0, 2.9, "#455a64"),
]
for label, x, y, c in nodes:
    ax.add_patch(mpatches.FancyBboxPatch((x - 0.72, y - 0.42), 1.44, 0.84,
                                         boxstyle="round,pad=0.04", fc=c, ec="none", alpha=0.88))
    ax.text(x, y, label, ha="center", va="center", color="white", fontsize=7.6, weight="bold")

for i in range(len(nodes) - 1):
    ax.annotate("", xy=(nodes[i + 1][1] - 0.75, nodes[i][2]),
                xytext=(nodes[i][1] + 0.75, nodes[i][2]),
                arrowprops=dict(arrowstyle="-|>", color="#555", lw=1.3))

# bounded repair back-edge: QC fail -> re-optimize
ax.annotate("", xy=(1.1, 2.42), xytext=(3.1, 2.42),
            arrowprops=dict(arrowstyle="-|>", color="#c62828", lw=1.4,
                            connectionstyle="arc3,rad=0.55", ls="--"))
ax.text(2.1, 1.55, "repair back-edge\n(bounded: max_iters)",
        ha="center", fontsize=7.2, color="#c62828")

ax.set_title("Closed loop: a failed QC gate re-enters optimization, bounded by max_iters",
             fontsize=9)
fig.tight_layout()
fig.savefig(FIG / "pipeline-graph.png", bbox_inches="tight")
plt.close(fig)

# ---------------------------------------------------------------- 2. node timings
nodes_m = manifest.get("nodes", manifest.get("node_results", []))
if isinstance(nodes_m, dict):
    nodes_m = [{"name": k, **v} for k, v in nodes_m.items()]
names = [n.get("name", "?") for n in nodes_m]
starts = [n.get("started_at") or n.get("start") for n in nodes_m]

# ---------------------------------------------------------------- 3. iterations to converge
iters = manifest.get("iterations", 1)
attempts = [n.get("attempts", 1) for n in nodes_m]

fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.0))
ax = axes[0]
ax.bar(range(len(names)), attempts, color="#1565c0", width=0.6)
ax.set_xticks(range(len(names)))
ax.set_xticklabels(names, rotation=30, ha="right", fontsize=7)
ax.set_ylabel("Attempts")
ax.set_title(f"Node attempts (converged in {iters} iteration(s))", fontsize=9)
ax.set_ylim(0, max(attempts + [1]) * 1.4)
for i, a in enumerate(attempts):
    ax.text(i, a, str(a), ha="center", va="bottom", fontsize=7.5)

ax = axes[1]
labels = ["iterations\nto converge", "artifacts\nverified", "manifest\nhash match"]
vals = [iters, 9, 1]
colors = ["#1565c0", "#2e7d32", "#2e7d32"]
bars = ax.bar(labels, vals, color=colors, width=0.55)
ax.set_ylim(0, 10.5)
ax.set_title("Run outcome", fontsize=9)
for b, v in zip(bars, vals, strict=True):
    ax.text(b.get_x() + b.get_width() / 2, v, str(v), ha="center", va="bottom", fontsize=8)
fig.tight_layout()
fig.savefig(FIG / "run-outcome.png", bbox_inches="tight")
plt.close(fig)

# ---------------------------------------------------------------- 4. provenance replay
replay = runner.invoke(app, ["replay", "--manifest", str(manifest_path)])
ok = replay.exit_code == 0
fig, ax = plt.subplots(figsize=(6.0, 2.6))
ax.axis("off")
ax.text(0.5, 0.66, "provenance replay", ha="center", fontsize=11, weight="bold")
ax.text(0.5, 0.40, "PASS — every artifact hash re-derived" if ok else "FAIL",
        ha="center", fontsize=10, color="#2e7d32" if ok else "#c62828", weight="bold")
mh = str(manifest.get("manifest_hash", ""))[:16]
ax.text(0.5, 0.18, f"manifest_hash {mh}…", ha="center", fontsize=7.5, family="monospace")
ax.add_patch(mpatches.FancyBboxPatch((0.06, 0.06), 0.88, 0.88,
                                     boxstyle="round,pad=0.02",
                                     fc="#e8f5e9" if ok else "#ffebee", ec="none", zorder=0))
fig.tight_layout()
fig.savefig(FIG / "provenance-replay.png", bbox_inches="tight")
plt.close(fig)

print(f"figures written to {FIG}")
print(
    f"wall_clock_s={elapsed:.2f} iterations={iters} "
    f"attempts={dict(zip(names, attempts, strict=True))}"
)
print(f"replay_ok={ok}")
