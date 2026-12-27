"""Download surface data, summarise it per region, save to the database.

Run (database must be up and regions loaded, see README):
    python pipeline/ingest.py                    # newest time step of every variable
    python pipeline/ingest.py --months-back 12   # also backfill the 12 months before that
    python pipeline/ingest.py --month 2026-06    # one specific month
    python pipeline/ingest.py --variables sst,salinity

Sources: NOAA ERDDAP (no login) for satellite data, and Copernicus Marine (free login, see
copernicus.py) for model chemistry: oxygen, pH, nitrate, phosphate.

This is the "batch job" in the system design: it does the slow, heavy work (downloading
satellite grids) ahead of time, so the API only reads small precomputed rows.

For each variable and each requested time:
  1. Ask ERDDAP for that time step, sampled every ~1 degree (the `stride`).
  2. Drop land / cloud points (ERDDAP returns them as null).
  3. Put each sample in its region and keep count, mean, min and max.
  4. Upsert the result into region_stats, logging the attempt in ingest_runs.
Each (variable, time) is its own transaction, so one failure doesn't lose the others.
"""
import argparse
import sys
from datetime import date

import requests

import db
from config import ERDDAP, LAT_MAX, LAT_MIN, LON_MAX, LON_MIN, VARIABLES
from regions import cell_of, region_id


def lon_ranges(cfg):
    """ERDDAP longitude ranges to request, in the dataset's own convention."""
    if cfg["lon360"]:
        return [(LON_MIN, LON_MAX)]
    # A -180..180 dataset needs two requests: west of the antimeridian
    # (120E..180) and east of it (180..70W, written as -180..-70).
    return [(LON_MIN, 179.99), (-179.99, LON_MAX - 360.0)]


def griddap_url(cfg, lon0, lon1, when="last"):
    """`when` is 'last' or an ISO date; ERDDAP picks the nearest time step to a date."""
    s = cfg["stride"]
    t = "[(last)]" if when == "last" else f"[({when}T00:00:00Z)]"
    lat = f"[({LAT_MAX}):{s}:({LAT_MIN})]" if cfg["lat_desc"] else f"[({LAT_MIN}):{s}:({LAT_MAX})]"
    query = f"{cfg['var']}{t}{cfg['extra']}{lat}[({lon0}):{s}:({lon1})]"
    return f"{ERDDAP}/griddap/{cfg['dataset']}.json?{query}"


def fetch(cfg, when="last"):
    """Yield (time, lat, lon360, value) for every non-null sample, from the right source."""
    if cfg.get("provider") == "copernicus":
        import copernicus  # only needed (and only installed) for Copernicus variables
        return copernicus.fetch(cfg, when)
    return fetch_erddap(cfg, when)


def fetch_erddap(cfg, when="last"):
    for lon0, lon1 in lon_ranges(cfg):
        url = griddap_url(cfg, lon0, lon1, when)
        print("  GET", url)
        resp = requests.get(url, timeout=300)
        resp.raise_for_status()
        table = resp.json()["table"]
        cols = table["columnNames"]
        it, ilat, ilon, ival = (cols.index("time"), cols.index("latitude"),
                                cols.index("longitude"), cols.index(cfg["var"]))
        for row in table["rows"]:
            if row[ival] is None:
                continue
            yield row[it], row[ilat], row[ilon] % 360, row[ival]


def summarise(samples, valid_ids):
    """Group samples by region. Returns ({region_id: stats}, newest time seen)."""
    cells, times = {}, set()
    for t, lat, lon, v in samples:
        rid = region_id(*cell_of(lat, lon))
        if rid not in valid_ids:
            continue
        times.add(t)
        c = cells.setdefault(rid, {"n": 0, "sum": 0.0, "min": v, "max": v})
        c["n"] += 1
        c["sum"] += v
        c["min"] = min(c["min"], v)
        c["max"] = max(c["max"], v)
    out = {rid: {"mean": round(c["sum"] / c["n"], 4), "min": round(c["min"], 4),
                 "max": round(c["max"], 4), "n": c["n"]}
           for rid, c in cells.items()}
    return out, (max(times) if times else None)


def mid_months(end, count):
    """The 14th of `count` months ending at `end` (a date), newest first.

    Sources answer with the time step *nearest* to the date. Some stamp a month on its 1st,
    and 15 February is exactly as close to 1 March as to 1 February, so the 15th could
    silently return March. The 14th is always closer to its own month.
    """
    y, m = end.year, end.month
    for _ in range(count):
        yield date(y, m, 14).isoformat()
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)


def ingest_one(conn, key, cfg, when, valid_ids):
    with db.ingest_run(conn, key, when) as run:
        stats, t = summarise(fetch(cfg, when), valid_ids)
        if t is None:
            raise RuntimeError("no ocean samples returned")
        run["data_time"] = t
        run["rows_written"] = db.upsert_stats(conn, key, t, stats)
    print(f"  {key} @ {t}: {len(stats)} regions")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--variables", help="comma-separated keys (default: all)")
    p.add_argument("--month", help="YYYY-MM: ingest just this month instead of the newest data")
    p.add_argument("--months-back", type=int, default=0,
                   help="after the newest data, also backfill this many earlier months")
    args = p.parse_args(argv)

    keys = args.variables.split(",") if args.variables else list(VARIABLES)
    if args.month:
        y, m = map(int, args.month.split("-"))
        whens = [date(y, m, 14).isoformat()]
    else:
        whens = ["last"]
        if args.months_back:
            today = date.today()
            whens += list(mid_months(date(today.year, today.month, 1), args.months_back + 1))[1:]

    failures = 0
    with db.connect() as conn:
        db.upsert_variables(conn, VARIABLES)
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("select region_id from regions")
            valid_ids = {r[0] for r in cur.fetchall()}
        if not valid_ids:
            sys.exit("No regions in the database yet. Run: python pipeline/regions.py --db")
        for key in keys:
            cfg = VARIABLES[key]
            print(f"{key}: {cfg['dataset']}")
            for when in whens:
                try:
                    ingest_one(conn, key, cfg, when, valid_ids)
                except Exception as e:  # keep going; the failure is logged in ingest_runs
                    failures += 1
                    print(f"  {key} @ {when} FAILED: {e}")
    print("done" + (f", {failures} failed (see ingest_runs)" if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
