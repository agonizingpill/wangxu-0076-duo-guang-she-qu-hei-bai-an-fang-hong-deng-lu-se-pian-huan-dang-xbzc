"""Pin a trial to the former filter and a traceable paper batch."""
from core.errors import DomainError
from domain.installation import fit_candidate,room


def create(conn,data,actor):
    station=room(conn,data.room,lock=True)
    if station["installed_serial"] != data.current_serial or data.current_serial == data.candidate_serial:
        raise DomainError(409,"Check the current filter serial before scheduling a replacement")
    fit_candidate(conn,station,data.candidate_serial)
    return conn.execute(
        """
        INSERT INTO filter_trials(code,room,current_serial,candidate_serial,paper_batch,opened_by)
        VALUES (%s,%s,%s,%s,%s,%s) RETURNING *
        """,(data.code,data.room,data.current_serial,data.candidate_serial,data.paper_batch,actor),
    ).fetchone()


def read(conn,code,lock=False):
    query = """
    SELECT t.*,p.paper_class FROM filter_trials t JOIN paper_batches p ON p.batch=t.paper_batch WHERE t.code=%s
    """
    if lock:
        query += " FOR UPDATE OF t"
    record=conn.execute(query,(code,)).fetchone()
    if not record:
        raise DomainError(404,"Darkroom relighting trial not found")
    return record


def editable(conn,code):
    record=read(conn,code,lock=True)
    station=room(conn,record["room"],lock=True)
    if conn.execute("SELECT 1 FROM filter_releases WHERE trial=%s",(code,)).fetchone():
        raise DomainError(409,"The signed filter replacement is sealed")
    if station["installed_serial"] != record["current_serial"]:
        raise DomainError(409,"Previously installed filter serial changed during this trial")
    return record,station
