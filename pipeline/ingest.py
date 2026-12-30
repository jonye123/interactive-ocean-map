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
  1. Ask ERDDAP for that time step, sampled every ~0.25 degrees (the `stride`).
  2. Drop land / cloud points (they arrive as NaN, "not a number").
  3. Put each sample in its 5° and its 1° square and keep count, mean, min and max.
  4. Upsert the result into region_stats, logging the attempt in ingest_runs.
Each (variable, time) is its own transaction, so one failure doesn't lose the others.
"""
import argparse
import io
import sys
from datetime import date

import numpy as np
import requests
import xarray as xr

import db
from config import CELL_DEG, ERDDAP, FINE_DEG, VARIABLES
from regions import SIZES, region_id, scheme


def griddap_url(cfg, when="last"):
    """`when` is 'last' or an ISO date; ERDDAP picks the nearest time step to a date.

    Latitude and longitude are asked for by position, "first to last, every Nth", not by
    degrees. So it doesn't matter whether a dataset runs north-to-south or south-to-north,
    or counts longitude 0..360 or -180..180.

    ".nc" is NetCDF, a binary format: 4 bytes per number. The same million points as JSON
    text would be more than ten times bigger.
    """
    s = cfg["stride"]
    t = "[(last)]" if when == "last" else f"[({when}T00:00:00Z)]"
    query = f"{cfg['var']}{t}{cfg['extra']}[0:{s}:last][0:{s}:last]"
    return f"{ERDDAP}/griddap/{cfg['dataset']}.nc?{query}"


def fetch(cfg, when="last"):
    """One time step as (time, latitudes, longitudes, values), from the right source.

    `values` is a 2-D array, one row per latitude, with NaN where there is no data.
    """
    if cfg.get("provider") == "copernicus":
        import copernicus  # only needed (and only installed) for Copernicus variables
        return copernicus.fetch(cfg, when)
    return fetch_erddap(cfg, when)


def fetch_erddap(cfg, when="last"):
    url = griddap_url(cfg, when)
    print("  GET", url)
    # Up to 15 s to connect to each of the server's addresses (IPv4 and IPv6), then up to 300 s of
    # silence while it prepares the file. One number for both would waste minutes on a dead address.
    resp = requests.get(url, timeout=(15, 300))
    if not resp.ok:
        # ERDDAP explains itself in the body. Keep that: "404" alone doesn't say what is missing.
        reason = " ".join(resp.text.split())[:300]
        raise requests.HTTPError(f"{resp.status_code} from {url}: {reason}", response=resp)
    with xr.open_dataset(io.BytesIO(resp.content), engine="scipy") as ds:
        return as_grid(ds[cfg["var"]].squeeze())


def as_grid(da):
    """A 2-D xarray grid as (time, latitudes, longitudes, values)."""
    return (str(da["time"].values)[:19] + "Z", da["latitude"].values, da["longitude"].values,
            da.transpose("latitude", "longitude").values)


def summarise(grid, valid_ids, size=CELL_DEG):
    """Average a grid into squares of `size` degrees. Returns {region_id: stats}.

    Works on whole arrays at once (NumPy) instead of looping over a million points in Python.
    Every point gets the number of the square it falls in; `bincount` then adds up all points
    that share a number.
    """
    _, lats, lons, values = grid
    width = int(360 / size)
    row = np.floor((lats.astype(float) + 90) / size).astype(int)
    col = np.floor((lons.astype(float) % 360) / size).astype(int)
    square = (row[:, None] * width + col[None, :]).ravel()
    v = values.astype(float).ravel()
    keep = np.isfinite(v)
    square, v = square[keep], v[keep]
    n = np.bincount(square)
    total = np.bincount(square, weights=v)
    low, high = np.full(n.size, np.inf), np.full(n.size, -np.inf)
    np.minimum.at(low, square, v)
    np.maximum.at(high, square, v)

    out = {}
    for i in np.flatnonzero(n):
        rid = region_id(i // width * size - 90, i % width * size, size)
        if rid in valid_ids:
            out[rid] = {"mean": round(float(total[i] / n[i]), 4), "min": round(float(low[i]), 4),
                        "max": round(float(high[i]), 4), "n": int(n[i])}
    return out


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
    """Load one time step of one variable, for both grids, in one transaction."""
    with db.ingest_run(conn, key, when) as run:
        grid = fetch(cfg, when)
        t = run["data_time"] = grid[0]
        counts = []
        for size in SIZES:
            stats = summarise(grid, valid_ids, size)
            counts.append(db.upsert_stats(conn, key, t, stats))
        if not any(counts):
            raise RuntimeError("no ocean samples returned")
        db.drop_older_in_month(conn, key, t, scheme(FINE_DEG))
        run["rows_written"] = sum(counts)
    print(f"  {key} @ {t}: {' + '.join(map(str, counts))} regions")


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
