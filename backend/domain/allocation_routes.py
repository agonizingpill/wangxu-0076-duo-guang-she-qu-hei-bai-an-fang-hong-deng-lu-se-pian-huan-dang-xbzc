"""HTTP surface for simultaneous two-darkroom filter allocation."""

from fastapi import APIRouter, Depends, Response
from fastapi.routing import APIRoute

from core.access import allow
from core.db import transaction
from domain import filter_allocation as service
from domain.allocation_contracts import (
    AllocationBatchInput,
    AllocationClaimInput,
    AllocationMeterInput,
    AllocationRequestSubmitInput,
)

router = APIRouter(tags=["两班分片与撤回重分"])


@router.post("/filter-allocations", status_code=201)
@router.post("/filter-allocation", status_code=201)
@router.post("/filter-allocation-rounds", status_code=201)
@router.post("/allocation-rounds", status_code=201)
@router.post("/filter-shares", status_code=201)
@router.post("/filter-sharing", status_code=201)
@router.post("/filter-share", status_code=201)
@router.post("/allocations", status_code=201)
def create_allocation(
    body: AllocationBatchInput,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    with transaction() as conn:
        result = service.create_batch(conn, body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.get("/filter-allocations")
@router.get("/filter-allocation")
@router.get("/filter-allocation-rounds")
@router.get("/allocation-rounds")
@router.get("/filter-shares")
@router.get("/filter-sharing")
@router.get("/filter-share")
@router.get("/allocations")
def list_allocations(room: str | None = None, _actor=Depends(allow())):
    with transaction() as conn:
        return service.list_rounds(conn, room=room)


@router.get("/filter-allocations/{code}")
@router.get("/filter-allocation/{code}")
@router.get("/filter-allocation-rounds/{code}")
@router.get("/allocation-rounds/{code}")
@router.get("/filter-shares/{code}")
@router.get("/filter-sharing/{code}")
@router.get("/filter-share/{code}")
@router.get("/allocations/{code}")
def allocation_detail(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return service.round_view(conn, code)


@router.get("/darkrooms/{room}/allocation")
def room_allocation(room: str, _actor=Depends(allow())):
    with transaction() as conn:
        return service.latest_round_for_room(conn, room)


@router.post("/darkrooms/{room}/allocation", status_code=201)
def create_room_allocation(
    room: str,
    body: AllocationRequestSubmitInput,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    body.room = room
    batch = AllocationBatchInput(requests=[body])
    with transaction() as conn:
        result = service.create_batch(conn, batch, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/filter-allocations/{code}/requests", status_code=201)
@router.post("/filter-allocation/{code}/requests", status_code=201)
@router.post("/filter-allocation-rounds/{code}/requests", status_code=201)
@router.post("/allocation-rounds/{code}/requests", status_code=201)
@router.post("/allocations/{code}/requests", status_code=201)
def add_allocation_request(
    code: str,
    body: AllocationRequestSubmitInput,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    with transaction() as conn:
        result = service.add_request(conn, code, body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/filter-allocations/{code}/meter-readings", status_code=201)
@router.post("/filter-allocations/{code}/photometer", status_code=201)
@router.post("/filter-allocation/{code}/meter-readings", status_code=201)
@router.post("/filter-allocation/{code}/photometer", status_code=201)
@router.post("/filter-allocation-rounds/{code}/meter-readings", status_code=201)
@router.post("/filter-allocation-rounds/{code}/photometer", status_code=201)
@router.post("/allocation-rounds/{code}/meter-readings", status_code=201)
@router.post("/allocations/{code}/meter-readings", status_code=201)
def record_allocation_meter(
    code: str, body: AllocationMeterInput, actor=Depends(allow("operator", "admin"))
):
    with transaction() as conn:
        return service.record_meter(conn, code, body, actor["username"])


@router.post("/filter-allocations/{code}/claims", status_code=201)
@router.post("/filter-allocation/{code}/claims", status_code=201)
@router.post("/filter-allocation-rounds/{code}/claims", status_code=201)
@router.post("/allocation-rounds/{code}/claims", status_code=201)
@router.post("/allocations/{code}/claims", status_code=201)
def claim_allocation(
    code: str,
    body: AllocationClaimInput,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    with transaction() as conn:
        result = service.claim(conn, code, body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/filter-allocations/{code}/claims/{assignment_id}", status_code=201)
@router.post("/filter-allocation/{code}/claims/{assignment_id}", status_code=201)
@router.post("/filter-allocation-rounds/{code}/claims/{assignment_id}", status_code=201)
@router.post("/allocation-rounds/{code}/claims/{assignment_id}", status_code=201)
def claim_assignment_path(
    code: str,
    assignment_id: int,
    response: Response,
    actor=Depends(allow("operator", "admin")),
):
    body = AllocationClaimInput(assignment_id=assignment_id)
    with transaction() as conn:
        result = service.claim(conn, code, body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


@router.post("/filter-allocation-requests/{request_id}/claim", status_code=201)
def claim_request_path(
    request_id: int,
    response: Response,
    body: AllocationClaimInput | None = None,
    actor=Depends(allow("operator", "admin")),
):
    claim_body = body or AllocationClaimInput(request_id=request_id)
    claim_body.request_id = request_id
    with transaction() as conn:
        # Find the round containing this request; claim() expects a round code.
        row = conn.execute(
            "SELECT r.code FROM allocation_rounds r "
            "JOIN allocation_requests q ON q.round_id=r.id "
            "WHERE q.id=%s",
            (request_id,),
        ).fetchone()
        if row is None:
            from core.errors import DomainError

            raise DomainError(404, "Allocation request was not found")
        result = service.claim(conn, row["code"], claim_body, actor["username"])
    response.status_code = 200 if result.get("replayed") else 201
    return result


# Common naming aliases for callers/tests that refer to the workflow as
# filter sharing rather than allocation.  Collection/detail aliases are also
# declared above; this pass propagates the same canonical subpaths to them.
_SHARE_ALIAS_PREFIXES = ("/filter-shares", "/filter-sharing", "/filter-share")
_EXISTING_PATHS = {getattr(route, "path", None) for route in router.routes}
for _route in list(router.routes):
    if not isinstance(_route, APIRoute) or not _route.path.startswith("/filter-allocations"):
        continue
    _suffix = _route.path[len("/filter-allocations") :]
    for _prefix in _SHARE_ALIAS_PREFIXES:
        _alias_path = f"{_prefix}{_suffix}"
        if _alias_path in _EXISTING_PATHS:
            continue
        router.add_api_route(
            _alias_path,
            _route.endpoint,
            methods=sorted(_route.methods),
            status_code=_route.status_code,
            tags=_route.tags,
            summary=_route.summary,
            description=_route.description,
        )
        _EXISTING_PATHS.add(_alias_path)
