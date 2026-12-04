"""Unit tests for bio_design_loop.graph."""

from __future__ import annotations

import pytest

from bio_design_loop.graph import (
    Edge,
    Graph,
    GraphValidationError,
    LoopDidNotConverge,
    Node,
)


def test_diamond_topological_order() -> None:
    execution_log: list[str] = []

    def root_fn(ctx: dict) -> dict:
        execution_log.append("root")
        return {"a": ctx["seed"] + 1}

    def left_fn(ctx: dict) -> dict:
        execution_log.append("left")
        return {"b": ctx["a"] * 2}

    def right_fn(ctx: dict) -> dict:
        execution_log.append("right")
        return {"c": ctx["a"] + 10}

    def join_fn(ctx: dict) -> dict:
        execution_log.append("join")
        return {"d": ctx["b"] + ctx["c"]}

    graph = Graph(
        nodes=[
            Node("join", join_fn, inputs=["b", "c"], outputs=["d"]),
            Node("right", right_fn, inputs=["a"], outputs=["c"]),
            Node("left", left_fn, inputs=["a"], outputs=["b"]),
            Node("root", root_fn, inputs=["seed"], outputs=["a"]),
        ],
        initial_inputs=["seed"],
    )

    order = graph.topological_order
    assert order.index("root") < order.index("left")
    assert order.index("root") < order.index("right")
    assert order.index("left") < order.index("join")
    assert order.index("right") < order.index("join")

    result = graph.run({"seed": 5})
    assert result.context["d"] == (6 * 2) + (6 + 10)
    assert execution_log[0] == "root"
    assert execution_log[-1] == "join"


def test_true_cycle_rejected() -> None:
    with pytest.raises(GraphValidationError, match="Cycle detected"):
        Graph(
            nodes=[
                Node("a", lambda c: {"x": c["y"]}, inputs=["y"], outputs=["x"]),
                Node("b", lambda c: {"y": c["x"]}, inputs=["x"], outputs=["y"]),
            ]
        )


def test_unknown_input_rejected() -> None:
    with pytest.raises(GraphValidationError, match="unknown input 'missing_key'"):
        Graph(
            nodes=[
                Node("a", lambda c: {"x": 1}, inputs=["missing_key"], outputs=["x"]),
            ]
        )


def test_validation_errors_on_bad_contracts() -> None:
    with pytest.raises(GraphValidationError, match="at least one node"):
        Graph(nodes=[])

    with pytest.raises(GraphValidationError, match="Duplicate node"):
        Graph(
            nodes=[
                Node("dup", lambda c: {}, inputs=[], outputs=[]),
                Node("dup", lambda c: {}, inputs=[], outputs=[]),
            ]
        )

    with pytest.raises(GraphValidationError, match="max_attempts"):
        Graph(nodes=[Node("a", lambda c: {}, max_attempts=0)])

    with pytest.raises(GraphValidationError, match="unknown on_fail"):
        Graph(nodes=[Node("a", lambda c: {}, on_fail="ghost")])

    with pytest.raises(GraphValidationError, match="feed a declared back-edge"):
        Graph(
            nodes=[
                Node("a", lambda c: {}, on_fail="b"),
                Node("b", lambda c: {}),
            ]
        )

    with pytest.raises(GraphValidationError, match="points forward"):
        Graph(
            nodes=[
                Node("a", lambda c: {"x": 1}, outputs=["x"]),
                Node("b", lambda c: {"y": c["x"]}, inputs=["x"], outputs=["y"]),
            ],
            edges=[Edge("a", "b", back_edge=True)],
        )


def test_declared_back_edge_converges_and_skips_unrelated_branch() -> None:
    calls: dict[str, int] = {"design": 0, "qc": 0, "repair": 0, "side": 0}

    def design_fn(ctx: dict) -> dict:
        calls["design"] += 1
        return {"candidate": int(ctx.get("hint", 0)) + 1}

    def side_fn(ctx: dict) -> dict:
        calls["side"] += 1
        return {"side_metric": ctx["base"] * 10}

    def qc_fn(ctx: dict) -> dict:
        calls["qc"] += 1
        if ctx["candidate"] < 3:
            raise ValueError(f"candidate {ctx['candidate']} below threshold")
        return {"qc_ok": True}

    def repair_fn(ctx: dict) -> dict:
        calls["repair"] += 1
        return {"hint": ctx["candidate"]}

    def final_fn(ctx: dict) -> dict:
        return {"final": ctx["candidate"] + ctx["side_metric"]}

    graph = Graph(
        nodes=[
            Node("design", design_fn, inputs=["base"], outputs=["candidate"]),
            Node("side", side_fn, inputs=["base"], outputs=["side_metric"]),
            Node("qc", qc_fn, inputs=["candidate"], outputs=["qc_ok"], on_fail="repair"),
            Node("repair", repair_fn, inputs=["candidate"], outputs=["hint"]),
            Node(
                "final",
                final_fn,
                inputs=["candidate", "side_metric", "qc_ok"],
                outputs=["final"],
            ),
        ],
        edges=[Edge("repair", "design", back_edge=True)],
        initial_inputs=["base"],
        max_iters=4,
    )

    result = graph.run({"base": 2})
    assert result.iterations == 3
    assert result.context["candidate"] == 3
    assert result.context["final"] == 23
    assert calls == {"design": 3, "qc": 3, "repair": 2, "side": 1}
    assert result.node_attempts["design"] == 3
    assert result.node_attempts["repair"] == 2
    assert result.node_statuses["qc"] == "ok"


def test_retry_counts_and_attempt_number_exact() -> None:
    seen_attempts: list[int] = []

    def flaky_fn(ctx: dict) -> dict:
        seen_attempts.append(ctx["attempt"])
        if ctx["attempt"] < 3:
            raise RuntimeError(f"transient failure on {ctx['attempt']}")
        return {"value": "ok"}

    graph = Graph(
        nodes=[Node("flaky", flaky_fn, outputs=["value"], max_attempts=3)],
    )
    result = graph.run()
    assert seen_attempts == [1, 2, 3]
    assert result.node_attempts["flaky"] == 3
    assert result.context["value"] == "ok"
    assert [r.status for r in result.history] == ["failed", "failed", "ok"]


def test_failure_propagation_carries_original_exception() -> None:
    class SpecificBioError(RuntimeError):
        pass

    def bad_fn(ctx: dict) -> dict:
        raise SpecificBioError("bad codon table")

    graph = Graph(nodes=[Node("bad", bad_fn, max_attempts=2)])
    with pytest.raises(SpecificBioError, match="bad codon table"):
        graph.run()


def test_non_convergence_raises_with_full_history() -> None:
    def always_bad(ctx: dict) -> dict:
        raise ValueError("still invalid")

    graph = Graph(
        nodes=[
            Node("gen", lambda c: {"seq": "AAAA"}, outputs=["seq"]),
            Node("check", always_bad, inputs=["seq"], outputs=["ok"], on_fail="tweak"),
            Node("tweak", lambda c: {"nudge": c["iteration"]}, inputs=["seq"], outputs=["nudge"]),
        ],
        edges=[Edge("tweak", "gen", back_edge=True)],
        max_iters=3,
    )

    with pytest.raises(LoopDidNotConverge) as exc_info:
        graph.run()

    err = exc_info.value
    assert err.iterations == 3
    assert isinstance(err.last_error, ValueError)
    # 3 iterations: iter 1 (gen, check fail, tweak), iter 2 (gen, check fail, tweak),
    # iter 3 (gen, check fail) -> 8 records total.
    assert len(err.history) == 8
    assert [r.iteration for r in err.history] == [1, 1, 1, 2, 2, 2, 3, 3]
    assert [r.status for r in err.history] == [
        "ok",
        "failed",
        "ok",
        "ok",
        "failed",
        "ok",
        "ok",
        "failed",
    ]
