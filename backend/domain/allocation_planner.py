"""Pure allocation rules for two (or more) concurrent darkroom classes.

The planner never touches the database.  It turns the current per-room,
per-batch prediction snapshots into a bipartite matching problem:

* a class/request receives at most one serial;
* a physical serial is assigned to at most one request;
* only predictions whose conservative fog bound
  ``predicted_fog + training_rmse <= FOG_LIMIT`` are eligible;
* coverage (as many classes as possible) is the first objective;
* among maximum-coverage matchings, class-size-weighted fog margin is
  maximised, so the larger class gets the stronger remaining margin whenever
  the assignment graph allows it.

The narrative fixture is the constrained case: the small class has only the
contested serial, while the large class also has a barely-qualified alternate.
Maximum coverage therefore forces the contested serial to the small class and
the alternate to the large class.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable

FOG_LIMIT = Decimal("0.050")
MARGIN_SCALE = 1_000_000
# Coverage is lexicographically more important than every margin term.
COVERAGE_REWARD = 10**12

REASON_UNKNOWN_ROOM = "unknown_room"
REASON_UNKNOWN_PAPER = "unknown_paper_batch"
REASON_NO_COMPATIBLE_FILTER = "no_compatible_filter"
REASON_NO_EFFECTIVE_PREDICTION = "no_effective_prediction"
REASON_NOT_QUALIFIED = "no_qualified_filter"
REASON_CONTESTED = "contested_serial_unassigned"
REASON_WITHDRAWN_SUPERSEDED = "meter_reading_superseded"
REASON_CLAIMED_RECHECK = "claimed_pending_retest"

REASON_TEXT = {
    REASON_UNKNOWN_ROOM: "暗房不存在",
    REASON_UNKNOWN_PAPER: "相纸批次不存在",
    REASON_NO_COMPATIBLE_FILTER: "本房灯框没有可分配的红滤片序号",
    REASON_NO_EFFECTIVE_PREDICTION: "没有本房本批相纸的有效预测",
    REASON_NOT_QUALIFIED: "现有滤片的保守增雾预测均未过线",
    REASON_CONTESTED: "合格序号已分给其他班级",
    REASON_WITHDRAWN_SUPERSEDED: "原测光读数被晚到记录顶掉，未领分片已撤回重分",
    REASON_CLAIMED_RECHECK: "滤片已领取，保留原班并等待复测",
}


def margin_units(margin: Decimal | float | int | None) -> int:
    """Represent a six-decimal margin as an exact integer optimisation weight."""
    if margin is None:
        return 0
    value = Decimal(str(margin))
    return int((value * MARGIN_SCALE).to_integral_value(rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class AllocationRequest:
    id: Any
    key: str
    room: str
    class_size: int = 1
    priority: int = 0
    order: int = 0

    @property
    def weight(self) -> int:
        # Class size is the stated fairness signal.  Explicit priority is a
        # small additional tie/ordering signal, never larger than one student.
        return max(1, int(self.class_size)) + max(0, int(self.priority))


@dataclass(frozen=True)
class AllocationEdge:
    request_id: Any
    serial: str
    qualified: bool
    margin: Decimal | None = None
    predicted_fog: Decimal | None = None
    training_rmse: Decimal | None = None
    fog_limit: Decimal = FOG_LIMIT
    observation_id: int | None = None
    reason: str | None = None

    @property
    def margin_value(self) -> Decimal:
        return self.margin if self.margin is not None else Decimal(0)


@dataclass
class _Edge:
    to: int
    rev: int
    cap: int
    cost: int
    request_id: Any | None = None
    serial: str | None = None


class _MinCostFlow:
    """Tiny successive-shortest-path min-cost flow for the allocation graph."""

    def __init__(self, n: int):
        self.n = n
        self.graph: list[list[_Edge]] = [[] for _ in range(n)]

    def add_edge(
        self,
        source: int,
        target: int,
        capacity: int,
        cost: int,
        *,
        request_id: Any = None,
        serial: str | None = None,
    ) -> _Edge:
        forward = _Edge(
            target, len(self.graph[target]), capacity, cost, request_id, serial
        )
        backward = _Edge(source, len(self.graph[source]), 0, -cost)
        self.graph[source].append(forward)
        self.graph[target].append(backward)
        return forward

    def solve(self, source: int, sink: int) -> tuple[int, int, set[tuple[Any, str]]]:
        flow = 0
        total_cost = 0

        while True:
            dist: list[int | None] = [None] * self.n
            previous_vertex: list[int | None] = [None] * self.n
            previous_edge: list[int | None] = [None] * self.n
            in_queue = [False] * self.n
            queue: list[int] = [source]
            head = 0
            dist[source] = 0

            while head < len(queue):
                vertex = queue[head]
                head += 1
                in_queue[vertex] = False
                for index, edge in enumerate(self.graph[vertex]):
                    if edge.cap <= 0:
                        continue
                    candidate = (dist[vertex] or 0) + edge.cost
                    if dist[edge.to] is None or candidate < dist[edge.to]:
                        dist[edge.to] = candidate
                        previous_vertex[edge.to] = vertex
                        previous_edge[edge.to] = index
                        if not in_queue[edge.to]:
                            in_queue[edge.to] = True
                            queue.append(edge.to)

            if dist[sink] is None:
                break

            vertex = sink
            while vertex != source:
                parent = previous_vertex[vertex]
                edge_index = previous_edge[vertex]
                if parent is None or edge_index is None:  # pragma: no cover
                    raise RuntimeError("Allocation flow path is incomplete")
                edge = self.graph[parent][edge_index]
                edge.cap -= 1
                self.graph[vertex][edge.rev].cap += 1
                vertex = parent

            flow += 1
            total_cost += int(dist[sink])

        # Recover final forward edges.  Residual rerouting may cancel an earlier
        # augmentation, so the path history alone is not the final matching.
        selected: set[tuple[Any, str]] = set()
        for edges in self.graph:
            for edge in edges:
                if (
                    edge.request_id is not None
                    and edge.serial is not None
                    and edge.cap == 0
                ):
                    selected.add((edge.request_id, edge.serial))
        return flow, total_cost, selected


def classify_unassigned(
    request: AllocationRequest,
    edges: list[AllocationEdge],
    assigned_serials: dict[str, Any],
    locked_serials: set[str],
) -> dict[str, Any]:
    """Return a stable machine code and human-readable missing-filter reason."""
    request_edges = [edge for edge in edges if edge.request_id == request.id]
    active_serials = set(assigned_serials) | locked_serials

    if not request_edges:
        return {
            "reason_code": REASON_NO_COMPATIBLE_FILTER,
            "reason": REASON_TEXT[REASON_NO_COMPATIBLE_FILTER],
            "candidate_serials": [],
        }

    qualified = [edge for edge in request_edges if edge.qualified]
    if qualified:
        available = [edge for edge in qualified if edge.serial not in active_serials]
        if not available:
            holders = []
            for edge in qualified:
                holder = assigned_serials.get(edge.serial)
                if holder is None and edge.serial in locked_serials:
                    holder = "claimed"
                holders.append({"serial": edge.serial, "assigned_to": holder})
            return {
                "reason_code": REASON_CONTESTED,
                "reason": REASON_TEXT[REASON_CONTESTED],
                "candidate_serials": [edge.serial for edge in qualified],
                "contested": holders,
            }

    with_prediction = [
        edge for edge in request_edges if edge.reason != REASON_NO_EFFECTIVE_PREDICTION
    ]
    if not with_prediction and any(
        edge.reason == REASON_NO_EFFECTIVE_PREDICTION for edge in request_edges
    ):
        return {
            "reason_code": REASON_NO_EFFECTIVE_PREDICTION,
            "reason": REASON_TEXT[REASON_NO_EFFECTIVE_PREDICTION],
            "candidate_serials": [edge.serial for edge in request_edges],
        }

    best = max(request_edges, key=lambda edge: edge.margin_value)
    details = [
        {
            "serial": edge.serial,
            "qualified": edge.qualified,
            "predicted_fog": _float_or_none(edge.predicted_fog),
            "training_rmse": _float_or_none(edge.training_rmse),
            "margin": _float_or_none(edge.margin_value),
            "reason_code": edge.reason or REASON_NOT_QUALIFIED,
            "reason": REASON_TEXT.get(
                edge.reason or "", edge.reason or REASON_TEXT[REASON_NOT_QUALIFIED]
            ),
        }
        for edge in sorted(request_edges, key=lambda item: item.serial)
    ]
    return {
        "reason_code": REASON_NOT_QUALIFIED,
        "reason": REASON_TEXT[REASON_NOT_QUALIFIED],
        "candidate_serials": [edge.serial for edge in request_edges],
        "best_serial": best.serial,
        "best_margin": _float_or_none(best.margin_value),
        "candidates": details,
    }


def _float_or_none(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def plan_allocations(
    requests: Iterable[AllocationRequest | dict[str, Any]],
    edges: Iterable[AllocationEdge | dict[str, Any]],
    *,
    locked_assignments: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Compute the optimal matching and a complete queryable plan.

    ``locked_assignments`` are already-collected or otherwise preserved
    assignments.  Their request and serial are removed from optimization and
    copied into the result as ``locked=True``.
    """
    req_list = [_as_request(item, index) for index, item in enumerate(requests)]
    edge_list = [_as_edge(item) for item in edges]
    locked = list(locked_assignments)

    locked_request_ids = {item["request_id"] for item in locked}
    locked_serials = {item["serial"] for item in locked}
    request_by_id = {request.id: request for request in req_list}

    active_requests = [
        request for request in req_list if request.id not in locked_request_ids
    ]
    serials = sorted({edge.serial for edge in edge_list} | locked_serials)
    serial_index = {serial: index for index, serial in enumerate(serials)}

    source = 0
    request_start = 1
    serial_start = request_start + len(req_list)
    sink = serial_start + len(serials)
    flow = _MinCostFlow(sink + 1)

    for index, request in enumerate(req_list):
        flow.add_edge(source, request_start + index, 1, 0)
    for index, serial in enumerate(serials):
        flow.add_edge(serial_start + index, sink, 1, 0)

    eligible_edges: list[AllocationEdge] = []
    for edge in edge_list:
        if edge.request_id not in request_by_id:
            continue
        request = request_by_id[edge.request_id]
        if request.id in locked_request_ids or edge.serial in locked_serials:
            continue
        if not edge.qualified:
            continue
        margin_weight = margin_units(edge.margin_value)
        # Negative cost turns maximisation into min-cost flow.  The coverage
        # reward dominates all margin weights, while class weight implements
        # the requirement to preserve more margin for the larger class.
        cost = -(COVERAGE_REWARD + request.weight * margin_weight)
        flow.add_edge(
            request_start + req_list.index(request),
            serial_start + serial_index[edge.serial],
            1,
            cost,
            request_id=request.id,
            serial=edge.serial,
        )
        eligible_edges.append(edge)

    selected, _cost, path_selected = flow.solve(source, sink)
    selected_pairs = path_selected

    assignments: list[dict[str, Any]] = []
    assigned_serials: dict[str, Any] = {}

    for locked_item in locked:
        request = request_by_id.get(locked_item["request_id"])
        assignments.append(
            {
                "request_id": locked_item["request_id"],
                "request_key": request.key
                if request
                else str(locked_item["request_id"]),
                "room": request.room if request else locked_item.get("room"),
                "serial": locked_item["serial"],
                "locked": True,
                "status": locked_item.get("status", "claimed"),
                "recheck_required": bool(locked_item.get("recheck_required", False)),
                "observation_id": locked_item.get("observation_id"),
                "margin": _float_or_none(locked_item.get("margin")),
            }
        )
        assigned_serials[locked_item["serial"]] = locked_item["request_id"]

    edge_by_pair = {(edge.request_id, edge.serial): edge for edge in edge_list}
    for request in sorted(active_requests, key=lambda item: (item.order, str(item.id))):
        chosen_serial = next(
            (
                serial
                for request_id, serial in selected_pairs
                if request_id == request.id
            ),
            None,
        )
        if chosen_serial is None:
            continue
        edge = edge_by_pair.get((request.id, chosen_serial))
        assignments.append(
            {
                "request_id": request.id,
                "request_key": request.key,
                "room": request.room,
                "serial": chosen_serial,
                "locked": False,
                "status": "allocated",
                "recheck_required": False,
                "observation_id": edge.observation_id if edge else None,
                "margin": _float_or_none(edge.margin_value if edge else None),
                "predicted_fog": _float_or_none(edge.predicted_fog if edge else None),
                "training_rmse": _float_or_none(edge.training_rmse if edge else None),
                "fog_limit": float(edge.fog_limit if edge else FOG_LIMIT),
                "class_size": request.class_size,
            }
        )
        assigned_serials[chosen_serial] = request.id

    unassigned: list[dict[str, Any]] = []
    for request in req_list:
        if request.id in locked_request_ids:
            continue
        if any(item["request_id"] == request.id for item in assignments):
            continue
        reason = classify_unassigned(
            request, edge_list, assigned_serials, locked_serials
        )
        reason["request_id"] = request.id
        reason["request_key"] = request.key
        reason["room"] = request.room
        reason["class_size"] = request.class_size
        unassigned.append(reason)

    active_count = len(active_requests)
    assigned_active = sum(1 for item in assignments if not item["locked"])
    weighted_margin = sum(
        request_by_id[item["request_id"]].weight * margin_units(item.get("margin"))
        for item in assignments
        if item["request_id"] in request_by_id
    )
    priority_margins = [
        {
            "request_key": request.key,
            "class_size": request.class_size,
            "margin": next(
                (
                    item.get("margin")
                    for item in assignments
                    if item["request_id"] == request.id
                ),
                None,
            ),
        }
        for request in sorted(
            req_list, key=lambda item: (-item.class_size, item.order, str(item.key))
        )
    ]

    return {
        "assignments": assignments,
        "unassigned": unassigned,
        "summary": {
            "request_count": len(req_list),
            "active_request_count": active_count,
            "assigned_count": len(assignments),
            "new_assigned_count": assigned_active,
            "locked_count": len(locked),
            "unassigned_count": len(unassigned),
            "maximum_coverage": selected + len(locked),
            "weighted_margin_units": weighted_margin,
            "priority_margins": priority_margins,
        },
        "policy": {
            "name": "maximum_coverage_then_class_size_weighted_margin",
            "fog_limit": float(FOG_LIMIT),
            "margin_scale": MARGIN_SCALE,
        },
    }


def _as_request(
    item: AllocationRequest | dict[str, Any], index: int
) -> AllocationRequest:
    if isinstance(item, AllocationRequest):
        return item
    return AllocationRequest(
        id=item.get("id", item.get("request_id", index)),
        key=str(
            item.get(
                "key",
                item.get(
                    "request_code", item.get("class_code", f"REQUEST-{index + 1}")
                ),
            )
        ),
        room=str(item["room"]),
        class_size=int(item.get("class_size", 1) or 1),
        priority=int(item.get("priority", 0) or 0),
        order=int(item.get("order", index)),
    )


def _as_edge(item: AllocationEdge | dict[str, Any]) -> AllocationEdge:
    if isinstance(item, AllocationEdge):
        return item
    return AllocationEdge(
        request_id=item["request_id"],
        serial=str(item["serial"]),
        qualified=bool(item.get("qualified", False)),
        margin=item.get("margin"),
        predicted_fog=item.get("predicted_fog"),
        training_rmse=item.get("training_rmse"),
        fog_limit=item.get("fog_limit", FOG_LIMIT),
        observation_id=item.get("observation_id"),
        reason=item.get("reason"),
    )
