"""Concurrent class filter allocation, supersession and claim state machine.

The HTTP layer is intentionally thin; this module owns the PostgreSQL
transactions.  All allocation mutations take one global transaction advisory
lock because a serial can be contested across two simultaneously submitted
class requests.  Partial unique indexes are the final database guard for the
one-serial/one-active-assignment invariant.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.allocation_planner import (
    FOG_LIMIT,
    REASON_NO_EFFECTIVE_PREDICTION,
    REASON_WITHDRAWN_SUPERSEDED,
    AllocationEdge,
    AllocationRequest,
    plan_allocations,
)
from domain.photometric_evidence import references
from domain.principal_response import assess

ALLOCATION_ADVISORY_KEY = 91760076
REASON_CLAIMED_RECHECK_EVENT = "claimed_pending_retest"


def advisory_lock(conn) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (ALLOCATION_ADVISORY_KEY,))


def new_code(prefix: str = "ALLOC") -> str:
    return f"{prefix}-{uuid4().hex[:12].upper()}"


def event(
    conn,
    round_id: int,
    event_type: str,
    *,
    request_id: int | None = None,
    assignment_id: int | None = None,
    detail: dict | None = None,
    actor: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO allocation_events(round_id, request_id, assignment_id, event_type, detail, actor)
        VALUES (%s,%s,%s,%s,%s,%s)
        """,
        (round_id, request_id, assignment_id, event_type, Jsonb(detail or {}), actor),
    )


def get_round(conn, code: str, *, lock: bool = False) -> dict:
    query = "SELECT * FROM allocation_rounds WHERE code=%s"
    if lock:
        query += " FOR UPDATE"
    row = conn.execute(query, (code,)).fetchone()
    if row is None:
        raise DomainError(404, f"Allocation round {code} was not found")
    return row


def _room(conn, room_code: str) -> dict:
    row = conn.execute("SELECT * FROM darkrooms WHERE code=%s", (room_code,)).fetchone()
    if row is None:
        raise DomainError(404, f"Darkroom {room_code} is not registered")
    return row


def _paper_class(conn, batch: str) -> str:
    row = conn.execute(
        "SELECT paper_class FROM paper_batches WHERE batch=%s", (batch,)
    ).fetchone()
    if row is None:
        raise DomainError(404, f"Paper batch {batch} is not registered")
    return row["paper_class"]


def _filter_for_room(conn, serial: str, room: dict) -> dict:
    row = conn.execute(
        "SELECT * FROM red_filters WHERE serial=%s", (serial,)
    ).fetchone()
    if row is None:
        raise DomainError(404, f"Red filter serial {serial} is not registered")
    if row["frame_family"] != room["frame_family"]:
        raise DomainError(
            409, f"Filter {serial} does not fit frame family {room['frame_family']}"
        )
    return row


def _assessment(conn, paper_class: str, candidate) -> dict:
    reading = {
        "blue": float(candidate.blue),
        "green": float(candidate.green),
        "red": float(candidate.red),
        "minutes": float(candidate.minutes),
    }
    return assess(references(conn, paper_class), reading)


def _validate_trial_for_request(
    conn, trial: dict | None, request_row: dict, serial: str
) -> None:
    if trial is None:
        raise DomainError(404, "Referenced filter trial was not found")
    if trial["room"] != request_row["room"]:
        raise DomainError(409, "Prediction trial belongs to another darkroom")
    if trial["paper_batch"] != request_row["paper_batch"]:
        raise DomainError(409, "Prediction trial used a different paper batch")
    if trial["candidate_serial"] != serial:
        raise DomainError(409, "Prediction trial evaluated another filter serial")


def _job_prediction(
    conn, request_row: dict, candidate
) -> tuple[dict | None, str | None]:
    job = None
    trial = None
    if candidate.job_id is not None:
        job = conn.execute(
            "SELECT id,kind,status,result,payload FROM jobs WHERE id=%s",
            (candidate.job_id,),
        ).fetchone()
        payload = (
            job["payload"]
            if job is not None and isinstance(job["payload"], dict)
            else {}
        )
        trial_code = payload.get("trial")
        if trial_code:
            trial = conn.execute(
                "SELECT code,room,paper_batch,candidate_serial FROM filter_trials WHERE code=%s",
                (trial_code,),
            ).fetchone()
            _validate_trial_for_request(conn, trial, request_row, candidate.serial)
    elif candidate.trial_code:
        trial = conn.execute(
            "SELECT code,room,paper_batch,candidate_serial FROM filter_trials WHERE code=%s",
            (candidate.trial_code,),
        ).fetchone()
        _validate_trial_for_request(conn, trial, request_row, candidate.serial)
        job = conn.execute(
            """
            SELECT id,kind,status,result,payload FROM jobs
            WHERE kind='model_darkroom_fog' AND status='succeeded'
              AND payload->>'trial'=%s
            ORDER BY id DESC LIMIT 1
            """,
            (candidate.trial_code,),
        ).fetchone()
    if job is None:
        return None, "No succeeded fog-model prediction is available"
    if job["kind"] != "model_darkroom_fog" or job["status"] != "succeeded":
        return None, "The referenced fog-model job has not succeeded"
    result = job["result"] if isinstance(job["result"], dict) else {}
    if "predicted_fog" not in result:
        return None, "The prediction job result does not contain predicted_fog"
    return {
        "predicted_fog": result.get("predicted_fog"),
        "training_rmse": result.get("training_rmse", 0.0),
        "method": result.get("method", "principal_component_regression"),
        "sample_count": result.get("sample_count"),
        "training_sha256": result.get("training_sha256"),
        "details": {
            "job_id": job["id"],
            "trial": result.get("trial"),
            "photometer": result.get("photometer"),
            "finding": result.get("finding"),
        },
    }, None


def _evaluate_candidate(conn, request_row: dict, candidate, *, source: str) -> dict:
    """Return observation values ready for insertion."""
    room = _room(conn, request_row["room"])
    _paper_class(conn, request_row["paper_batch"])
    _filter_for_room(conn, candidate.serial, room)

    limit = Decimal(str(candidate.fog_limit or FOG_LIMIT))
    metrics: dict = {
        "blue": candidate.blue,
        "green": candidate.green,
        "red": candidate.red,
        "minutes": candidate.minutes,
        "meter_ref": candidate.meter_ref,
    }
    predicted = candidate.predicted_fog
    rmse = candidate.training_rmse
    method = candidate.method
    sample_count = None
    training_sha = None
    details: dict = {}
    reason = None
    effective = True
    actual_source = source

    has_signals = all(
        value is not None
        for value in (candidate.blue, candidate.green, candidate.red, candidate.minutes)
    )
    if candidate.job_id is not None or candidate.trial_code is not None:
        job_metrics, job_error = _job_prediction(conn, request_row, candidate)
        if job_metrics is None:
            effective = False
            qualified = False
            reason = job_error
            predicted = rmse = None
            actual_source = "job"
        else:
            predicted = job_metrics["predicted_fog"]
            rmse = job_metrics["training_rmse"]
            method = method or job_metrics["method"]
            sample_count = job_metrics["sample_count"]
            training_sha = job_metrics["training_sha256"]
            details.update(job_metrics["details"])
            actual_source = "job"
    elif has_signals:
        paper_class = _paper_class(conn, request_row["paper_batch"])
        try:
            estimate = _assessment(conn, paper_class, candidate)
            predicted = estimate["predicted_fog"]
            rmse = estimate["training_rmse"]
            method = estimate["method"]
            sample_count = estimate["sample_count"]
            training_sha = estimate["training_sha256"]
            details = {
                "explained_variance_ratio": estimate.get("explained_variance_ratio"),
                "finding": estimate.get("finding"),
            }
        except DomainError as exc:
            effective = False
            qualified = False
            reason = exc.detail
            predicted = rmse = None
            method = "principal_component_regression"
    elif predicted is not None:
        rmse = rmse if rmse is not None else 0.0
        method = method or "reported_prediction"
    elif candidate.qualified is not None:
        qualified = bool(candidate.qualified)
        margin = candidate.margin
        method = method or "reported_eligibility"
        if margin is None:
            margin = float(limit) if qualified else 0.0
        return _observation_values(
            request_row["id"],
            candidate.serial,
            actual_source,
            metrics,
            predicted=None,
            rmse=None,
            limit=limit,
            margin=Decimal(str(margin)),
            qualified=qualified,
            effective=True,
            reason=candidate.reason,
            method=method,
            sample_count=None,
            training_sha=None,
            details=details,
        )
    else:
        return _observation_values(
            request_row["id"],
            candidate.serial,
            "catalog",
            metrics,
            predicted=None,
            rmse=None,
            limit=limit,
            margin=None,
            qualified=False,
            effective=False,
            reason=REASON_NO_EFFECTIVE_PREDICTION,
            method=None,
            sample_count=None,
            training_sha=None,
            details=details,
        )

    if predicted is None or rmse is None:
        return _observation_values(
            request_row["id"],
            candidate.serial,
            actual_source,
            metrics,
            predicted=None,
            rmse=None,
            limit=limit,
            margin=None,
            qualified=False,
            effective=effective,
            reason=reason or REASON_NO_EFFECTIVE_PREDICTION,
            method=method,
            sample_count=sample_count,
            training_sha=training_sha,
            details=details,
        )

    upper = Decimal(str(predicted)) + Decimal(str(rmse))
    margin = limit - upper
    qualified = upper <= limit
    if candidate.qualified is not None and source == "reported":
        # Caller-supplied explicit eligibility is only a hint; metrics remain
        # the auditable basis.  Do not override a computed conservative bound.
        pass
    if not qualified and reason is None:
        reason = "Predicted fog plus RMSE exceeds the 0.050 acceptance limit"
    return _observation_values(
        request_row["id"],
        candidate.serial,
        actual_source,
        metrics,
        predicted=Decimal(str(predicted)),
        rmse=Decimal(str(rmse)),
        limit=limit,
        margin=margin,
        qualified=qualified,
        effective=effective,
        reason=reason,
        method=method,
        sample_count=sample_count,
        training_sha=training_sha,
        details=details,
    )


def _observation_values(
    request_id,
    serial,
    source,
    metrics,
    *,
    predicted,
    rmse,
    limit,
    margin,
    qualified,
    effective,
    reason,
    method,
    sample_count,
    training_sha,
    details,
) -> dict:
    return {
        "request_id": request_id,
        "serial": serial,
        "source": source,
        "meter_ref": metrics.get("meter_ref"),
        "blue": metrics.get("blue"),
        "green": metrics.get("green"),
        "red": metrics.get("red"),
        "minutes": metrics.get("minutes"),
        "predicted_fog": predicted,
        "training_rmse": rmse,
        "fog_limit": limit,
        "margin": margin,
        "qualified": qualified,
        "effective": effective,
        "reason": reason,
        "method": method,
        "sample_count": sample_count,
        "training_sha256": training_sha,
        "details": details,
    }


def _insert_observation(conn, values: dict) -> dict:
    return conn.execute(
        """
        INSERT INTO allocation_observations
            (request_id,serial,source,meter_ref,blue,green,red,minutes,
             predicted_fog,training_rmse,fog_limit,margin,qualified,effective,
             reason,method,sample_count,training_sha256,details)
        VALUES (%(request_id)s,%(serial)s,%(source)s,%(meter_ref)s,%(blue)s,%(green)s,
                %(red)s,%(minutes)s,%(predicted_fog)s,%(training_rmse)s,%(fog_limit)s,
                %(margin)s,%(qualified)s,%(effective)s,%(reason)s,%(method)s,
                %(sample_count)s,%(training_sha256)s,%(details_json)s)
        RETURNING *
        """,
        {**values, "details_json": Jsonb(values.get("details") or {})},
    ).fetchone()


def _populate_request_candidates(conn, request_row: dict, form) -> list[dict]:
    detailed = {item.serial: item for item in form.candidates}
    serials = list(form.candidate_serials)
    for serial in detailed:
        if serial not in serials:
            serials.append(serial)

    if not serials:
        room = _room(conn, request_row["room"])
        catalog = conn.execute(
            "SELECT serial FROM red_filters WHERE frame_family=%s ORDER BY serial",
            (room["frame_family"],),
        ).fetchall()
        serials = [row["serial"] for row in catalog]
        from domain.allocation_contracts import AllocationCandidateInput

        candidates = [AllocationCandidateInput(serial=serial) for serial in serials]
    else:
        from domain.allocation_contracts import AllocationCandidateInput

        candidates = [
            detailed.get(serial) or AllocationCandidateInput(serial=serial)
            for serial in serials
        ]

    rows = []
    for candidate in candidates:
        values = _evaluate_candidate(conn, request_row, candidate, source="submission")
        rows.append(_insert_observation(conn, values))
    return rows


def _insert_request(conn, round_id: int, form, actor: str | None) -> dict:
    _room(conn, form.room)
    _paper_class(conn, form.paper_batch)
    return conn.execute(
        """
        INSERT INTO allocation_requests
            (round_id,request_code,room,class_code,class_name,class_size,priority,
             paper_batch,status,idempotency_key,submitted_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'submitted',%s,%s)
        RETURNING *
        """,
        (
            round_id,
            form.request_code,
            form.room,
            form.class_code,
            form.class_name,
            form.class_size,
            form.priority,
            form.paper_batch,
            form.idempotency_key,
            actor,
        ),
    ).fetchone()


def _latest_observations(conn, round_id: int) -> list[dict]:
    return conn.execute(
        """
        SELECT DISTINCT ON (o.request_id, o.serial) o.*
        FROM allocation_observations o
        JOIN allocation_requests r ON r.id = o.request_id
        WHERE r.round_id=%s
        ORDER BY o.request_id, o.serial, o.id DESC
        """,
        (round_id,),
    ).fetchall()


def _active_assignments(conn, round_id: int, *, lock: bool = False) -> list[dict]:
    query = """
        SELECT * FROM allocation_assignments
        WHERE round_id=%s AND status IN ('allocated','claimed')
        ORDER BY id
    """
    if lock:
        query += " FOR UPDATE"
    return conn.execute(query, (round_id,)).fetchall()


def _plan_from_rows(
    requests: list[dict], observations: list[dict], assignments: list[dict]
) -> dict:
    planner_requests = [
        AllocationRequest(
            id=row["id"],
            key=row["request_code"] or row["class_code"] or row["room"],
            room=row["room"],
            class_size=row["class_size"],
            priority=row["priority"] or 0,
            order=row["id"],
        )
        for row in requests
    ]
    edges = [
        AllocationEdge(
            request_id=row["request_id"],
            serial=row["serial"],
            qualified=bool(row["qualified"]),
            margin=row["margin"],
            predicted_fog=row["predicted_fog"],
            training_rmse=row["training_rmse"],
            fog_limit=row["fog_limit"] or FOG_LIMIT,
            observation_id=row["id"],
            reason=None
            if row["qualified"]
            else (row["reason"] or REASON_NO_EFFECTIVE_PREDICTION),
        )
        for row in observations
    ]
    observation_map = {(row["request_id"], row["serial"]): row for row in observations}
    locked = []
    for item in assignments:
        obs = observation_map.get((item["request_id"], item["serial"]))
        locked.append(
            {
                "request_id": item["request_id"],
                "serial": item["serial"],
                "status": item["status"],
                "recheck_required": item["recheck_required"],
                "observation_id": item["observation_id"]
                or (obs["id"] if obs else None),
                "margin": obs["margin"] if obs else None,
            }
        )
    return plan_allocations(planner_requests, edges, locked_assignments=locked)


def _update_request_statuses(conn, round_id: int) -> None:
    conn.execute(
        """
        UPDATE allocation_requests r
        SET status = COALESCE(
            (SELECT a.status FROM allocation_assignments a
             WHERE a.request_id=r.id AND a.status IN ('allocated','claimed')
             ORDER BY a.id DESC LIMIT 1),
            'unassigned')
        WHERE r.round_id=%s
        """,
        (round_id,),
    )


RECONCILE_WITHDRAW_REASONS = {
    "batch_submitted": "initial_allocation",
    "request_added": "concurrent_class_submission_replan",
    "meter_superseded_unclaimed": REASON_WITHDRAWN_SUPERSEDED,
    "meter_evidence_updated": "allocation_evidence_changed_replan",
    "meter_claimed_recheck": "unclaimed_reallocated_while_claimed_waits",
    "reconciled": "allocation_replan",
}


def reconcile_round(
    conn, code: str, *, actor: str | None = None, reason: str = "reconciled"
) -> dict:
    round_row = get_round(conn, code)
    requests = conn.execute(
        "SELECT * FROM allocation_requests WHERE round_id=%s ORDER BY id",
        (round_row["id"],),
    ).fetchall()
    observations = _latest_observations(conn, round_row["id"])
    active = _active_assignments(conn, round_row["id"], lock=True)

    # Claimed filters are physically received and stay with their original
    # class while retest is pending.  Every not-yet-collected assignment is
    # provisional: a new peer request or a superseded reading withdraws it and
    # the whole remaining round is planned again from current evidence.
    claimed = [item for item in active if item["status"] == "claimed"]
    provisional = [item for item in active if item["status"] == "allocated"]
    withdraw_reason = RECONCILE_WITHDRAW_REASONS.get(reason, "allocation_replan")
    for old in provisional:
        conn.execute(
            """
            UPDATE allocation_assignments
            SET status='withdrawn', withdrawn_at=now(), withdraw_reason=%s
            WHERE id=%s AND status='allocated'
            """,
            (withdraw_reason, old["id"]),
        )
        event(
            conn,
            round_row["id"],
            "assignment_withdrawn",
            request_id=old["request_id"],
            assignment_id=old["id"],
            detail={
                "serial": old["serial"],
                "reason": withdraw_reason,
                "reconcile_reason": reason,
            },
            actor=actor,
        )

    plan = _plan_from_rows(requests, observations, claimed)

    for item in plan["assignments"]:
        if item.get("locked"):
            continue
        observation = next(
            (
                row
                for row in observations
                if row["request_id"] == item["request_id"]
                and row["serial"] == item["serial"]
            ),
            None,
        )
        assignment = conn.execute(
            """
            INSERT INTO allocation_assignments
                (round_id,request_id,serial,observation_id,status,assigned_by)
            VALUES (%s,%s,%s,%s,'allocated',%s)
            RETURNING *
            """,
            (
                round_row["id"],
                item["request_id"],
                item["serial"],
                item.get("observation_id") or (observation and observation["id"]),
                actor,
            ),
        ).fetchone()
        event(
            conn,
            round_row["id"],
            "allocation_assigned",
            request_id=item["request_id"],
            assignment_id=assignment["id"],
            detail={
                "serial": item["serial"],
                "margin": item.get("margin"),
                "reason": reason,
            },
            actor=actor,
        )

    _update_request_statuses(conn, round_row["id"])
    counts = conn.execute(
        """
        SELECT
          COUNT(*) FILTER (WHERE status='allocated') AS allocated_count,
          COUNT(*) FILTER (WHERE status='claimed') AS claimed_count,
          COUNT(*) AS active_count
        FROM allocation_assignments
        WHERE round_id=%s AND status IN ('allocated','claimed')
        """,
        (round_row["id"],),
    ).fetchone()
    request_count = len(requests)
    if counts["active_count"] == 0:
        status = "open"
    elif counts["active_count"] >= request_count:
        status = "allocated"
    else:
        status = "partial"
    conn.execute(
        "UPDATE allocation_rounds SET status=%s, updated_at=now() WHERE id=%s",
        (status, round_row["id"]),
    )
    event(
        conn,
        round_row["id"],
        "allocation_reconciled",
        detail={"reason": reason, "summary": plan["summary"]},
        actor=actor,
    )
    return round_view(conn, code)


def create_batch(conn, form, actor: str) -> dict:
    advisory_lock(conn)
    if form.idempotency_key:
        existing = conn.execute(
            "SELECT code FROM allocation_rounds WHERE idempotency_key=%s",
            (form.idempotency_key,),
        ).fetchone()
        if existing is not None:
            view = round_view(conn, existing["code"])
            view["replayed"] = True
            return view

    code = form.code or new_code()
    if conn.execute(
        "SELECT 1 FROM allocation_rounds WHERE code=%s", (code,)
    ).fetchone():
        raise DomainError(409, f"Allocation round code {code} already exists")

    round_row = conn.execute(
        """
        INSERT INTO allocation_rounds(code,lesson_ref,status,policy,idempotency_key,created_by)
        VALUES (%s,%s,'open',%s,%s,%s) RETURNING *
        """,
        (
            code,
            getattr(form, "lesson_ref", None),
            form.policy,
            form.idempotency_key,
            actor,
        ),
    ).fetchone()
    event(
        conn,
        round_row["id"],
        "round_created",
        detail={"request_count": len(form.requests)},
        actor=actor,
    )

    for request_form in form.requests:
        request_row = _insert_request(conn, round_row["id"], request_form, actor)
        _populate_request_candidates(conn, request_row, request_form)
        event(
            conn,
            round_row["id"],
            "request_submitted",
            request_id=request_row["id"],
            detail={
                "room": request_row["room"],
                "class_size": request_row["class_size"],
                "paper_batch": request_row["paper_batch"],
            },
            actor=actor,
        )

    view = reconcile_round(conn, code, actor=actor, reason="batch_submitted")
    view["replayed"] = False
    return view


def add_request(conn, code: str, form, actor: str) -> dict:
    advisory_lock(conn)
    round_row = get_round(conn, code, lock=True)
    if round_row["status"] == "cancelled":
        raise DomainError(409, "Allocation round is cancelled")

    existing = conn.execute(
        "SELECT * FROM allocation_requests WHERE round_id=%s AND room=%s FOR UPDATE",
        (round_row["id"], form.room),
    ).fetchone()
    if existing is not None:
        view = round_view(conn, code)
        view["replayed"] = True
        return view

    if form.idempotency_key:
        keyed = conn.execute(
            "SELECT id FROM allocation_requests WHERE idempotency_key=%s",
            (form.idempotency_key,),
        ).fetchone()
        if keyed is not None:
            view = round_view(conn, code)
            view["replayed"] = True
            return view

    request_row = _insert_request(conn, round_row["id"], form, actor)
    _populate_request_candidates(conn, request_row, form)
    event(
        conn,
        round_row["id"],
        "request_submitted",
        request_id=request_row["id"],
        detail={"room": request_row["room"], "class_size": request_row["class_size"]},
        actor=actor,
    )
    view = reconcile_round(conn, code, actor=actor, reason="request_added")
    view["replayed"] = False
    return view


def _resolve_request(conn, round_row: dict, form) -> dict:
    if getattr(form, "request_id", None):
        row = conn.execute(
            "SELECT * FROM allocation_requests WHERE id=%s AND round_id=%s",
            (form.request_id, round_row["id"]),
        ).fetchone()
        if row is None:
            raise DomainError(404, "Allocation request was not found in this round")
        return row
    if getattr(form, "request_code", None):
        row = conn.execute(
            "SELECT * FROM allocation_requests WHERE request_code=%s AND round_id=%s",
            (form.request_code, round_row["id"]),
        ).fetchone()
        if row is None:
            raise DomainError(
                404, "Allocation request code was not found in this round"
            )
        return row
    if getattr(form, "room", None):
        row = conn.execute(
            "SELECT * FROM allocation_requests WHERE round_id=%s AND room=%s",
            (round_row["id"], form.room),
        ).fetchone()
        if row is None:
            raise DomainError(
                404, f"Room {form.room} has no class request in this round"
            )
        return row
    rows = conn.execute(
        "SELECT * FROM allocation_requests WHERE round_id=%s ORDER BY id",
        (round_row["id"],),
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    raise DomainError(
        400, "Specify request_id, request_code or room for the meter reading"
    )


def record_meter(conn, code: str, form, actor: str) -> dict:
    advisory_lock(conn)
    round_row = get_round(conn, code, lock=True)
    request_row = _resolve_request(conn, round_row, form)
    room = _room(conn, request_row["room"])
    _filter_for_room(conn, form.serial, room)

    # A late record supersedes the previous current snapshot for this exact
    # request/serial.  History rows remain for audit and retest comparison.
    conn.execute(
        """
        UPDATE allocation_observations SET superseded_at=now()
        WHERE request_id=%s AND serial=%s AND superseded_at IS NULL
        """,
        (request_row["id"], form.serial),
    )

    class _MeterCandidate:
        serial = form.serial
        blue = form.blue
        green = form.green
        red = form.red
        minutes = form.minutes
        meter_ref = form.meter_ref
        predicted_fog = None
        training_rmse = None
        fog_limit = FOG_LIMIT
        candidate = None
        job_id = None
        trial_code = None
        qualified = None
        margin = None
        reason = None
        method = None

    values = _evaluate_candidate(conn, request_row, _MeterCandidate(), source="meter")
    values["source"] = "retest" if form.purpose == "retest" else "meter"
    observation = _insert_observation(conn, values)
    event(
        conn,
        round_row["id"],
        "meter_recorded",
        request_id=request_row["id"],
        detail={
            "serial": form.serial,
            "observation_id": observation["id"],
            "purpose": form.purpose,
            "qualified": observation["qualified"],
            "reason": observation["reason"],
        },
        actor=actor,
    )

    assignment = conn.execute(
        """
        SELECT * FROM allocation_assignments
        WHERE request_id=%s AND status IN ('allocated','claimed')
        ORDER BY id DESC LIMIT 1 FOR UPDATE
        """,
        (request_row["id"],),
    ).fetchone()

    action = "evidence_updated"
    reconcile_reason = "meter_evidence_updated"
    if assignment is not None and assignment["serial"] == form.serial:
        if assignment["status"] == "claimed":
            if form.purpose == "retest":
                if observation["qualified"]:
                    conn.execute(
                        "UPDATE allocation_assignments SET recheck_required=false WHERE id=%s",
                        (assignment["id"],),
                    )
                    action = "retest_passed_kept_original_class"
                    event(
                        conn,
                        round_row["id"],
                        "retest_passed",
                        request_id=request_row["id"],
                        assignment_id=assignment["id"],
                        detail={"observation_id": observation["id"]},
                        actor=actor,
                    )
                else:
                    conn.execute(
                        "UPDATE allocation_assignments SET recheck_required=true WHERE id=%s",
                        (assignment["id"],),
                    )
                    action = "retest_failed_kept_original_class"
                    event(
                        conn,
                        round_row["id"],
                        "retest_failed",
                        request_id=request_row["id"],
                        assignment_id=assignment["id"],
                        detail={
                            "observation_id": observation["id"],
                            "reason": observation["reason"],
                        },
                        actor=actor,
                    )
            else:
                conn.execute(
                    "UPDATE allocation_assignments SET recheck_required=true WHERE id=%s",
                    (assignment["id"],),
                )
                action = "claimed_kept_original_class_awaiting_retest"
                event(
                    conn,
                    round_row["id"],
                    REASON_CLAIMED_RECHECK_EVENT,
                    request_id=request_row["id"],
                    assignment_id=assignment["id"],
                    detail={"observation_id": observation["id"]},
                    actor=actor,
                )
            reconcile_reason = "meter_claimed_recheck"
        elif assignment["status"] == "allocated":
            # reconcile_round withdraws every provisional assignment and plans
            # the round again; this class's old edge is the superseded one.
            action = "unclaimed_withdrawn_for_reallocation"
            reconcile_reason = "meter_superseded_unclaimed"
        else:  # pragma: no cover
            action = "assignment_not_active"
    elif assignment is not None:
        action = "different_assigned_serial_updated"

    reconcile_round(conn, code, actor=actor, reason=reconcile_reason)

    view = round_view(conn, code)
    view["meter_observation"] = observation
    view["reconciliation_action"] = action
    view["replayed"] = False
    return view


def claim(conn, code: str, form, actor: str) -> dict:
    advisory_lock(conn)
    round_row = get_round(conn, code, lock=True)

    if form.all_active:
        assignments = conn.execute(
            """
            SELECT * FROM allocation_assignments
            WHERE round_id=%s AND status='allocated' ORDER BY id FOR UPDATE
            """,
            (round_row["id"],),
        ).fetchall()
        claimed = []
        for assignment in assignments:
            row = _mark_claimed(conn, assignment, form.claim_ref, actor)
            claimed.append(row["id"])
            event(
                conn,
                round_row["id"],
                "filter_claimed",
                request_id=assignment["request_id"],
                assignment_id=assignment["id"],
                detail={"serial": assignment["serial"]},
                actor=actor,
            )
        _update_request_statuses(conn, round_row["id"])
        view = round_view(conn, code)
        view["claimed_assignment_ids"] = claimed
        view["replayed"] = False
        return view

    assignment = None
    if form.assignment_id is not None:
        assignment = conn.execute(
            "SELECT * FROM allocation_assignments WHERE id=%s AND round_id=%s FOR UPDATE",
            (form.assignment_id, round_row["id"]),
        ).fetchone()
    elif form.serial is not None:
        assignment = conn.execute(
            """
            SELECT * FROM allocation_assignments
            WHERE round_id=%s AND serial=%s AND status IN ('allocated','claimed')
            ORDER BY id DESC LIMIT 1 FOR UPDATE
            """,
            (round_row["id"], form.serial),
        ).fetchone()
    elif form.request_id is not None or form.request_code is not None:
        selector = type(
            "S",
            (),
            {
                "request_id": form.request_id,
                "request_code": form.request_code,
                "room": None,
            },
        )()
        request_row = _resolve_request(conn, round_row, selector)
        assignment = conn.execute(
            """
            SELECT * FROM allocation_assignments
            WHERE request_id=%s AND status IN ('allocated','claimed')
            ORDER BY id DESC LIMIT 1 FOR UPDATE
            """,
            (request_row["id"],),
        ).fetchone()
    else:
        raise DomainError(
            400, "Provide assignment_id, request selector, serial or all_active=true"
        )

    if assignment is None:
        raise DomainError(404, "No active allocation assignment matches the claim")
    if assignment["status"] == "withdrawn":
        raise DomainError(
            409,
            "This assignment was withdrawn and replaced; use the current assignment",
        )
    if assignment["status"] == "claimed":
        view = round_view(conn, code)
        view["replayed"] = True
        view["claimed_assignment_id"] = assignment["id"]
        return view

    row = _mark_claimed(conn, assignment, form.claim_ref, actor)
    event(
        conn,
        round_row["id"],
        "filter_claimed",
        request_id=assignment["request_id"],
        assignment_id=assignment["id"],
        detail={"serial": assignment["serial"]},
        actor=actor,
    )
    _update_request_statuses(conn, round_row["id"])
    view = round_view(conn, code)
    view["claimed_assignment_id"] = row["id"]
    view["replayed"] = False
    return view


def _mark_claimed(conn, assignment: dict, claim_ref: str | None, actor: str) -> dict:
    return conn.execute(
        """
        UPDATE allocation_assignments
        SET status='claimed', claimed_at=now(), claimed_by=%s,
            claim_ref=COALESCE(%s, claim_ref)
        WHERE id=%s
        RETURNING *
        """,
        (actor, claim_ref, assignment["id"]),
    ).fetchone()


def list_rounds(conn, room: str | None = None) -> dict:
    params: list[Any] = []
    room_filter = ""
    if room:
        room_filter = "WHERE EXISTS (SELECT 1 FROM allocation_requests q WHERE q.round_id=r.id AND q.room=%s)"
        params.append(room)
    rows = conn.execute(
        f"""
        SELECT r.*,
               COUNT(DISTINCT req.id) AS request_count,
               COUNT(DISTINCT a.id) FILTER (WHERE a.status IN ('allocated','claimed')) AS active_count,
               COUNT(DISTINCT a.id) FILTER (WHERE a.status='claimed') AS claimed_count
        FROM allocation_rounds r
        LEFT JOIN allocation_requests req ON req.round_id=r.id
        LEFT JOIN allocation_assignments a ON a.round_id=r.id
        {room_filter}
        GROUP BY r.id
        ORDER BY r.id DESC
        """,
        params,
    ).fetchall()
    return {"rounds": rows}


def latest_round_for_room(conn, room: str) -> dict:
    row = conn.execute(
        """
        SELECT r.code
        FROM allocation_rounds r
        JOIN allocation_requests q ON q.round_id = r.id
        WHERE q.room=%s
        ORDER BY r.id DESC
        LIMIT 1
        """,
        (room,),
    ).fetchone()
    if row is None:
        raise DomainError(404, f"No allocation round found for darkroom {room}")
    return round_view(conn, row["code"])


def round_view(conn, code: str) -> dict:
    round_row = get_round(conn, code)
    requests = conn.execute(
        "SELECT * FROM allocation_requests WHERE round_id=%s ORDER BY id",
        (round_row["id"],),
    ).fetchall()
    observations = _latest_observations(conn, round_row["id"])
    assignments = conn.execute(
        "SELECT * FROM allocation_assignments WHERE round_id=%s ORDER BY id",
        (round_row["id"],),
    ).fetchall()
    active = [
        item for item in assignments if item["status"] in ("allocated", "claimed")
    ]
    claimed = [item for item in active if item["status"] == "claimed"]
    plan = _plan_from_rows(requests, observations, claimed)
    plan_by_request = {item["request_id"]: item for item in plan["assignments"]}
    missing_by_request = {item["request_id"]: item for item in plan["unassigned"]}
    active_by_request = {item["request_id"]: item for item in active}

    observation_by_request_serial = {
        (row["request_id"], row["serial"]): row for row in observations
    }
    request_views = []
    allocations = []
    missing = []

    for request in requests:
        req_observations = [
            row for row in observations if row["request_id"] == request["id"]
        ]
        candidates = []
        for obs in sorted(req_observations, key=lambda row: row["serial"]):
            candidates.append(
                {
                    "serial": obs["serial"],
                    "qualified": obs["qualified"],
                    "effective": obs["effective"],
                    "source": obs["source"],
                    "predicted_fog": obs["predicted_fog"],
                    "training_rmse": obs["training_rmse"],
                    "fog_limit": obs["fog_limit"],
                    "margin": obs["margin"],
                    "reason": obs["reason"],
                    "method": obs["method"],
                    "meter_ref": obs["meter_ref"],
                    "observed_at": obs["created_at"],
                    "superseded_at": obs["superseded_at"],
                    "observation_id": obs["id"],
                }
            )

        active_assignment = active_by_request.get(request["id"])
        plan_assignment = plan_by_request.get(request["id"])
        assignment_view = None
        if active_assignment is not None:
            obs = observation_by_request_serial.get(
                (request["id"], active_assignment["serial"])
            )
            assignment_view = {
                "id": active_assignment["id"],
                "serial": active_assignment["serial"],
                "status": active_assignment["status"],
                "recheck_required": active_assignment["recheck_required"],
                "assigned_at": active_assignment["assigned_at"],
                "claimed_at": active_assignment["claimed_at"],
                "claimed_by": active_assignment["claimed_by"],
                "claim_ref": active_assignment["claim_ref"],
                "withdraw_reason": active_assignment["withdraw_reason"],
                "observation_id": active_assignment["observation_id"],
                "predicted_fog": obs["predicted_fog"] if obs else None,
                "training_rmse": obs["training_rmse"] if obs else None,
                "margin": obs["margin"]
                if obs
                else (plan_assignment or {}).get("margin"),
                "qualified": obs["qualified"] if obs else True,
            }
            allocation_item = {
                "request_id": request["id"],
                "request_code": request["request_code"],
                "class_code": request["class_code"],
                "class_name": request["class_name"],
                "class_size": request["class_size"],
                "room": request["room"],
                "paper_batch": request["paper_batch"],
                "assignment_id": active_assignment["id"],
                "serial": active_assignment["serial"],
                "status": active_assignment["status"],
                "recheck_required": active_assignment["recheck_required"],
                "margin": assignment_view["margin"],
            }
            allocations.append(allocation_item)

        missing_item = missing_by_request.get(request["id"])
        if missing_item is not None:
            missing.append(
                {
                    "request_id": request["id"],
                    "request_code": request["request_code"],
                    "class_code": request["class_code"],
                    "class_name": request["class_name"],
                    "class_size": request["class_size"],
                    "room": request["room"],
                    "paper_batch": request["paper_batch"],
                    "reason_code": missing_item["reason_code"],
                    "reason": missing_item["reason"],
                    "candidate_serials": missing_item.get("candidate_serials", []),
                    "best_serial": missing_item.get("best_serial"),
                    "best_margin": missing_item.get("best_margin"),
                    "candidates": missing_item.get("candidates"),
                }
            )

        request_views.append(
            {
                "id": request["id"],
                "code": request["request_code"],
                "request_code": request["request_code"],
                "room": request["room"],
                "class_code": request["class_code"],
                "class_name": request["class_name"],
                "class_size": request["class_size"],
                "priority": request["priority"],
                "paper_batch": request["paper_batch"],
                "status": request["status"],
                "assignment": assignment_view,
                "candidates": candidates,
                "missing_reason": None
                if assignment_view
                else (missing_item or {}).get("reason"),
                "missing_reason_code": None
                if assignment_view
                else (missing_item or {}).get("reason_code"),
            }
        )

    events = conn.execute(
        "SELECT * FROM allocation_events WHERE round_id=%s ORDER BY id DESC LIMIT 100",
        (round_row["id"],),
    ).fetchall()

    return {
        "code": round_row["code"],
        "round": round_row,
        "status": round_row["status"],
        "policy": plan["policy"],
        "summary": {
            **plan["summary"],
            "claimed_count": sum(1 for item in active if item["status"] == "claimed"),
            "allocated_count": sum(
                1 for item in active if item["status"] == "allocated"
            ),
            "recheck_count": sum(1 for item in active if item["recheck_required"]),
        },
        "requests": request_views,
        "allocations": allocations,
        "missing": missing,
        "assignments": assignments,
        "events": events,
    }
