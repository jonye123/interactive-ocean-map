"""Nightly job tests: what gets retried, what gets skipped, and what a failure leaves behind."""
import os
import time
from pathlib import Path

import numpy as np
import psycopg
import pytest
import requests

import db
import ingest
import nightly
import schedule

URL = os.environ.get("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")
ROOT = Path(__file__).resolve().parent.parent
no_sleep = lambda _s: None  # noqa: E731


def http_error(code):
    resp = requests.Response()
    resp.status_code = code
    return requests.HTTPError(f"{code}", response=resp)


def failing(times, error):
    calls = []

    def work():
        calls.append(1)
        if len(calls) <= times:
            raise error
        return "done"
    return work, calls


# ---- pure logic ------------------------------------------------------------------------

def test_temporary_errors_are_retried_with_growing_waits():
    waits = []
    work, calls = failing(2, http_error(503))
    assert nightly.with_retries(work, "x", waits.append) == "done"
    assert len(calls) == 3 and waits[0] < waits[1]


def test_a_404_is_retried():
    work, calls = failing(1, http_error(404))
    assert nightly.with_retries(work, "x", no_sleep) == "done" and len(calls) == 2


def test_the_servers_explanation_is_kept(monkeypatch):
    resp = requests.Response()
    resp.status_code, resp._content = 404, b'Error {\n  message="Not Found: no matching results";\n}'
    monkeypatch.setattr(ingest.requests, "get", lambda *a, **kw: resp)
    with pytest.raises(requests.HTTPError, match="no matching results") as e:
        ingest.fetch_erddap(ingest.VARIABLES["sst"])
    assert e.value.response.status_code == 404


def test_gives_up_after_the_last_retry():
    work, calls = failing(99, requests.ConnectionError("no network"))
    with pytest.raises(requests.ConnectionError):
        nightly.with_retries(work, "x", no_sleep)
    assert len(calls) == 3


@pytest.mark.parametrize("error", [
    http_error(400), KeyError("ph"), RuntimeError("Run once: copernicusmarine login")])
def test_permanent_errors_are_not_retried(error):
    work, calls = failing(99, error)
    with pytest.raises(type(error)):
        nightly.with_retries(work, "x", no_sleep)
    assert len(calls) == 1


def test_a_stuck_download_is_cut_off(monkeypatch):
    monkeypatch.setattr(nightly, "ATTEMPT_LIMIT", 1)
    monkeypatch.setattr(nightly, "RETRY_WAITS", ())
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        nightly.with_retries(lambda: time.sleep(20), "x")
    assert time.monotonic() - start < 5


def test_unreachable_database_exits_with_a_failure(monkeypatch, capsys):
    monkeypatch.setattr(db, "DATABASE_URL", "postgresql://x:x@localhost:1/x")
    monkeypatch.setattr(nightly.wait_for_database, "__defaults__", (0, no_sleep))
    assert nightly.main([]) == 1
    assert "Is Docker running?" in capsys.readouterr().out


def test_launchd_job_uses_this_python(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    j = schedule.job(3, 30)
    assert schedule.sys.executable in j["ProgramArguments"]
    assert Path(j["ProgramArguments"][4]).exists()
    assert j["StartCalendarInterval"] == {"Hour": 3, "Minute": 30}
    assert "EnvironmentVariables" not in j


# ---- against a real database --------------------------------------------------------------

@pytest.fixture
def source(monkeypatch):
    """A clean database, and a fake data source with months up to November 2026."""
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop table if exists ingest_runs, region_stats, variables, regions cascade")
        conn.execute((ROOT / "db" / "schema.sql").read_text())
        conn.execute("""insert into regions values ('g5_0_200', 'grid5', 'x',
                        ST_Multi(ST_MakeEnvelope(200, 0, 205, 5, 4326)))""")
    monkeypatch.setattr(db, "DATABASE_URL", URL)

    class Source:
        asked, broken, broken_months = [], {}, set()

        def fetch(self, cfg, when="last"):
            key = next(k for k, v in ingest.VARIABLES.items() if v is cfg)
            self.asked.append((key, when))
            if when[:7] in self.broken_months:
                raise http_error(404)
            if key in self.broken:
                raise self.broken[key]
            month = "2026-11" if when == "last" else when[:7]
            return (f"{month}-16T00:00:00Z", np.array([1.0]), np.array([201.0]), np.array([[27.0]]))

    s = Source()
    s.asked, s.broken, s.broken_months = [], {}, set()
    monkeypatch.setattr(ingest, "fetch", s.fetch)
    return s


def rows(sql):
    with psycopg.connect(URL) as conn:
        return conn.execute(sql).fetchall()


@needs_db
def test_first_run_fills_history_and_second_only_checks_newest(source):
    assert nightly.run(["sst"], sleep=no_sleep) == {}
    assert len(source.asked) == 13
    months = [r[0] for r in rows("select to_char(time at time zone 'UTC', 'YYYY-MM') from region_stats where region_id like 'g5%' order by 1")]
    assert months[0] == "2025-11" and months[-1] == "2026-11" and len(months) == 13
    source.asked.clear()
    assert nightly.run(["sst"], sleep=no_sleep) == {}
    assert source.asked == [("sst", "last")]


@needs_db
def test_a_missing_month_is_repaired(source):
    nightly.run(["sst"], sleep=no_sleep)
    with psycopg.connect(URL) as conn:
        conn.execute("delete from region_stats where time = '2026-05-16T00:00:00Z'")
        conn.execute("delete from ingest_runs where requested like '2026-05%'")
    source.asked.clear()
    nightly.run(["sst"], sleep=no_sleep)
    assert source.asked == [("sst", "last"), ("sst", "2026-05-14")]


@needs_db
def test_growing_the_map_refetches_every_month_once(source):
    """An old Pacific-only database: no added_at column, and 13 months already fetched."""
    nightly.run(["sst"], sleep=no_sleep)
    with psycopg.connect(URL) as conn:
        conn.execute("alter table regions drop column added_at")
        conn.execute("delete from regions where region_id like 'g5_%' and region_id <> 'g5_0_200'")
    source.asked.clear()
    assert nightly.run(["sst"], max_age_hours=12, sleep=no_sleep) == {}
    assert len(source.asked) == 13                        # newest + 12 older months, despite being "fresh"
    assert rows("select count(*) from regions")[0][0] > 1500
    source.asked.clear()
    nightly.run(["sst"], max_age_hours=12, sleep=no_sleep)
    assert source.asked == []                             # and only once


@needs_db
def test_the_snapshot_does_not_count_as_fetched(source):
    import load_snapshot
    with db.connect() as conn:
        conn.execute("delete from regions")
        db.upsert_regions(conn, nightly.regions.build(), "grid5")
    load_snapshot.main()
    nightly.run(["sst"], sleep=no_sleep)
    assert len(source.asked) == 13


@needs_db
def test_one_bad_month_does_not_block_the_others(source):
    source.broken_months = {"2026-08"}
    failed = nightly.run(["sst"], sleep=no_sleep)
    assert "could not load 2026-08" in failed["sst"]
    assert rows("select count(distinct time) from region_stats") == [(12,)]
    source.broken_months, source.asked = set(), []
    assert nightly.run(["sst"], sleep=no_sleep) == {}         # the next run repairs just that month
    assert source.asked == [("sst", "last"), ("sst", "2026-08-14")]


@needs_db
def test_two_bad_months_in_a_row_stop_the_backfill(source):
    source.broken_months = {"2026-08", "2026-07"}
    assert "2026-08, 2026-07" in nightly.run(["sst"], sleep=no_sleep)["sst"]
    assert ("sst", "2026-06-14") not in source.asked


@needs_db
def test_one_broken_source_does_not_stop_the_others(source):
    source.broken["sst"] = http_error(503)
    failed = nightly.run(["sst", "salinity"], sleep=no_sleep)
    assert list(failed) == ["sst"]
    assert [a for a in source.asked if a[0] == "sst"] == [("sst", "last")] * 3   # retried, no backfill
    assert rows("select count(distinct time) from region_stats where variable = 'salinity'") == [(13,)]
    assert rows("select status, count(*) from ingest_runs where variable = 'sst' group by 1") == [("failed", 3)]


@needs_db
def test_recently_refreshed_variables_are_skipped(source):
    nightly.run(["sst"], sleep=no_sleep)
    source.asked.clear()
    nightly.run(["sst"], max_age_hours=12, sleep=no_sleep)
    assert source.asked == []


@needs_db
def test_overlapping_run_does_nothing(source):
    with psycopg.connect(URL, autocommit=True) as other:
        other.execute("select pg_advisory_lock(%s)", (nightly.LOCK_ID,))
        assert nightly.run(["sst"], sleep=no_sleep) == {}
    assert source.asked == []


@needs_db
def test_status_endpoint_reports_overdue_variables(source, monkeypatch, capsys):
    import importlib

    from fastapi.testclient import TestClient
    nightly.run(["sst", "salinity"], sleep=no_sleep)
    with psycopg.connect(URL) as conn:
        conn.execute("update ingest_runs set finished_at = now() - interval '3 days' where variable = 'salinity'")
    monkeypatch.setenv("DATABASE_URL", URL)
    import api.main
    importlib.reload(api.main)
    with TestClient(api.main.app) as client:
        body = client.get("/api/status")
    assert body.headers["cache-control"] == "no-store"
    v = body.json()["variables"]
    assert not v["sst"]["stale"] and v["salinity"]["stale"]
    assert v["ph"] == {"last_success": None, "stale": True}   # never ran: also overdue
    assert body.json()["ok"] is False
    import status
    status.main()
    out = capsys.readouterr().out
    assert next(ln for ln in out.splitlines() if ln.startswith("ph ")).split()[3] == "never"
