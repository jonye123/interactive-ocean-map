"""The nightly job: refresh every variable, retry what fails, fill gaps in the history.

Normally started by the scheduler (see schedule.py), but safe to run by hand at any time:
    python pipeline/nightly.py    # refresh everything now
    python pipeline/status.py     # when did each variable last refresh, and what failed?

ingest.py knows how to load one (variable, month). This file adds what an unattended job
needs, because nobody is watching at 3:30 am:
  - wait for the database, which may still be starting up;
  - a lock, so two runs never overlap;
  - retries with growing pauses, but only for errors that a retry can fix;
  - a time limit on every attempt, so one stuck download can't hang the job forever;
  - setup: new tables, columns and regions are added before anything is downloaded;
  - catching up: it looks at what is missing, not at what day it is, so a night when the
    computer was off repairs itself on the next run;
  - an exit code and an optional notification when something still failed.
"""
import argparse
import random
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime

import psycopg
import requests

import db
import ingest
import regions
from config import VARIABLES

HISTORY_MONTHS = 12          # keep at least this many months before the newest one
RETRY_WAITS = (30, 120)      # seconds to pause after the 1st and 2nd failure, then give up
ATTEMPT_LIMIT = 600          # seconds one download may take
DB_WAIT = 300                # seconds to wait for the database to come up
LOCK_ID = 7_201_803          # any fixed number; every run asks Postgres for the same one


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}")


# ---- retries ------------------------------------------------------------------------

def is_permanent(error):
    """Would trying again give the same answer? Then don't."""
    if isinstance(error, requests.HTTPError) and error.response is not None:
        code = error.response.status_code
        # Most 4xx codes mean our request is wrong. Not 404: ERDDAP has answered 404 for a month
        # that it served normally minutes later.
        return 400 <= code < 500 and code not in (404, 408, 429)
    if isinstance(error, requests.RequestException):
        return False                                          # network trouble
    if "copernicusmarine login" in str(error) or type(error).__name__ == "InvalidUsernameOrPassword":
        return True                                           # needs a person
    return isinstance(error, (KeyError, TypeError, ValueError, ImportError))  # wrong config or a bug


@contextmanager
def time_limit(seconds):
    def expired(_signum, _frame):
        raise TimeoutError(f"gave up after {seconds} s")
    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def with_retries(work, label, sleep=time.sleep):
    """Run work(), retrying temporary errors. Raises the last error if it never succeeds."""
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            with time_limit(ATTEMPT_LIMIT):
                return work()
        except Exception as e:
            if is_permanent(e) or attempt == len(RETRY_WAITS):
                raise
            # "Jitter": a random extra, so many clients that failed together don't all
            # come back at the same instant and knock the server over again.
            wait = RETRY_WAITS[attempt] * random.uniform(1, 1.5)
            log(f"{label}: {type(e).__name__}: {e}. Retrying in {wait:.0f} s")
            sleep(wait)


# ---- what needs doing ----------------------------------------------------------------

# A successful fetch only counts if it began after the newest region was added. When the map
# grows, every earlier fetch is missing the new regions, so everything is due again.
# Loading the snapshot file doesn't count either: it has no minimum or maximum per region.
COMPLETE = """status = 'ok' and requested <> 'snapshot' and started_at >= (select coalesce(max(added_at), '-infinity') from regions)"""


def refreshed_since(conn, key, hours):
    """Has the newest data for this variable been checked successfully in the last `hours`?"""
    return conn.execute(
        f"""select exists (select 1 from ingest_runs where variable = %s and requested = 'last'
                           and {COMPLETE} and finished_at > now() - make_interval(hours => %s))""",
        (key, hours)).fetchone()[0]


def missing_months(conn, key):
    """Months to backfill, newest first: the ones before our newest data that we have not
    fetched, or fetched before the map grew.

    Counting back from the newest data (not from today) matters: sources publish a month or
    two late, and asking for a month that doesn't exist yet would "fail" every night.
    A month the source already answered for is skipped too, even if it had to give us a
    neighbouring month instead; otherwise we would ask again every night forever.
    """
    newest = conn.execute(
        "select max(time at time zone 'UTC')::date from region_stats where variable = %s", (key,)).fetchone()[0]
    if not newest:
        return []
    done = conn.execute(
        f"""select requested, to_char(data_time at time zone 'UTC', 'YYYY-MM')
            from ingest_runs where variable = %s and {COMPLETE}""", (key,)).fetchall()
    answered, have = {r[0] for r in done}, {r[1] for r in done}
    wanted = list(ingest.mid_months(newest, HISTORY_MONTHS + 1))[1:]
    return [day for day in wanted if day[:7] not in have and day not in answered]


# ---- the run -------------------------------------------------------------------------

def wait_for_database(limit=DB_WAIT, sleep=time.sleep):
    deadline = time.monotonic() + limit
    while True:
        try:
            return db.connect()
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise
            sleep(5)


def refresh_variable(key, valid_ids, max_age_hours=0, sleep=time.sleep):
    """Bring one variable up to date, and raise at the end if anything is still missing.

    One bad month must not block the older ones. But if the newest data fails, or two months
    in a row, the source is probably down and there is no point asking for the rest.
    """
    # A connection per variable: if the database restarts, only this variable is lost.
    with db.connect() as conn:
        conn.autocommit = True   # read-only checks shouldn't hold a transaction open
        fresh = max_age_hours and refreshed_since(conn, key, max_age_hours)
        conn.autocommit = False

        def step(when):
            with_retries(lambda: ingest.ingest_one(conn, key, VARIABLES[key], when, valid_ids),
                         f"{key} @ {when}", sleep)

        if fresh:
            log(f"{key}: already refreshed in the last {max_age_hours} h")
        else:
            step("last")
        gaps = missing_months(conn, key)
        conn.commit()
        if gaps:
            log(f"{key}: filling {len(gaps)} missing month(s)")
        errors, in_a_row = [], 0
        for when in gaps:
            try:
                step(when)
                in_a_row = 0
            except Exception as e:
                log(f"{key} @ {when}: giving up for now: {type(e).__name__}: {e}")
                errors.append((when[:7], e))
                in_a_row += 1
                if in_a_row == 2:
                    break
        if errors:
            missing = ", ".join(month for month, _ in errors)
            raise RuntimeError(f"newest data is fine, but could not load {missing}. "
                               f"The next run will try again. Last error: {errors[-1][1]}")


def run(keys, max_age_hours=0, sleep=time.sleep):
    """Returns {variable: error message} for everything that failed. Empty means success."""
    with wait_for_database(sleep=sleep) as guard:
        guard.autocommit = True
        # An advisory lock belongs to this connection, so Postgres frees it even if we crash.
        # A lock *file* would be left behind and block every later run.
        if not guard.execute("select pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[0]:
            log("Another run is in progress; nothing to do")
            return {}
        # Bring the tables, variables and regions in line with the code first. After an update
        # that adds regions, the next run then loads their data with no extra steps.
        db.apply_schema(guard)
        db.upsert_variables(guard, VARIABLES)
        with guard.transaction():
            db.upsert_regions(guard, regions.build(), regions.SCHEME)
        valid_ids = {r[0] for r in guard.execute("select region_id from regions")}
        failed = {}
        for key in keys:
            log(f"{key}: checking {VARIABLES[key]['dataset']}")
            try:
                refresh_variable(key, valid_ids, max_age_hours, sleep)
            except Exception as e:   # one broken source must not stop the others
                failed[key] = f"{type(e).__name__}: {e}"
                log(f"{key}: FAILED: {failed[key]}")
        return failed


def notify(message):
    """macOS notification. The text is passed as an argument, never pasted into the script."""
    if sys.platform != "darwin":
        return
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Ocean map"\nend run'
    subprocess.run(["osascript", "-e", script, message], check=False, timeout=15)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--variables", help="comma-separated keys (default: all)")
    p.add_argument("--max-age-hours", type=int, default=0,
                   help="don't re-check variables that refreshed within this many hours")
    p.add_argument("--notify", action="store_true", help="show a macOS notification on failure")
    args = p.parse_args(argv)
    keys = args.variables.split(",") if args.variables else list(VARIABLES)
    if unknown := set(keys) - set(VARIABLES):
        p.error(f"unknown variable(s): {', '.join(sorted(unknown))}")

    log("Nightly refresh started")
    try:
        failed = run(keys, args.max_age_hours)
    except psycopg.OperationalError as e:
        failed = {"database": f"can't reach it. Is Docker running? ({str(e).splitlines()[0]})"}
    if failed:
        for key, error in failed.items():
            log(f"Not refreshed: {key}: {error}")
        if args.notify:
            notify(f"Refresh failed for: {', '.join(failed)}. See logs/nightly.log")
        return 1
    log("Nightly refresh finished, everything is up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
