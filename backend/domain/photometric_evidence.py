"""Store calibrated signals and reject mixed paper or stale exposure witnesses."""
from core.errors import DomainError
from domain.exposure_trials import editable


def add_reference(conn,form):
    return conn.execute(
        """
        INSERT INTO photometry_reference(sample_ref,paper_class,blue,green,red,minutes,measured_fog)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """,(form.sample_ref,form.paper_class,form.blue,form.green,form.red,form.minutes,form.measured_fog),
    ).fetchone()


def references(conn,paper):
    return conn.execute(
        "SELECT * FROM photometry_reference WHERE paper_class=%s ORDER BY sample_ref LIMIT 500",(paper,),
    ).fetchall()


def append_meter(conn,code,reading):
    editable(conn,code)
    return conn.execute(
        """
        INSERT INTO photometer_runs(trial,meter_ref,blue,green,red,minutes) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *
        """,(code,reading.meter_ref,reading.blue,reading.green,reading.red,reading.minutes),
    ).fetchone()


def latest_meter(conn,code):
    return conn.execute("SELECT * FROM photometer_runs WHERE trial=%s ORDER BY id DESC LIMIT 1",(code,)).fetchone()


def witness(conn,code,form,actor):
    trial,_=editable(conn,code)
    if form.paper_batch != trial["paper_batch"]:
        raise DomainError(409,"Exposed and control pieces must be cut from the same specified paper batch")
    if form.control_ref == form.exposed_ref:
        raise DomainError(409,"Control and exposed coupon IDs must identify two different pieces")
    meter=latest_meter(conn,code)
    if not meter or meter["id"] != form.meter_run:
        raise DomainError(409,"Paper witnesses must follow the current photometer reading")
    return conn.execute(
        """
        INSERT INTO paper_exposures(trial,meter_run,control_ref,exposed_ref,control_density,exposed_density,inspected_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """,(code,form.meter_run,form.control_ref,form.exposed_ref,form.control_density,form.exposed_density,actor),
    ).fetchone()


def latest_exposure(conn,code):
    return conn.execute("SELECT * FROM paper_exposures WHERE trial=%s ORDER BY id DESC LIMIT 1",(code,)).fetchone()
