"""Download the latest surface data from NOAA ERDDAP and summarise it per region.

Run:  python pipeline/ingest.py
Out:  web/data/region_stats.json

This is the "batch job" in the system design: it does the slow, heavy work
(downloading satellite grids) ahead of time, so that clicking a region on the
map is just a lookup in a small file.

Steps for each variable in config.VARIABLES:
  1. Ask ERDDAP for the newest time step, sampled every ~1° (the `stride`).
  2. Drop land / cloud points (ERDDAP returns them as null).
  3. Put each sample in its 5° cell and keep count, mean, min and max.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import requests

from config import ERDDAP, LAT_MAX, LAT_MIN, LON_MAX, LON_MIN, VARIABLES
from regions import OUT as REGIONS_FILE
from regions import cell_of, region_id

OUT = Path(__file__).resolve().parent.parent / "web" / "data" / "region_stats.json"


def lon_ranges(cfg):
    """ERDDAP longitude ranges to request, in the dataset's own convention."""
    if cfg["lon360"]:
        return [(LON_MIN, LON_MAX)]
    # A -180..180 dataset needs two requests: west of the antimeridian
    # (120E..180) and east of it (180..70W, written as -180..-70).
    return [(LON_MIN, 179.99), (-180.0, LON_MAX - 360.0)]


def griddap_url(cfg, lon0, lon1):
    s = cfg["stride"]
    lat = f"[({LAT_MAX}):{s}:({LAT_MIN})]" if cfg["lat_desc"] else f"[({LAT_MIN}):{s}:({LAT_MAX})]"
    query = f"{cfg['var']}[(last)]{cfg['extra']}{lat}[({lon0}):{s}:({lon1})]"
    return f"{ERDDAP}/griddap/{cfg['dataset']}.json?{query}"


def fetch(cfg):
    """Yield (time, lat, lon360, value) for every non-null sample."""
    for lon0, lon1 in lon_ranges(cfg):
        url = griddap_url(cfg, lon0, lon1)
        print("  GET", url)
        table = requests.get(url, timeout=300).json()["table"]
        cols = table["columnNames"]
        it, ilat, ilon, ival = (cols.index("time"), cols.index("latitude"),
                                cols.index("longitude"), cols.index(cfg["var"]))
        for row in table["rows"]:
            if row[ival] is None:
                continue
            yield row[it], row[ilat], row[ilon] % 360, row[ival]


def summarise(samples, valid_ids):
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
    return out, sorted(times)


def main():
    regions = json.loads(REGIONS_FILE.read_text())
    valid_ids = {f["properties"]["region_id"] for f in regions["features"]}

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "variables": {},
        "regions": {rid: {} for rid in sorted(valid_ids)},
    }
    for key, cfg in VARIABLES.items():
        print(f"{key}: {cfg['dataset']}")
        stats, times = summarise(fetch(cfg), valid_ids)
        result["variables"][key] = {
            "label": cfg["label"], "units": cfg["units"], "source": cfg["source"],
            "dataset": cfg["dataset"], "time": times[-1] if times else None,
        }
        for rid, s in stats.items():
            result["regions"][rid][key] = s
        print(f"  {len(stats)} regions with data")

    OUT.write_text(json.dumps(result, separators=(",", ":")))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
