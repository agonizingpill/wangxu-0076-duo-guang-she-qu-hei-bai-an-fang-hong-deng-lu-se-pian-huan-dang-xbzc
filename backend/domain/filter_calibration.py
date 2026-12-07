"""Queue evidence-specific inference and atomically release the observed filter."""
from decimal import Decimal

from core.errors import DomainError
from core.jobs import enqueue
from domain.exposure_trials import editable
from domain.installation import fit_candidate
from domain.photometric_evidence import latest_exposure,latest_meter,references
from domain.principal_response import assess,fingerprint


def queue(conn,code):
    editable(conn,code)
    reading=latest_meter(conn,code)
    if not reading:
        raise DomainError(409,"Take a photometer reading before estimating fog")
    return enqueue(conn,"model_darkroom_fog",{"trial":code,"meter":reading["id"]})


def model(conn,code,meter):
    record,_=editable(conn,code)
    reading=latest_meter(conn,code)
    if reading["id"] != meter:
        raise DomainError(409,"A newer photometer reading supersedes the queued exposure")
    return {"trial":code,"photometer":meter,"paper_class":record["paper_class"],
            **assess(references(conn,record["paper_class"]),reading)}


def sign(conn,code,form,actor):
    trial,station=editable(conn,code)
    if form.fitted_serial != trial["candidate_serial"]:
        raise DomainError(409,"Fitted serial does not match the evaluated candidate")
    fit_candidate(conn,station,form.fitted_serial)
    task=conn.execute("SELECT kind,status,result FROM jobs WHERE id=%s",(form.job_id,)).fetchone()
    meter=latest_meter(conn,code)
    if not task or task["status"]!="succeeded" or task["kind"]!="model_darkroom_fog" or meter is None:
        raise DomainError(409,"A completed photometric prediction is required")
    estimate=task["result"]
    if (estimate["trial"],estimate["photometer"],estimate["finding"]) != (code,meter["id"],"ready"):
        raise DomainError(409,"Current filter and paper did not clear the predicted fog threshold")
    if estimate["training_sha256"] != fingerprint(references(conn,trial["paper_class"])):
        raise DomainError(409,"Paper reference evidence changed since prediction")
    witness=latest_exposure(conn,code)
    if not witness or witness["id"]!=form.exposure or witness["meter_run"]!=meter["id"]:
        raise DomainError(409,"A current exposed and unexposed pair witnessed in this room must be recorded")
    if witness["inspected_by"]==actor:
        raise DomainError(409,"Independent exposure witness and release signature required")
    observed=witness["exposed_density"]-witness["control_density"]
    if not Decimal("-.010")<=observed<=Decimal(".050"):
        raise DomainError(409,"Physical coupon shows excessive fog or reversed controls")
    result=conn.execute(
        """
        INSERT INTO filter_releases(trial,job_id,exposure,seating_ref,signed_by)
        VALUES(%s,%s,%s,%s,%s) RETURNING *
        """,(code,form.job_id,form.exposure,form.seating_ref,actor),
    ).fetchone()
    conn.execute("UPDATE installed_filters SET serial=%s WHERE room=%s",(form.fitted_serial,trial["room"]))
    return {**result,"installed_serial":form.fitted_serial,"observed_fog":float(observed)}


def release(conn,code):
    return conn.execute("SELECT * FROM filter_releases WHERE trial=%s",(code,)).fetchone()
