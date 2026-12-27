"""Ocean map API (FastAPI + PostGIS).

Run locally:   uvicorn api.main:app --reload       (from the repo root)
Interactive docs at http://localhost:8000/docs once it is running.

Design notes:
- The API only *reads*. All writing happens in the pipeline, so a slow NOAA download can
  never slow down a user's click.
- Every endpoint answers from indexed queries on small tables, so responses stay fast as
  history grows.
- Responses carry Cache-Control headers: stats can change during an ingest (5 minutes), and
  the variable list must always be fresh (no-cache). Regions are big but rarely change, so the
  browser keeps its copy and asks "still the same?" each time (an ETag).
- Responses are compressed. The regions shrink to a small fraction of their size.
"""
import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ocean:ocean@localhost:5432/ocean")
WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))

# A pool keeps a few database connections open and lends them to requests, instead of
# paying the cost of a new connection (TCP + auth) on every click.
pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row})


@asynccontextmanager
async def lifespan(_app):
    pool.open()
    yield
    pool.close()


app = FastAPI(title="Ocean map API", version="0.1.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


def query(sql, params=()):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def iso(t):
    return t.isoformat().replace("+00:00", "Z") if t else None


def cache(response, seconds):
    response.headers["Cache-Control"] = f"public, max-age={seconds}"


@app.get("/api/health")
def health():
    query("select 1")
    return {"ok": True}


# Refreshes run daily, so two days without a success means at least one full miss.
STALE_AFTER_HOURS = 48


@app.get("/api/status")
def status(response: Response):
    """When was each variable last refreshed, and is any of them overdue?

    This checks for the *absence of success*, not the presence of errors: a job that never
    started leaves no error behind, but it does leave an old timestamp.
    """
    rows = query("""
        select v.key, max(r.finished_at) as last_success,
               coalesce(max(r.finished_at) < now() - make_interval(hours => %s), true) as stale
        from variables v left join ingest_runs r
          on r.variable = v.key and r.requested = 'last' and r.status = 'ok'
        group by v.key order by v.key
    """, (STALE_AFTER_HOURS,))
    response.headers["Cache-Control"] = "no-store"   # a cached "all fine" would defeat the point
    return {"ok": bool(rows) and not any(r["stale"] for r in rows),
            "variables": {r["key"]: {"last_success": iso(r["last_success"]), "stale": r["stale"]} for r in rows}}


@app.get("/api/variables")
def variables(response: Response):
    """Every variable, with the time steps that have data (newest first)."""
    rows = query("""
        select v.key, v.label, v.units, v.source, v.dataset,
               coalesce(array_agg(distinct s.time) filter (where s.time is not null), '{}') as times
        from variables v left join region_stats s on s.variable = v.key
        group by v.key order by v.key
    """)
    # This list changes while an ingest is running, so browsers must re-check it every time.
    # (A 5-minute cache here could hide layers that were loaded a minute ago.)
    response.headers["Cache-Control"] = "no-cache"
    return [{**{k: r[k] for k in ("key", "label", "units", "source", "dataset")},
             "times": [iso(t) for t in sorted(r["times"], reverse=True)]} for r in rows]


@app.get("/api/regions")
def regions(request: Request):
    """All regions as one GeoJSON FeatureCollection, built inside PostGIS."""
    rows = query("""
        select json_build_object(
          'type', 'FeatureCollection',
          'features', json_agg(json_build_object(
             'type', 'Feature',
             'id', rn,
             'properties', json_build_object('region_id', region_id, 'name', name, 'scheme', scheme),
             'geometry', ST_AsGeoJSON(geom, 4)::json) order by region_id)) as fc
        from (select *, row_number() over (order by region_id) - 1 as rn from regions) r
    """)
    body = json.dumps(rows[0]["fc"], separators=(",", ":")).encode()
    # The tag is a fingerprint of the content. If the browser's copy has the same one, answer
    # "304 Not Modified" with no body. A fixed lifetime would show an outdated grid until it ran out.
    # "W/" (weak) because compression changes the bytes but not the meaning.
    etag = f'W/"{hashlib.sha256(body).hexdigest()[:16]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@app.get("/api/regions/at")
def region_at(lon: float = Query(..., description="Longitude, -180..360"),
              lat: float = Query(..., ge=-90, le=90)):
    """Which region contains this point? A spatial query using the GiST index."""
    lon360 = lon % 360  # regions are stored in 0..360 longitudes
    rows = query("""
        select region_id, name from regions
        where ST_Intersects(geom, ST_SetSRID(ST_Point(%s, %s), 4326)) limit 1
    """, (lon360, lat))
    if not rows:
        raise HTTPException(404, "No ocean region at that point")
    return rows[0]


@app.get("/api/map/{variable}")
def map_values(variable: str, response: Response,
               at: str | None = Query(None, description="ISO time; newest data on or before it. Default: newest")):
    """One number per region, for colouring the map."""
    t = query("""
        select max(time) as t from region_stats
        where variable = %s and (%s::timestamptz is null or time <= %s::timestamptz)
    """, (variable, at, at))[0]["t"]
    if t is None:
        raise HTTPException(404, f"No data for {variable!r}" + (f" on or before {at}" if at else ""))
    rows = query("select region_id, mean from region_stats where variable = %s and time = %s", (variable, t))
    cache(response, 300)
    return {"variable": variable, "time": iso(t), "values": {r["region_id"]: r["mean"] for r in rows}}


@app.get("/api/regions/{region_id}")
def region_detail(region_id: str, response: Response,
                  at: str | None = Query(None, description="ISO time; newest data on or before it")):
    """A region's name and its newest value for every variable (on or before `at`)."""
    head = query("select region_id, name, scheme from regions where region_id = %s", (region_id,))
    if not head:
        raise HTTPException(404, "Unknown region")
    rows = query("""
        select distinct on (variable) variable, time, mean, min, max, n
        from region_stats
        where region_id = %s and (%s::timestamptz is null or time <= %s::timestamptz)
        order by variable, time desc
    """, (region_id, at, at))
    cache(response, 300)
    return {**head[0], "values": {r["variable"]: {"time": iso(r["time"]), "mean": r["mean"], "min": r["min"],
                                                  "max": r["max"], "n": r["n"]} for r in rows}}


@app.get("/api/regions/{region_id}/history")
def region_history(region_id: str, variable: str, response: Response,
                   start: datetime | None = Query(None, alias="from"),
                   end: datetime | None = Query(None, alias="to")):
    """Every time step for one region and variable, oldest first."""
    rows = query("""
        select time, mean, min, max, n from region_stats
        where region_id = %s and variable = %s
          and (%s::timestamptz is null or time >= %s::timestamptz)
          and (%s::timestamptz is null or time <= %s::timestamptz)
        order by time
    """, (region_id, variable, start, start, end, end))
    cache(response, 300)
    return [{**r, "time": iso(r["time"])} for r in rows]


# Serve the map page itself from the same server, so one URL runs everything.
# Mounted last: the /api routes above take priority.
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
