from decimal import Decimal

from domain.allocation_planner import (
    FOG_LIMIT,
    REASON_CONTESTED,
    REASON_NOT_QUALIFIED,
    AllocationEdge,
    AllocationRequest,
    plan_allocations,
)


def narrative_requests():
    return [
        AllocationRequest(
            id="big", key="BIG-CLASS", room="ROOM-BIG", class_size=40, order=1
        ),
        AllocationRequest(
            id="small", key="SMALL-CLASS", room="ROOM-SMALL", class_size=20, order=2
        ),
    ]


def narrative_edges(worse_shared_margin_for_big=False):
    big_shared_margin = (
        Decimal("0.020") if not worse_shared_margin_for_big else Decimal("0.0001")
    )
    return [
        AllocationEdge(
            "big",
            "R-SHARED",
            True,
            big_shared_margin,
            Decimal("0.020"),
            Decimal("0.005"),
        ),
        AllocationEdge(
            "small",
            "R-SHARED",
            True,
            Decimal("0.030"),
            Decimal("0.025"),
            Decimal("0.005"),
        ),
        AllocationEdge(
            "big",
            "R-BIG-ALT",
            True,
            Decimal("0.0005"),
            Decimal("0.0485"),
            Decimal("0.001"),
        ),
        AllocationEdge(
            "small",
            "R-SMALL-BAD",
            False,
            Decimal("-0.001"),
            Decimal("0.049"),
            Decimal("0.002"),
            reason=REASON_NOT_QUALIFIED,
        ),
    ]


def test_narrative_keeps_both_classes_open_and_forces_contested_filter_to_small():
    plan = plan_allocations(narrative_requests(), narrative_edges())
    by_request = {item["request_id"]: item for item in plan["assignments"]}

    assert plan["summary"]["assigned_count"] == 2
    assert by_request["big"]["serial"] == "R-BIG-ALT"
    assert by_request["small"]["serial"] == "R-SHARED"
    assert plan["unassigned"] == []


def test_maximum_coverage_beats_larger_class_margin_preference():
    # Even if the big class would like the high-margin shared serial, assigning
    # it there leaves the small class with no qualified alternative.  Coverage
    # is the primary objective.
    plan = plan_allocations(
        narrative_requests(),
        narrative_edges(worse_shared_margin_for_big=True),
    )
    by_request = {item["request_id"]: item for item in plan["assignments"]}
    assert by_request["big"]["serial"] == "R-BIG-ALT"
    assert by_request["small"]["serial"] == "R-SHARED"


def test_scarce_single_serial_prefers_larger_class_for_same_margin():
    requests = [
        AllocationRequest(id="big", key="BIG", room="B", class_size=40),
        AllocationRequest(id="small", key="SMALL", room="S", class_size=20),
    ]
    edges = [
        AllocationEdge("big", "R-ONLY", True, Decimal("0.020")),
        AllocationEdge("small", "R-ONLY", True, Decimal("0.020")),
    ]
    plan = plan_allocations(requests, edges)

    assert [(item["request_id"], item["serial"]) for item in plan["assignments"]] == [
        ("big", "R-ONLY"),
    ]
    assert plan["unassigned"][0]["reason_code"] == REASON_CONTESTED


def test_augmenting_matching_uses_alternate_for_big_when_small_needs_shared():
    requests = narrative_requests()
    edges = [
        AllocationEdge("big", "R-SHARED", True, Decimal("0.090")),
        AllocationEdge("big", "R-BIG-ALT", True, Decimal("0.010")),
        AllocationEdge("small", "R-SHARED", True, Decimal("0.010")),
    ]
    plan = plan_allocations(requests, edges)
    by_request = {item["request_id"]: item["serial"] for item in plan["assignments"]}
    assert by_request == {"big": "R-BIG-ALT", "small": "R-SHARED"}


def test_locked_claimed_assignment_is_preserved_and_serial_is_unavailable():
    requests = narrative_requests()
    edges = narrative_edges()
    plan = plan_allocations(
        requests,
        edges,
        locked_assignments=[
            {
                "request_id": "small",
                "serial": "R-SHARED",
                "status": "claimed",
                "recheck_required": True,
                "margin": Decimal("0.030"),
            },
        ],
    )
    by_request = {item["request_id"]: item for item in plan["assignments"]}
    assert by_request["small"]["locked"] is True
    assert by_request["small"]["recheck_required"] is True
    # Big takes its alternate; the locked shared serial cannot be reassigned.
    assert by_request["big"]["serial"] == "R-BIG-ALT"
    assert all(
        item["serial"] != "R-SHARED"
        for item in plan["assignments"]
        if not item["locked"]
    )


def test_unqualified_candidates_produce_missing_reason_with_details():
    requests = [AllocationRequest(id="only", key="ONLY", room="R", class_size=10)]
    edges = [
        AllocationEdge(
            "only",
            "R-BAD",
            False,
            Decimal("-0.004"),
            Decimal("0.054"),
            None,
            reason=REASON_NOT_QUALIFIED,
        ),
    ]
    plan = plan_allocations(requests, edges)
    assert plan["assignments"] == []
    missing = plan["unassigned"][0]
    assert missing["reason_code"] == REASON_NOT_QUALIFIED
    assert missing["candidate_serials"] == ["R-BAD"]
    assert missing["candidates"][0]["serial"] == "R-BAD"


def test_fog_limit_is_conservative_prediction_plus_rmse():
    assert FOG_LIMIT == Decimal("0.050")
    edge = AllocationEdge(
        "r", "s", True, Decimal("0.0000"), Decimal("0.049"), Decimal("0.001")
    )
    assert edge.predicted_fog + edge.training_rmse == FOG_LIMIT
