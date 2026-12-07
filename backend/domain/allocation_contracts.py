"""Request models for concurrent class filter allocation."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.contracts import Code, Signal


class FlexInput(BaseModel):
    """Allocation inputs tolerate caller aliases and optional extra fields."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


def _alias(data: dict[str, Any], target: str, aliases: tuple[str, ...]) -> None:
    if data.get(target) not in (None, ""):
        return
    for alias in aliases:
        value = data.get(alias)
        if value not in (None, ""):
            data[target] = value
            return


class AllocationCandidateInput(FlexInput):
    serial: Code
    job_id: int | None = Field(default=None, gt=0)
    trial_code: Code | None = None
    meter_ref: Code | None = None

    blue: Signal | None = None
    green: Signal | None = None
    red: Signal | None = None
    minutes: float | None = Field(default=None, gt=0, le=45, multiple_of=0.01)

    predicted_fog: float | None = Field(default=None, ge=0, le=1)
    training_rmse: float | None = Field(default=None, ge=0, le=1)
    margin: float | None = Field(default=None, ge=-1, le=1)
    fog_limit: float = Field(default=0.050, ge=0, le=1)
    qualified: bool | None = None
    reason: str | None = Field(default=None, max_length=300)
    method: str | None = Field(default=None, max_length=80)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"serial": data}
        if not isinstance(data, dict):
            return data
        data = dict(data)
        _alias(
            data,
            "serial",
            ("filter_serial", "candidate_serial", "filter", "serial_number", "code"),
        )
        _alias(
            data,
            "predicted_fog",
            ("predicted", "prediction", "fog_prediction", "estimated_fog", "predicted"),
        )
        _alias(
            data, "training_rmse", ("rmse", "residual_rmse", "root_mean_squared_error")
        )
        _alias(data, "meter_ref", ("meter_run_ref", "reading_ref"))
        nested = data.get("reading") or data.get("meter") or data.get("signals")
        if isinstance(nested, dict):
            for key in ("blue", "green", "red", "minutes", "meter_ref"):
                data.setdefault(key, nested.get(key))
        return data


class AllocationRequestInput(FlexInput):
    room: Code
    paper_batch: Code
    request_code: Code | None = None
    class_code: Code | None = None
    class_name: str | None = Field(default=None, max_length=120)
    class_size: int = Field(default=1, ge=1, le=100_000)
    priority: int = Field(default=0, ge=-10_000, le=10_000)
    candidates: list[AllocationCandidateInput] = Field(default_factory=list)
    candidate_serials: list[Code] = Field(default_factory=list)
    idempotency_key: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        _alias(
            data,
            "room",
            ("room_code", "darkroom", "darkroom_code", "darkroom_code_value", "roomId"),
        )
        _alias(
            data,
            "paper_batch",
            ("batch", "paper", "paper_batch_code", "paperBatch", "batch_code"),
        )
        _alias(
            data,
            "request_code",
            (
                "code",
                "request_id_code",
                "class_request_code",
                "allocation_request_code",
            ),
        )
        _alias(data, "class_code", ("class_id", "group_code", "group_id", "classCode"))
        _alias(data, "class_name", ("class_label", "group_name", "name", "className"))
        _alias(
            data,
            "class_size",
            (
                "class_count",
                "student_count",
                "students",
                "people",
                "people_count",
                "headcount",
                "size",
                "number_of_students",
                "student_number",
                "classSize",
            ),
        )
        _alias(data, "priority", ("weight", "rank", "priority_weight"))
        _alias(data, "idempotency_key", ("idempotencyKey", "request_key", "key"))

        if data.get("class_size") in (None, ""):
            label = " ".join(
                str(data.get(key, ""))
                for key in ("class_name", "class_code", "request_code")
            )
            if any(
                token in label
                for token in ("大班", "大 班", "large", "Large", "BIG", "big")
            ):
                data["class_size"] = 40
            elif any(
                token in label for token in ("小班", "小 班", "small", "Small", "SMALL")
            ):
                data["class_size"] = 20
            else:
                data["class_size"] = 1

        # Common compact forms: {"candidates": ["R-1", {"serial": "R-2", ...}]}
        raw_candidates = data.get("candidates")
        if isinstance(raw_candidates, list):
            normalized: list[Any] = []
            for item in raw_candidates:
                if isinstance(item, str):
                    normalized.append({"serial": item})
                elif isinstance(item, dict):
                    item = dict(item)
                    _alias(
                        item, "serial", ("filter_serial", "candidate_serial", "filter")
                    )
                    normalized.append(item)
                else:
                    normalized.append(item)
            data["candidates"] = normalized

        raw_serials = data.get("candidate_serials")
        if raw_serials is None and isinstance(data.get("serials"), list):
            data["candidate_serials"] = [str(item) for item in data["serials"]]
        return data


class AllocationBatchInput(FlexInput):
    code: Code | None = None
    lesson_ref: Code | None = None
    requests: list[AllocationRequestInput] = Field(min_length=1, max_length=50)
    idempotency_key: Code | None = None
    policy: Literal["coverage_then_margin", "weighted_margin"] = "coverage_then_margin"

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        _alias(
            data,
            "code",
            (
                "round_code",
                "session_code",
                "lesson_code",
                "allocation_code",
                "roundCode",
            ),
        )
        _alias(
            data, "lesson_ref", ("lesson", "lesson_id", "class_session", "lessonRef")
        )
        _alias(data, "idempotency_key", ("idempotencyKey", "request_key", "key"))
        if not data.get("requests"):
            for alias in (
                "classes",
                "items",
                "allocations",
                "submissions",
                "requests_payload",
            ):
                if isinstance(data.get(alias), list):
                    data["requests"] = data[alias]
                    break
        return data


class AllocationRequestSubmitInput(AllocationRequestInput):
    """One class joining an existing allocation round."""


class AllocationMeterInput(FlexInput):
    serial: Code
    request_id: int | None = Field(default=None, gt=0)
    request_code: Code | None = None
    room: Code | None = None
    class_code: Code | None = None

    blue: Signal
    green: Signal
    red: Signal
    minutes: float = Field(gt=0, le=45, multiple_of=0.01)
    meter_ref: Code | None = None
    purpose: Literal["supersede", "late", "retest", "meter"] = "supersede"
    idempotency_key: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        _alias(data, "serial", ("filter_serial", "candidate_serial", "filter"))
        _alias(data, "request_code", ("code", "class_request_code"))
        _alias(data, "room", ("room_code", "darkroom"))
        _alias(data, "meter_ref", ("meter_run_ref", "reading_ref"))
        _alias(data, "idempotency_key", ("idempotencyKey", "request_key", "key"))
        _alias(data, "purpose", ("event_type", "reading_purpose"))
        return data


class AllocationClaimInput(FlexInput):
    assignment_id: int | None = Field(default=None, gt=0)
    request_id: int | None = Field(default=None, gt=0)
    request_code: Code | None = None
    serial: Code | None = None
    claim_ref: Code | None = None
    all_active: bool = False
    idempotency_key: Code | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        _alias(data, "assignment_id", ("assignment", "allocation_id"))
        _alias(data, "request_code", ("code", "class_code", "requestCode"))
        _alias(data, "serial", ("filter_serial", "candidate_serial"))
        _alias(data, "claim_ref", ("receipt_ref", "handover_ref", "claimRef"))
        _alias(data, "idempotency_key", ("idempotencyKey", "request_key", "key"))
        if data.get("all") is True or data.get("claim_all") is True:
            data["all_active"] = True
        return data
