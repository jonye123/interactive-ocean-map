# Interactive Ocean Map

An interactive map of the world's oceans, in 5° squares that become 1° squares as you zoom in. Click one to see its surface water conditions,
and how they have changed month by month:

| Layer | What it tells you | Source (via NOAA CoastWatch ERDDAP) |
|---|---|---|
| Sea surface temperature | How warm the water is | NOAA Coral Reef Watch, monthly |
| Temperature anomaly | Warmer or cooler than normal for the month (marine heatwaves, El Niño) | NOAA Coral Reef Watch, monthly |
| Chlorophyll-a | How much plankton is growing (a proxy for nutrients and blooms) | NASA Aqua MODIS, monthly |
| Water clarity (Kd490) | How quickly sunlight fades with depth | NOAA S-NPP VIIRS, monthly |
| Sea surface salinity | Fresher (rain, rivers, ice) or saltier (evaporation) | ESA SMOS, 3-day |

| Layer | What it tells you | Source (Copernicus Marine model, free login) |
|---|---|---|
| Dissolved oxygen | How much oxygen marine life has to breathe | global biogeochemistry model, monthly |
| pH | Acidity; lower pH makes shell and reef building harder | same |
| Nitrate, phosphate | Nutrients that limit plankton growth | same |

The second group comes from a computer model, not a satellite: it has no cloud gaps and covers chemistry
satellites can't see, but the values are estimates. The model keeps a rolling two-year window.

**Where we are:** phase 3 of the plan, going online: a PostGIS database and a FastAPI service, refreshed by a nightly job, ready to run on a server.
See [docs/architecture.md](docs/architecture.md) for how it fits together and why.

## Run it (phase 1: database + API)

You need Docker Desktop and Python 3.10+.

```bash
# 1. Start the database and the API (first run downloads the PostGIS image)
docker compose up -d

# 2. Install the pipeline's libraries on your machine, and log in to Copernicus once
pip install -r pipeline/requirements.txt
copernicusmarine login      # asks for your Copernicus username and password, saves them in ~/.copernicusmarine

# 3. Load the region grid, then data
python pipeline/regions.py --db             # both grids: 1,950 + 43,354 squares
python pipeline/ingest.py --months-back 12  # newest month + 12 months of history from NOAA
#   (no internet / NOAA down? load the committed snapshot instead:
#    python pipeline/load_snapshot.py)

# 4. Open the map and the API docs
open http://localhost:8000           # the map, now with a month picker and history chart
open http://localhost:8000/docs      # every API endpoint, try them in the browser
```

The pipeline talks to the database on `localhost:5432` (user/password `ocean`/`ocean`, local only).
Set `DATABASE_URL` to point it elsewhere.

`ingest.py` is safe to re-run: every write is an upsert, so repeats never duplicate rows.

**A layer is greyed out or missing?** Run `python pipeline/status.py`. It shows how much data each layer
has and the last failed import steps with their errors. Each attempt is also logged in full:

```bash
docker compose exec db psql -U ocean -c "select variable, requested, data_time, status, rows_written, error from ingest_runs order by id desc limit 20"
```

The ERDDAP server is sometimes slow or answers 503. Failed steps are logged and skipped; run the
same command again later and it will fill the gaps.

## Update an existing copy

After pulling new code, rebuild the API and run the nightly job once by hand:

```bash
git pull
pip install -r pipeline/requirements.txt
docker compose up -d --build
python pipeline/nightly.py
```

The job brings the database up to date first, then downloads whatever is missing. Coming from a
version without the 1° squares, that means 13 months of every layer again, in finer detail: roughly 500 MB to
download and 1 GB of database, so the first run takes much longer than usual.
It is safe to stop and restart. Your existing history stays, and months that aren't loaded at 1° yet show 5° squares.

## Refresh it every night (macOS)

```bash
python pipeline/schedule.py install            # every night at 03:30, or add: --at 07:00
python pipeline/schedule.py status             # is it on, and when did each variable last refresh?
python pipeline/schedule.py uninstall
```

Install it with the same virtual environment you use for `ingest.py`. It also runs once right away, so you
can watch it work with `tail -f logs/nightly.log`. Asleep at 03:30? It runs when the Mac wakes. Switched off?
It runs at the next login. Docker Desktop has to be running, so turn on "Start Docker Desktop when you sign in"
in its settings. If something still fails after retries you get a notification, and the map's side panel names
any layer that hasn't refreshed in two days.

To refresh by hand: `python pipeline/nightly.py`. [docs/architecture.md](docs/architecture.md#phase-2-the-nightly-job)
explains the design.

## Put it online

[docs/deploy.md](docs/deploy.md) goes step by step from an empty Hetzner server to the live map: HTTPS, a private
database, and the nightly job, so your Mac can be off.

## Run it without the API (phase 0 mode)

The page still works from plain files, using the snapshot in `web/data/` (5° squares, newest month only, no history):

```bash
cd web && python3 -m http.server 8000
```

Refresh that snapshot from the database with `python pipeline/export_static.py`.

## Tests

```bash
pip install -r requirements-dev.txt
createdb ocean_test   # or: docker compose exec db createdb -U ocean ocean_test
TEST_DATABASE_URL=postgresql://ocean:ocean@localhost:5432/ocean_test pytest
```

Pure-logic tests always run; API and database tests run when `TEST_DATABASE_URL` is set.
GitHub Actions runs both on every push.

## Layout

```
db/schema.sql          tables: regions, variables, region_stats, ingest_runs
pipeline/
  config.py            what we measure: datasets, variables, grid sizes
  regions.py           builds the 5° and 1° grids; --db loads them
  ingest.py            downloads, summarises per region, upserts into region_stats
  nightly.py           the unattended job: retries, gap filling, locking, failure report
  schedule.py          installs nightly.py in macOS's scheduler (launchd)
  copernicus.py        the Copernicus Marine source (oxygen, pH, nutrients)
  load_snapshot.py     loads web/data/region_stats.json into the database (offline start)
  export_static.py     writes the newest numbers back out to web/data/ for static mode
  sea_relief.py        one-off: builds the seafloor relief tiles in web/data/sea-relief/
  land_texture.py      one-off: builds the satellite land tiles in web/data/land-tiles/
  db.py                upserts and the ingest_runs log
  status.py            what's loaded per layer, when it last refreshed, and recent failures
api/main.py            FastAPI: read-only endpoints under /api, also serves web/
web/                   the map page (MapLibre GL JS); works with the API or static files
tests/                 pytest
docker-compose.yml     PostGIS + API, on your own computer
compose.prod.yml       the public server: Caddy + API + PostGIS + the nightly job
deploy/                server setup script, Caddy config, nightly timer
docs/deploy.md         how to go live
```

## Assumptions to revisit

- **The grid stops at 85°N**, because web maps can't draw the last 5° around the pole. Lakes and the Caspian Sea are
  left out. Squares with only a sliver of coast can be missed, since sea is checked every 0.5° (0.25° for the small squares)
  against a simplified coastline.
- **Polar gaps are real.** Satellites can't see through sea ice or winter darkness. The Copernicus model layers can.
- **Regions are squares in degrees.** They are equal in degrees, not in area: a square at 60°N covers half the area of one
  at the equator. H3 hexagons would fix that. The database has a `scheme` column so H3 hexagons or ocean provinces can sit
  alongside later.
- **Surface only.** No depth profiles yet.
- **Salinity is a 3-day snapshot** near the middle of each month, not a monthly mean.
- **Copernicus values are model estimates** for the top layer (~0.5 m). Oxygen-poor zones sit deeper (200–1000 m);
  a depth option is a natural next step.

Your Copernicus password stays in `~/.copernicusmarine` on your machine and never goes in the repo.
Ingest checks for it first and fails fast with a clear message instead of waiting for a typed password.

Land picture: NASA Blue Marble. Coastlines and land relief: Natural Earth. Seafloor relief: ETOPO1, NOAA (all public domain). Chemistry: E.U. Copernicus Marine Service Information. Map rendering: MapLibre GL JS.
