"""Lock a darkroom's installed filter and verify the physical frame."""
from core.errors import DomainError


def room(conn,code,lock=False):
    query = """
    SELECT r.*,i.serial AS installed_serial FROM darkrooms r JOIN installed_filters i ON i.room=r.code WHERE r.code=%s
    """
    if lock:
        query += " FOR UPDATE OF r,i"
    item = conn.execute(query,(code,)).fetchone()
    if not item:
        raise DomainError(404,"Darkroom equipment not found")
    return item


def fit_candidate(conn,info,serial):
    candidate = conn.execute("SELECT * FROM red_filters WHERE serial=%s FOR UPDATE",(serial,)).fetchone()
    if not candidate or candidate["frame_family"] != info["frame_family"]:
        raise DomainError(409,"Candidate filter does not fit this red-lamp frame")
    if conn.execute("SELECT 1 FROM installed_filters WHERE serial=%s AND room<>%s",
                    (serial,info["code"])).fetchone():
        raise DomainError(409,"Candidate filter is installed in another room")
