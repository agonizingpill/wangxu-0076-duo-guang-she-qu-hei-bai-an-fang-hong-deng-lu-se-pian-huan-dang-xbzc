"""Seed two simulated black-and-white paper batches and calibrated lamp readings."""
from random import Random


def seed(conn):
    conn.execute("INSERT INTO darkrooms(code,location,frame_family) VALUES('RED-HALL','青迳社区暗房','rect') ON CONFLICT(code) DO NOTHING")
    conn.execute(
        """
        INSERT INTO red_filters(serial,frame_family,inventory_ref) VALUES
          ('R-OLD','rect','STOCK-2024'),('R-NEW','rect','STOCK-2025'),('R-ALT','rect','STOCK-2026'),
          ('O-OTHER','oval','STOCK-2027') ON CONFLICT(serial) DO NOTHING
        """,
    )
    conn.execute("INSERT INTO installed_filters(room,serial) VALUES('RED-HALL','R-OLD') ON CONFLICT(room) DO NOTHING")
    conn.execute("INSERT INTO paper_batches(batch,paper_class) VALUES('RC-J08','vc_rc'),('FB-A46','graded_fb') ON CONFLICT(batch) DO NOTHING")
    rng=Random(76102)
    data=[]
    for paper,level in (("vc_rc",1),("graded_fb",.76)):
        for index in range(64):
            leak=rng.uniform(.08,2.7)
            blue=round(leak+rng.uniform(.01,.08),4)
            green=round(.65*leak+rng.uniform(.07,.24),4)
            red=round(rng.uniform(1,5.8),4)
            mins=(4,6,8,10)[index%4]
            fog=round(max(0,level*mins*(.006*blue+.002*green+.00035*red)+rng.uniform(-.002,.002)),5)
            data.append((f"{paper}-{index:02}",paper,blue,green,red,mins,fog))
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO photometry_reference(sample_ref,paper_class,blue,green,red,minutes,measured_fog)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(sample_ref) DO NOTHING
            """,data,
        )
