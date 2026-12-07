import os
import threading

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql://wangxu@127.0.0.1:15432/wangxu",
)

from core.db import transaction  # noqa: E402
from domain import filter_allocation as service  # noqa: E402
from domain.allocation_contracts import AllocationRequestSubmitInput  # noqa: E402


def story_payload(world, code=None):
    return {
        "code": code or world["code"],
        "requests": [
            {
                "room": world["big_room"],
                "class_name": "大班",
                "class_size": 40,
                "paper_batch": world["big_paper"],
                "candidates": [
                    {
                        "serial": world["shared"],
                        "predicted_fog": 0.020,
                        "training_rmse": 0.005,
                    },
                    {
                        "serial": world["big_alt"],
                        "predicted_fog": 0.0485,
                        "training_rmse": 0.001,
                    },
                ],
            },
            {
                "room": world["small_room"],
                "class_name": "小班",
                "class_size": 20,
                "paper_batch": world["small_paper"],
                "candidates": [
                    {
                        "serial": world["shared"],
                        "predicted_fog": 0.025,
                        "training_rmse": 0.005,
                    },
                    {
                        "serial": world["small_bad"],
                        "predicted_fog": 0.049,
                        "training_rmse": 0.002,
                    },
                ],
            },
        ],
    }


def allocation_by_room(body):
    return {item["room"]: item for item in body["allocations"]}


def test_narrative_api_assigns_both_classes_and_exposes_serial_and_margin(
    client, world
):
    response = client.post(
        "/filter-allocations",
        headers=world["headers"],
        json=story_payload(world),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    by_room = allocation_by_room(body)

    assert body["status"] == "allocated"
    assert by_room[world["big_room"]]["serial"] == world["big_alt"]
    assert by_room[world["big_room"]]["class_size"] == 40
    assert by_room[world["big_room"]]["margin"] == pytest.approx(0.0005, abs=1e-6)
    assert by_room[world["small_room"]]["serial"] == world["shared"]
    assert by_room[world["small_room"]]["margin"] == pytest.approx(0.020, abs=1e-6)
    assert body["missing"] == []

    detail = client.get(
        f"/filter-allocations/{world['code']}", headers=world["headers"]
    )
    assert detail.status_code == 200
    view = detail.json()
    request_by_room = {item["room"]: item for item in view["requests"]}
    assert (
        request_by_room[world["small_room"]]["assignment"]["serial"] == world["shared"]
    )
    assert (
        request_by_room[world["big_room"]]["assignment"]["serial"] == world["big_alt"]
    )

    # Alternative route alias exposes the same allocation query interface.
    alias = client.get(
        f"/filter-allocation-rounds/{world['code']}", headers=world["headers"]
    )
    assert alias.status_code == 200
    assert alias.json()["code"] == world["code"]

    singular = client.get(
        f"/filter-allocation/{world['code']}", headers=world["headers"]
    )
    assert singular.status_code == 200
    assert singular.json()["code"] == world["code"]

    room_view = client.get(
        f"/darkrooms/{world['small_room']}/allocation", headers=world["headers"]
    )
    assert room_view.status_code == 200, room_view.text
    assert room_view.json()["code"] == world["code"]

    listed = client.get(
        "/filter-allocations",
        params={"room": world["small_room"]},
        headers=world["headers"],
    )
    assert listed.status_code == 200
    assert any(round_row["code"] == world["code"] for round_row in listed.json()["rounds"])


def test_query_shows_missing_reason_when_no_effective_prediction(client, world):
    payload = {
        "code": f"{world['code']}-NOPRED",
        "requests": [
            {
                "room": world["big_room"],
                "class_name": "大班",
                "class_size": 40,
                "paper_batch": world["big_paper"],
            }
        ],
    }
    response = client.post("/allocations", headers=world["headers"], json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["allocations"] == []
    assert len(body["missing"]) == 1
    missing = body["missing"][0]
    assert missing["reason_code"] == "no_effective_prediction"
    assert "有效预测" in missing["reason"]
    assert world["shared"] in missing["candidate_serials"]


def test_query_shows_qualified_threshold_reason(client, world):
    payload = {
        "code": f"{world['code']}-FAIL",
        "requests": [
            {
                "room": world["small_room"],
                "class_name": "小班",
                "class_size": 20,
                "paper_batch": world["small_paper"],
                "candidates": [
                    {
                        "serial": world["small_bad"],
                        "predicted_fog": 0.049,
                        "training_rmse": 0.002,
                    },
                ],
            }
        ],
    }
    response = client.post(
        "/filter-allocations", headers=world["headers"], json=payload
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["allocations"] == []
    missing = body["missing"][0]
    assert missing["reason_code"] == "no_qualified_filter"
    assert missing["best_serial"] == world["small_bad"]
    assert missing["candidates"][0]["qualified"] is False


def test_idempotent_batch_key_replays_same_allocation(client, world):
    payload = story_payload(world)
    payload["idempotency_key"] = f"IDEM-{world['suffix']}"
    first = client.post("/filter-allocations", headers=world["headers"], json=payload)
    assert first.status_code == 201, first.text
    second = client.post("/filter-allocations", headers=world["headers"], json=payload)
    assert second.status_code == 200, second.text
    assert second.json()["replayed"] is True
    first_ids = [item["assignment_id"] for item in first.json()["allocations"]]
    second_ids = [item["assignment_id"] for item in second.json()["allocations"]]
    assert first_ids == second_ids


def test_concurrent_class_requests_same_round_never_share_serial(client, world):
    code = f"{world['code']}-CONC"
    actor = world["operator"]["username"]
    with transaction() as conn:
        conn.execute(
            "INSERT INTO allocation_rounds(code,status,policy,created_by) "
            "VALUES (%s,'open','coverage_then_class_size_weighted_margin',%s)",
            (code, actor),
        )

    big_form = AllocationRequestSubmitInput(
        room=world["big_room"],
        class_name="大班",
        class_size=40,
        paper_batch=world["big_paper"],
        candidates=[
            {"serial": world["shared"], "predicted_fog": 0.020, "training_rmse": 0.005},
            {
                "serial": world["big_alt"],
                "predicted_fog": 0.0485,
                "training_rmse": 0.001,
            },
        ],
    )
    small_form = AllocationRequestSubmitInput(
        room=world["small_room"],
        class_name="小班",
        class_size=20,
        paper_batch=world["small_paper"],
        candidates=[
            {"serial": world["shared"], "predicted_fog": 0.025, "training_rmse": 0.005},
            {
                "serial": world["small_bad"],
                "predicted_fog": 0.049,
                "training_rmse": 0.002,
            },
        ],
    )

    barrier = threading.Barrier(2)
    results = []

    def submit(form):
        barrier.wait()
        with transaction() as conn:
            try:
                view = service.add_request(conn, code, form, actor)
                results.append(("ok", view))
            except Exception as exc:  # pragma: no cover - reported by assertion
                results.append(("error", exc))

    threads = [
        threading.Thread(target=submit, args=(form,)) for form in (big_form, small_form)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 2
    assert all(kind == "ok" for kind, _ in results), results

    # Each response may be the provisional view immediately after that thread's
    # request; the final committed round is what the query interface exposes and
    # must be the global two-class matching.
    detail = client.get(f"/filter-allocations/{code}", headers=world["headers"])
    assert detail.status_code == 200, detail.text
    view = detail.json()
    final_serials = {item["serial"] for item in view["allocations"]}
    assert final_serials == {world["big_alt"], world["shared"]}
    assignment_ids = [item["assignment_id"] for item in view["allocations"]]
    assert len(set(assignment_ids)) == 2
    active_serial_rows = [
        a for a in view["assignments"] if a["status"] in ("allocated", "claimed")
    ]
    assert len({a["serial"] for a in active_serial_rows}) == len(active_serial_rows)


def test_late_meter_before_claim_withdraws_and_reallocates(client, world):
    response = client.post(
        "/filter-allocations",
        headers=world["headers"],
        json=story_payload(world),
    )
    assert response.status_code == 201, response.text

    meter = {
        "serial": world["shared"],
        "room": world["small_room"],
        "blue": 2.7,
        "green": 1.8,
        "red": 5.8,
        "minutes": 10,
        "meter_ref": f"METER-U-{world['suffix']}",
    }
    meter_response = client.post(
        f"/filter-allocations/{world['code']}/meter-readings",
        headers=world["headers"],
        json=meter,
    )
    assert meter_response.status_code == 201, meter_response.text
    body = meter_response.json()
    assert body["reconciliation_action"] == "unclaimed_withdrawn_for_reallocation"

    by_room = allocation_by_room(body)
    # All unclaimed assignments are replanned together.  The big class still has
    # a current qualified edge (either the contested serial under its own paper
    # prediction or its marginal alternate); the small class has no valid edge.
    assert world["big_room"] in by_room
    assert by_room[world["big_room"]]["serial"] in {world["shared"], world["big_alt"]}
    assert world["small_room"] not in by_room
    assert body["missing"][0]["room"] == world["small_room"]
    assert body["missing"][0]["reason_code"] in {
        "no_qualified_filter",
        "no_effective_prediction",
    }

    detail = client.get(
        f"/filter-allocations/{world['code']}", headers=world["headers"]
    ).json()
    small_request = next(
        item for item in detail["requests"] if item["room"] == world["small_room"]
    )
    assert small_request["assignment"] is None
    small_withdrawn = [
        a
        for a in detail["assignments"]
        if a["status"] == "withdrawn" and a["serial"] == world["shared"]
    ]
    assert small_withdrawn
    assert small_withdrawn[0]["withdraw_reason"] == "meter_reading_superseded"
    active_serials = [
        a["serial"] for a in detail["assignments"] if a["status"] == "allocated"
    ]
    assert len(active_serials) == len(set(active_serials))


def test_late_meter_after_claim_keeps_filter_with_original_class_pending_retest(
    client, world
):
    response = client.post(
        "/filter-allocations",
        headers=world["headers"],
        json=story_payload(world),
    )
    body = response.json()
    small = allocation_by_room(body)[world["small_room"]]
    claim = client.post(
        f"/filter-allocations/{world['code']}/claims/{small['assignment_id']}",
        headers=world["headers"],
    )
    assert claim.status_code == 201, claim.text

    meter = {
        "serial": world["shared"],
        "room": world["small_room"],
        "blue": 2.7,
        "green": 1.8,
        "red": 5.8,
        "minutes": 10,
        "meter_ref": f"METER-C-{world['suffix']}",
    }
    meter_response = client.post(
        f"/filter-allocations/{world['code']}/photometer",
        headers=world["headers"],
        json=meter,
    )
    assert meter_response.status_code == 201, meter_response.text
    meter_body = meter_response.json()
    assert (
        meter_body["reconciliation_action"]
        == "claimed_kept_original_class_awaiting_retest"
    )

    claimed = allocation_by_room(meter_body)[world["small_room"]]
    assert claimed["serial"] == world["shared"]
    assert claimed["status"] == "claimed"
    assert claimed["recheck_required"] is True
    assert claimed["assignment_id"] == small["assignment_id"]

    detail = client.get(
        f"/filter-allocations/{world['code']}", headers=world["headers"]
    ).json()
    small_view = next(
        item for item in detail["requests"] if item["room"] == world["small_room"]
    )
    assert small_view["assignment"]["id"] == small["assignment_id"]
    assert small_view["assignment"]["recheck_required"] is True


def test_authorization_and_viewer_can_query_but_not_allocate(client, world):
    denied = client.get("/filter-allocations", headers={})
    assert denied.status_code == 401

    viewer_get = client.get("/filter-allocations", headers=world["viewer_headers"])
    assert viewer_get.status_code == 200

    viewer_post = client.post(
        "/filter-allocations",
        headers=world["viewer_headers"],
        json=story_payload(world),
    )
    assert viewer_post.status_code == 403
