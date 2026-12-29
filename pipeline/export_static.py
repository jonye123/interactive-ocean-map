"""Write the newest 5° numbers from the database to web/data/region_stats.json.

Run:  python pipeline/export_static.py

The database is the source of truth. This JSON file is a derived copy that lets the map
work with no API at all (for example as a static preview). If the two ever disagree,
re-run this script; never edit the JSON by hand.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import db

OUT = Path(__file__).resolve().parent.parent / "web" / "data" / "region_stats.json"


def main():
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("select key, label, units, source, dataset from variables order by key")
        variables = {k: {"label": l, "units": u, "source": s, "dataset": d, "time": None}
                     for k, l, u, s, d in cur.fetchall()}
        cur.execute("select region_id from regions where scheme = 'grid5' order by region_id")
        regions = {r[0]: {} for r in cur.fetchall()}
        # Newest time step per variable, then every region's row at that time.
        cur.execute("""
            select s.variable, s.time, s.region_id, s.mean, s.min, s.max, s.n
            from region_stats s
            join regions r on r.region_id = s.region_id and r.scheme = 'grid5'
            join (select key as variable, (select max(time) from region_stats where variable = key) as time
                  from variables) latest using (variable, time)
        """)
        for var, t, rid, mean, mn, mx, n in cur.fetchall():
            variables[var]["time"] = t.isoformat().replace("+00:00", "Z")
            row = {"mean": mean}
            if mn is not None:
                row.update(min=mn, max=mx, n=n)
            regions[rid][var] = row
    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "variables": variables, "regions": regions}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
