"""Deterministic typed DAG orchestrator with bounded retries and back-edges."""

from __future__ import annotations

import heapq
import logging
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


class GraphValidationError(ValueError):
    """Raised when a Graph fails structural, contract, or cycle validation."""


class LoopDidNotConverge(RuntimeError):
    """Raised when a bounded repair loop exceeds max_iters without converging."""

    def __init__(
        self,
        message: str,
        *,
        history: list[AttemptRecord],
        iterations: int,
        last_error: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.history = history
        self.iterations = iterations
        self.last_error = last_error


@dataclass
class Node:
    """A single deterministic step in a biodesign workflow graph."""

    name: str
    fn: Callable[[dict[str, Any]], dict[str, Any] | None]
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    max_attempts: int = 1
    on_fail: str | None = None


@dataclass(frozen=True)
class Edge:
    """Directed dependency edge between two nodes, optionally a declared back-edge."""

    source: str
    target: str
    back_edge: bool = False


@dataclass(frozen=True)
class AttemptRecord:
    """Immutable record of a single node execution attempt."""

    iteration: int
    node: str
    attempt: int
    status: str
    outputs_keys: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "iteration": self.iteration,
            "node": self.node,
            "attempt": self.attempt,
            "status": self.status,
            "outputs_keys": list(self.outputs_keys),
            "error": self.error,
        }


@dataclass
class GraphRunResult:
    """Structured outcome of executing a Graph."""

    context: dict[str, Any]
    history: list[AttemptRecord]
    iterations: int
    executed_order: list[str]
    node_attempts: dict[str, int]
    node_statuses: dict[str, str]
    node_inputs: dict[str, dict[str, Any]]
    node_outputs: dict[str, dict[str, Any]]


class Graph:
    """Validated DAG orchestrator supporting bounded node retries and repair back-edges."""

    def __init__(
        self,
        nodes: list[Node],
        edges: list[Edge] | None = None,
        *,
        initial_inputs: Iterable[str] = (),
        max_iters: int = 5,
    ) -> None:
        self.nodes_list = list(nodes)
        self.edges = list(edges or [])
        self.initial_inputs = set(initial_inputs)
        self.max_iters = max_iters

        self._nodes: dict[str, Node] = {}
        self._node_index: dict[str, int] = {}
        self._forward_adj: dict[str, list[str]] = defaultdict(list)
        self._back_edges_from: dict[str, list[str]] = defaultdict(list)
        self._repair_only_nodes: set[str] = set()
        self._topo_order: list[str] = []

        self.validate()

    @property
    def topological_order(self) -> list[str]:
        """Return validated forward topological ordering of all node names."""
        return list(self._topo_order)

    @property
    def forward_edges(self) -> list[Edge]:
        """Return deduplicated forward edges derived from contracts and explicit edges."""
        result: list[Edge] = []
        for src in self._topo_order:
            for dst in self._forward_adj.get(src, []):
                result.append(Edge(source=src, target=dst, back_edge=False))
        return result

    @property
    def back_edges(self) -> list[Edge]:
        """Return all declared back-edges."""
        return [e for e in self.edges if e.back_edge]

    def describe(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable description of the graph."""
        all_edges = [
            {"source": e.source, "target": e.target, "back_edge": e.back_edge}
            for e in (self.forward_edges + self.back_edges)
        ]
        all_edges.sort(key=lambda item: (item["source"], item["target"], item["back_edge"]))
        return {
            "max_iters": self.max_iters,
            "initial_inputs": sorted(self.initial_inputs),
            "nodes": [
                {
                    "name": n.name,
                    "inputs": list(n.inputs),
                    "outputs": list(n.outputs),
                    "max_attempts": n.max_attempts,
                    "on_fail": n.on_fail,
                    "repair_only": n.name in self._repair_only_nodes,
                }
                for n in self.nodes_list
            ],
            "edges": all_edges,
        }

    def validate(self) -> None:
        """Validate node contracts, references, back-edges, and acyclicity."""
        if not self.nodes_list:
            raise GraphValidationError("Graph must contain at least one node.")
        if self.max_iters < 1:
            raise GraphValidationError(f"max_iters must be >= 1, got {self.max_iters}.")

        self._nodes.clear()
        self._node_index.clear()
        self._forward_adj.clear()
        self._back_edges_from.clear()
        self._repair_only_nodes.clear()

        for idx, node in enumerate(self.nodes_list):
            if not node.name:
                raise GraphValidationError("Node name cannot be empty.")
            if node.name in self._nodes:
                raise GraphValidationError(f"Duplicate node name '{node.name}'.")
            if node.max_attempts < 1:
                raise GraphValidationError(
                    f"Node '{node.name}' max_attempts must be >= 1, got {node.max_attempts}."
                )
            self._nodes[node.name] = node
            self._node_index[node.name] = idx

        producers: dict[str, list[str]] = defaultdict(list)
        all_outputs: set[str] = set()
        for node in self.nodes_list:
            for out_key in node.outputs:
                producers[out_key].append(node.name)
                all_outputs.add(out_key)

        for node in self.nodes_list:
            for inp_key in node.inputs:
                if inp_key not in self.initial_inputs and inp_key not in all_outputs:
                    raise GraphValidationError(
                        f"Node '{node.name}' references unknown input '{inp_key}'."
                    )
            if node.on_fail is not None and node.on_fail not in self._nodes:
                raise GraphValidationError(
                    f"Node '{node.name}' references unknown on_fail target '{node.on_fail}'."
                )

        back_edge_pairs: set[tuple[str, str]] = set()
        explicit_forward_pairs: set[tuple[str, str]] = set()
        for edge in self.edges:
            if edge.source not in self._nodes:
                raise GraphValidationError(f"Edge references unknown source '{edge.source}'.")
            if edge.target not in self._nodes:
                raise GraphValidationError(f"Edge references unknown target '{edge.target}'.")
            if edge.back_edge:
                back_edge_pairs.add((edge.source, edge.target))
                self._back_edges_from[edge.source].append(edge.target)
            else:
                explicit_forward_pairs.add((edge.source, edge.target))

        for src in self._back_edges_from:
            self._back_edges_from[src].sort(key=lambda name: self._node_index[name])

        # Validate on_fail targets and identify dedicated repair nodes.
        for node in self.nodes_list:
            if node.on_fail is None:
                continue
            target_name = node.on_fail
            has_repair_back_edge = bool(self._back_edges_from.get(target_name))
            has_direct_back_edge = (node.name, target_name) in back_edge_pairs
            if not (has_repair_back_edge or has_direct_back_edge):
                raise GraphValidationError(
                    f"Node '{node.name}' on_fail='{target_name}' must feed a declared back-edge."
                )
            if has_repair_back_edge and not has_direct_back_edge:
                self._repair_only_nodes.add(target_name)
                explicit_forward_pairs.add((node.name, target_name))

        forward_pairs: set[tuple[str, str]] = set(explicit_forward_pairs)
        for consumer in self.nodes_list:
            for inp_key in consumer.inputs:
                for producer_name in producers.get(inp_key, []):
                    if producer_name == consumer.name:
                        continue
                    if (producer_name, consumer.name) in back_edge_pairs:
                        continue
                    forward_pairs.add((producer_name, consumer.name))

        for src, dst in sorted(
            forward_pairs,
            key=lambda pair: (self._node_index[pair[0]], self._node_index[pair[1]]),
        ):
            if src == dst:
                raise GraphValidationError(
                    f"Self-loop detected on node '{src}' without declared back-edge."
                )
            self._forward_adj[src].append(dst)

        self._topo_order = self._kahn_toposort(forward_pairs)

        pos = {name: i for i, name in enumerate(self._topo_order)}
        for src, dst in back_edge_pairs:
            if pos[dst] > pos[src]:
                raise GraphValidationError(
                    f"Declared back-edge '{src}' -> '{dst}' points forward in topological order."
                )

    def _kahn_toposort(self, forward_pairs: set[tuple[str, str]]) -> list[str]:
        in_degree: dict[str, int] = {n.name: 0 for n in self.nodes_list}
        for _, dst in forward_pairs:
            in_degree[dst] += 1

        heap: list[tuple[int, str]] = []
        for name, deg in in_degree.items():
            if deg == 0:
                heapq.heappush(heap, (self._node_index[name], name))

        order: list[str] = []
        while heap:
            _, current = heapq.heappop(heap)
            order.append(current)
            for nxt in self._forward_adj.get(current, []):
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    heapq.heappush(heap, (self._node_index[nxt], nxt))

        if len(order) != len(self.nodes_list):
            cycle = self._find_cycle(set(self._nodes) - set(order))
            raise GraphValidationError(
                f"Cycle detected without declared back-edge: {' -> '.join(cycle)}"
            )
        return order

    def _find_cycle(self, remaining: set[str]) -> list[str]:
        state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
        parent: dict[str, str] = {}

        def dfs(node: str) -> list[str] | None:
            state[node] = 1
            for nxt in self._forward_adj.get(node, []):
                if nxt not in remaining:
                    continue
                if state.get(nxt, 0) == 1:
                    cycle = [nxt, node]
                    cur = node
                    while cur != nxt and cur in parent:
                        cur = parent[cur]
                        cycle.append(cur)
                    cycle.reverse()
                    return cycle
                if state.get(nxt, 0) == 0:
                    parent[nxt] = node
                    found = dfs(nxt)
                    if found is not None:
                        return found
            state[node] = 2
            return None

        for node in sorted(remaining, key=lambda name: self._node_index[name]):
            if state.get(node, 0) == 0:
                found = dfs(node)
                if found is not None:
                    return found
        return sorted(remaining)

    def _reachable_forward(self, start: str) -> set[str]:
        visited: set[str] = {start}
        queue: deque[str] = deque([start])
        while queue:
            cur = queue.popleft()
            for nxt in self._forward_adj.get(cur, []):
                if nxt not in visited and nxt not in self._repair_only_nodes:
                    visited.add(nxt)
                    queue.append(nxt)
        return visited

    def run(self, context: dict[str, Any] | None = None) -> GraphRunResult:
        """Execute the graph deterministically, handling retries and bounded back-edges."""
        ctx: dict[str, Any] = dict(context or {})
        forward_nodes = [n for n in self._topo_order if n not in self._repair_only_nodes]
        forward_index = {name: i for i, name in enumerate(forward_nodes)}

        history: list[AttemptRecord] = []
        executed_order: list[str] = []
        node_attempts: dict[str, int] = {}
        node_statuses: dict[str, str] = {}
        node_inputs: dict[str, dict[str, Any]] = {}
        node_outputs: dict[str, dict[str, Any]] = {}

        iteration = 1
        cursor = 0
        active_subset: set[str] | None = None

        while cursor < len(forward_nodes):
            node_name = forward_nodes[cursor]
            if (
                active_subset is not None
                and node_name not in active_subset
                and node_statuses.get(node_name) == "ok"
            ):
                cursor += 1
                continue

            node = self._nodes[node_name]
            input_snapshot = {k: ctx[k] for k in node.inputs if k in ctx}
            node_inputs[node.name] = input_snapshot

            jumped = False
            for attempt in range(1, node.max_attempts + 1):
                ctx["attempt"] = attempt
                ctx["iteration"] = iteration
                node_attempts[node.name] = node_attempts.get(node.name, 0) + 1
                logger.debug(
                    "Executing node=%s iteration=%d attempt=%d/%d",
                    node.name,
                    iteration,
                    attempt,
                    node.max_attempts,
                )
                try:
                    raw_out = node.fn(ctx)
                    out_dict = dict(raw_out) if raw_out is not None else {}
                    ctx.update(out_dict)
                    node_statuses[node.name] = "ok"
                    node_outputs[node.name] = {
                        k: ctx[k] for k in node.outputs if k in ctx
                    }
                    if not node_outputs[node.name] and out_dict:
                        node_outputs[node.name] = out_dict
                    history.append(
                        AttemptRecord(
                            iteration=iteration,
                            node=node.name,
                            attempt=attempt,
                            status="ok",
                            outputs_keys=sorted(out_dict.keys()),
                        )
                    )
                    if node.name not in executed_order:
                        executed_order.append(node.name)
                    break
                except Exception as exc:
                    err_text = f"{type(exc).__name__}: {exc}"
                    node_statuses[node.name] = "failed"
                    history.append(
                        AttemptRecord(
                            iteration=iteration,
                            node=node.name,
                            attempt=attempt,
                            status="failed",
                            error=err_text,
                        )
                    )
                    if attempt < node.max_attempts:
                        continue
                    if node.on_fail is None:
                        raise
                    if iteration >= self.max_iters:
                        raise LoopDidNotConverge(
                            f"Graph did not converge within max_iters={self.max_iters} "
                            f"at node '{node.name}': {err_text}",
                            history=history,
                            iterations=iteration,
                            last_error=exc,
                        ) from exc

                    target = self._handle_on_fail(
                        failed_node=node,
                        exc=exc,
                        iteration=iteration,
                        ctx=ctx,
                        history=history,
                        executed_order=executed_order,
                        node_attempts=node_attempts,
                        node_statuses=node_statuses,
                        node_inputs=node_inputs,
                        node_outputs=node_outputs,
                    )
                    iteration += 1
                    active_subset = self._reachable_forward(target)
                    cursor = forward_index[target]
                    jumped = True
                    break

            if not jumped:
                cursor += 1

        return GraphRunResult(
            context=ctx,
            history=history,
            iterations=iteration,
            executed_order=executed_order,
            node_attempts=node_attempts,
            node_statuses=node_statuses,
            node_inputs=node_inputs,
            node_outputs=node_outputs,
        )

    def _handle_on_fail(
        self,
        *,
        failed_node: Node,
        exc: Exception,
        iteration: int,
        ctx: dict[str, Any],
        history: list[AttemptRecord],
        executed_order: list[str],
        node_attempts: dict[str, int],
        node_statuses: dict[str, str],
        node_inputs: dict[str, dict[str, Any]],
        node_outputs: dict[str, dict[str, Any]],
    ) -> str:
        assert failed_node.on_fail is not None
        on_fail_name = failed_node.on_fail
        err_text = f"{type(exc).__name__}: {exc}"

        if on_fail_name not in self._repair_only_nodes:
            ctx["last_error"] = err_text
            ctx["failed_node"] = failed_node.name
            ctx["iteration"] = iteration
            return on_fail_name

        repair_node = self._nodes[on_fail_name]
        ctx["last_error"] = err_text
        ctx["failed_node"] = failed_node.name
        ctx["iteration"] = iteration

        repair_inputs = {k: ctx[k] for k in repair_node.inputs if k in ctx}
        node_inputs[repair_node.name] = repair_inputs
        node_attempts[repair_node.name] = node_attempts.get(repair_node.name, 0) + 1

        raw_out = repair_node.fn(ctx)
        out_dict = dict(raw_out) if raw_out is not None else {}
        ctx.update(out_dict)
        node_statuses[repair_node.name] = "ok"
        node_outputs[repair_node.name] = {
            k: ctx[k] for k in repair_node.outputs if k in ctx
        }
        if not node_outputs[repair_node.name] and out_dict:
            node_outputs[repair_node.name] = out_dict
        history.append(
            AttemptRecord(
                iteration=iteration,
                node=repair_node.name,
                attempt=1,
                status="ok",
                outputs_keys=sorted(out_dict.keys()),
            )
        )
        if repair_node.name not in executed_order:
            executed_order.append(repair_node.name)

        targets = self._back_edges_from[repair_node.name]
        return targets[0]
