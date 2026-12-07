"""Expose simulated darkroom setup, paper evidence and replacement APIs."""
from fastapi import APIRouter,Depends

from core.access import allow
from core.db import transaction
from domain import exposure_trials,filter_calibration,installation,photometric_evidence
from domain.contracts import CalibrateInput,CouponInput,PhotometerInput,ReleaseInput,TrialInput

router=APIRouter(tags=["暗房滤片与复照"])


@router.get("/darkrooms/{code}")
def room(code: str,_actor=Depends(allow())):
    with transaction() as c:
        room=installation.room(c,code)
        return {"room":room,"paper":c.execute("SELECT * FROM paper_batches ORDER BY batch").fetchall(),
                "filters":c.execute("SELECT * FROM red_filters WHERE frame_family=%s ORDER BY serial",
                                    (room["frame_family"],)).fetchall()}


@router.post("/photometric-reference",status_code=201)
def reference(body: CalibrateInput,_actor=Depends(allow("admin"))):
    with transaction() as c:
        return photometric_evidence.add_reference(c,body)


@router.post("/filter-trials",status_code=201)
def trial(body: TrialInput,actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return exposure_trials.create(c,body,actor["username"])


@router.get("/filter-trials/{code}")
def record(code: str,_actor=Depends(allow())):
    with transaction() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return {"trial":exposure_trials.read(c,code),"photometer":photometric_evidence.latest_meter(c,code),
                "paper_exposure":photometric_evidence.latest_exposure(c,code),"release":filter_calibration.release(c,code)}


@router.post("/filter-trials/{code}/photometer",status_code=201)
def measure(code: str,body: PhotometerInput,_actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return photometric_evidence.append_meter(c,code,body)


@router.post("/filter-trials/{code}/fog-model",status_code=202)
def model(code: str,_actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return filter_calibration.queue(c,code)


@router.post("/filter-trials/{code}/paper-exposure",status_code=201)
def paper(code: str,body: CouponInput,actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return photometric_evidence.witness(c,code,body,actor["username"])


@router.post("/filter-trials/{code}/replacement",status_code=201)
def swap(code: str,body: ReleaseInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return filter_calibration.sign(c,code,body,actor["username"])
