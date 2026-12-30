"""API tests against a real PostGIS database.

Set TEST_DATABASE_URL to an empty database you don't mind being wiped, e.g.
    createdb ocean_test
    TEST_DATABASE_URL=postgresql://ocean:ocean@localhost:5432/ocean_test pytest
They are skipped when it isn't set.
"""
import importlib
import os
from pathlib import Path

import numpy as np
import psycopg
import pytest

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def client():
    import db
    import regions
    from config import VARIABLES
    from fastapi.testclient import TestClient

    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop table if exists ingest_runs, region_stats, variables, regions cascade")
        conn.execute((ROOT / "db" / "schema.sql").read_text())
    db.DATABASE_URL = URL
    with db.connect() as conn:
        regions.load(conn)
        db.upsert_variables(conn, VARIABLES)
        # Two months of temperature for one region, one month for another.
        db.upsert_stats(conn, "sst", "2026-10-16T00:00:00Z", {"g5_0_200": {"mean": 28.0, "min": 27.0, "max": 29.0, "n": 25}})
        db.upsert_stats(conn, "sst", "2026-11-16T00:00:00Z", {"g5_0_200": {"mean": 29.5, "min": 29.0, "max": 30.0, "n": 25},
                                                               "g5_5_200": {"mean": 28.1, "min": 27.5, "max": 28.6, "n": 25}})
        # Re-running an ingest must not create duplicates.
        db.upsert_stats(conn, "sst", "2026-11-16T00:00:00Z", {"g5_0_200": {"mean": 29.6, "min": 29.0, "max": 30.0, "n": 25}})

    os.environ["DATABASE_URL"] = URL
    import api.main
    importlib.reload(api.main)
    with TestClient(api.main.app) as c:
        yield c


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True}


def test_variables_list_available_times(client):
    sst = next(v for v in client.get("/api/variables").json() if v["key"] == "sst")
    assert sst["times"] == ["2026-11-16T00:00:00Z", "2026-10-16T00:00:00Z"]


def test_regions_geojson(client):
    r = client.get("/api/regions")
    assert r.headers["cache-control"] == "no-cache"
    same = client.get("/api/regions", headers={"If-None-Match": r.headers["etag"]})
    assert same.status_code == 304 and not same.content   # nothing changed: nothing re-sent
    fc = r.json()
    assert fc["type"] == "FeatureCollection" and 1500 < len(fc["features"]) < 2500   # the 1° squares are not in here
    assert {"region_id", "name"} <= fc["features"][0]["properties"].keys()


def test_map_newest_and_as_of(client):
    newest = client.get("/api/map/sst").json()
    assert newest["time"] == "2026-11-16T00:00:00Z"
    assert newest["values"] == {"g5_0_200": 29.6, "g5_5_200": 28.1}   # upsert replaced 29.5
    october = client.get("/api/map/sst", params={"at": "2026-10-31T23:59:59Z"}).json()
    assert october["values"] == {"g5_0_200": 28.0}
    assert client.get("/api/map/salinity").status_code == 404


def test_region_detail_and_history(client):
    d = client.get("/api/regions/g5_0_200").json()
    assert d["name"] == "0°–5°N, 160°W–155°W"
    assert d["values"]["sst"]["mean"] == 29.6
    hist = client.get("/api/regions/g5_0_200/history", params={"variable": "sst"}).json()
    assert [h["mean"] for h in hist] == [28.0, 29.6]
    assert client.get("/api/regions/nope").status_code == 404


def test_point_lookup_crosses_the_antimeridian(client):
    # 157.5°W is stored as 202.5°E; the API accepts either.
    assert client.get("/api/regions/at", params={"lon": -157.5, "lat": 2.5}).json()["region_id"] == "g5_0_200"
    assert client.get("/api/regions/at", params={"lon": 12, "lat": 22}).status_code == 404   # Sahara


def test_ingest_logs_success_and_failure(client, monkeypatch):
    import db
    import ingest
    from config import VARIABLES

    grid = ("2026-09-16T00:00:00Z", np.array([1.0]), np.array([201.0]), np.array([[27.0]]))
    monkeypatch.setattr(ingest, "fetch", lambda cfg, when: grid)
    with db.connect() as conn:
        ingest.ingest_one(conn, "sst", VARIABLES["sst"], "2026-09-15", {"g5_0_200"})

        def boom(cfg, when):
            raise RuntimeError("ERDDAP said 503")

        monkeypatch.setattr(ingest, "fetch", boom)
        with pytest.raises(RuntimeError):
            ingest.ingest_one(conn, "sst", VARIABLES["sst"], "2026-08-15", {"g5_0_200"})
        runs = conn.execute("select requested, status, rows_written, error from ingest_runs order by id").fetchall()
    assert runs[-2][:3] == ("2026-09-15", "ok", 1)
    assert runs[-1][1] == "failed" and "503" in runs[-1][3]
    hist = client.get("/api/regions/g5_0_200/history", params={"variable": "sst"}).json()
    assert hist[0]["time"] == "2026-09-16T00:00:00Z"


def test_fine_squares_come_as_tiles(client):
    import db
    import ingest
    november = "2026-11-16T00:00:00Z"
    assert client.get("/api/map/sst").json()["tile_time"] is None   # only 5° loaded so far
    with db.connect() as conn, db.ingest_run(conn, "sst", "last"):
        db.upsert_stats(conn, "sst", "2026-11-04T00:00:00Z", {"g1_1_201": {"mean": 20.0}, "g5_0_200": {"mean": 20.0}})
        db.upsert_stats(conn, "sst", november, {"g1_1_201": {"mean": 27.25}, "g1_1_5": {"mean": 5.5}})
        db.drop_older_in_month(conn, "sst", november, "grid1")
        times = conn.execute("select region_id from region_stats where variable = 'sst' and time = '2026-11-04T00:00:00Z'").fetchall()
        assert times == [("g5_0_200",)]   # 1° keeps one time step per month, 5° keeps them all
    now = client.get("/api/map/sst").json()
    assert now["tile_time"] == november and not any(k.startswith("g1_") for k in now["values"])
    assert client.get("/api/map/sst", params={"at": "2026-10-31T00:00:00Z"}).json()["tile_time"] is None

    # 1°N 159°W is in the western half of the world: stored at longitude 201, drawn at -159.
    url = "/api/tiles/sst/3/{}/3.mvt"
    west = client.get(url.format(0), params={"time": november})
    assert west.headers["content-type"] == "application/vnd.mapbox-vector-tile"
    assert b"g1_1_201" in west.content
    assert np.float64(27.25).tobytes() in west.content or np.float32(27.25).tobytes() in west.content
    east = client.get(url.format(4), params={"time": november})
    assert b"g1_1_5" in east.content and b"g1_1_201" not in east.content
    assert b"g5_" not in west.content
    assert client.get("/api/tiles/sst/3/8/0.mvt", params={"time": november}).status_code == 404
    assert client.get("/api/tiles/sst/0/0/0.mvt", params={"time": november}).status_code == 404
    assert client.get("/api/regions/at", params={"lon": -158.5, "lat": 1.5, "scheme": "grid1"}).json()["region_id"] == "g1_1_201"


def test_answers_are_remembered_until_the_next_ingest(client, monkeypatch):
    import api.main
    import db
    sql_run = []
    real = api.main.query
    monkeypatch.setattr(api.main, "query", lambda sql, params=(): sql_run.append(sql) or real(sql, params))

    def tile():
        return client.get("/api/tiles/sst/3/0/3.mvt", params={"time": "2026-11-16T00:00:00Z"}).content

    before = tile()
    sql_run.clear()
    assert tile() == before
    assert not any("ST_AsMVT" in sql for sql in sql_run)   # answered from memory
    with db.connect() as conn, db.ingest_run(conn, "sst", "last"):
        db.upsert_stats(conn, "sst", "2026-11-16T00:00:00Z", {"g1_1_202": {"mean": 26.5}})
    assert tile() != before                                # new data shows up at once


def test_tiles_on_both_sides_of_the_antimeridian(client):
    """The square at 180° must not leak into the tile west of it, where it would be drawn stretched."""
    params = {"time": "2026-11-16T00:00:00Z"}
    west_of_it, east_of_it = (client.get(f"/api/tiles/sst/3/{x}/3.mvt", params=params).content for x in (7, 0))
    assert b"g1_9_179" in west_of_it and b"g1_9_180" not in west_of_it
    assert b"g1_9_180" in east_of_it and b"g1_9_179" not in east_of_it
