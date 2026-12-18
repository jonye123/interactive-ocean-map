"""Load the committed snapshot (web/data/region_stats.json) into the database.

Run:  python pipeline/load_snapshot.py

Useful for trying the API without downloading anything from NOAA. The snapshot holds one
time step per variable, so history charts will have a single point until you run ingest.py.
"""
import json
from pathlib import Path

import db
from config import VARIABLES

SNAPSHOT = Path(__file__).resolve().parent.parent / "web" / "data" / "region_stats.json"


def main():
    snap = json.loads(SNAPSHOT.read_text())
    with db.connect() as conn:
        db.upsert_variables(conn, VARIABLES)
        for key, meta in snap["variables"].items():
            if not meta.get("time"):
                continue
            stats = {rid: vals[key] for rid, vals in snap["regions"].items() if key in vals}
            with db.ingest_run(conn, key, "snapshot") as run:
                run["data_time"] = meta["time"]
                run["rows_written"] = db.upsert_stats(conn, key, meta["time"], stats)
            print(f"{key} @ {meta['time']}: {len(stats)} regions")


if __name__ == "__main__":
    main()
