# Architecture

A learning-oriented walkthrough of how the map works now, and where it is going.

## The core idea: do the heavy work ahead of time

Satellite ocean data comes as huge grids (one value every 4–5 km, every day or month). A browser cannot
download and average millions of values every time someone clicks. So the system is split in two:

```
 [ NOAA ERDDAP ]  --(batch job: download, average per region)-->  [ small summary files ]
                                                                         |
                                                     (page loads once)   v
                                                                  [ browser map ]
                                                           click = look up region_id
```

- **Batch side** (`pipeline/`): slow, runs occasionally, talks to the outside world.
- **Serving side** (`web/`): fast, dumb, only reads precomputed answers.

This "precompute, then serve" split is the most common pattern in data products. Everything later in the plan
keeps it and just makes each half sturdier.

## Regions are just ids

Every region has a stable `region_id` (e.g. `g5_-10_200`: 5° grid, south edge -10°, west edge 200°E).
The stats file is keyed by that id, and the map joins the two at load time.

Because nothing else depends on *how* regions are shaped, we can swap the 5° grid for H3 hexagons or
ecological provinces later by changing only `regions.py`. This is the "decouple storage from presentation"
idea from the design doc.

## The antimeridian problem

The Pacific straddles 180° longitude, where -180 and +180 meet. Most tools assume -180..180, which would cut
the ocean in half. We use 0..360 longitudes for regions, so no region straddles the line,
and make coastline outlines continuous too. If you see stripes across the map later, this is the usual
culprit.

## Phase 1: database and API

```
                     your machine                                 docker compose
 [ NOAA ERDDAP ] --> pipeline/ingest.py --(upsert)--> [ PostGIS ] <--(SELECT)-- [ FastAPI ] <-- browser
                          |                              ^                         |
                          +--> ingest_runs (log)         |                         +--> serves web/ too
                                                         +-- export_static.py --> web/data/*.json (static mode)
```

### What changed and why

**History.** Phase 0 kept only the newest month in a JSON file. Now every month is a row in
`region_stats (region_id, variable, time, mean, min, max, n)`. One table in "long" format (one row per
measurement) instead of one column per variable means adding oxygen or pH later is new *rows*, not a schema
change.

**Indexes match the questions.** The app asks two things:
- "colour the map": all regions for one variable at one time, served by the `(variable, time)` index;
- "show this region's history": one region, one variable, all times, served by the primary key
  `(region_id, variable, time)`, whose column order makes it a single range scan.
Pick indexes by listing your queries first, not by guessing.

**Writes are idempotent.** Every insert is `on conflict ... do update`. A nightly job *will* fail halfway
or run twice one day; with upserts, re-running is always safe. Each `(variable, month)` is its own
transaction, so one NOAA timeout doesn't throw away the other months.

**Observability from day one.** `ingest_runs` records what was asked, what came back, how many rows,
and the error if any. "Why is this region blank for June?" becomes a query instead of a mystery.

**Reads and writes are separated.** The API never talks to NOAA and never writes. A slow download can't
slow down a click, and the API could be scaled to several copies without them stepping on each other.

**PostGIS earns its place.** `/api/regions/at?lon=&lat=` answers "which region is this point in?" with
`ST_Intersects` and a GiST spatial index. The same machinery will match reef locations and fish sightings
to regions in phases 4–5. The API also builds the regions GeoJSON inside the database (`ST_AsGeoJSON`).

**A connection pool.** Opening a database connection costs a network round trip plus authentication.
The API keeps a pool of open connections and lends them out per request.

**Caching hints.** Stats get `Cache-Control: max-age=300`, so browsers (and later a CDN) can skip asking for five
minutes. That is the cheapest performance win there is. Regions use an ETag instead; see "From one ocean to all
of them" below.

**One seam in the front end.** `app.js` talks to a tiny "data source" interface with two implementations:
API and static files. The page works in both modes, which also means the static preview keeps working.

### The API

| Endpoint | Answers |
|---|---|
| `GET /api/status` | when each variable last refreshed, and which are overdue |
| `GET /api/variables` | what is measured and which time steps exist |
| `GET /api/regions` | 5° region shapes (GeoJSON) |
| `GET /api/map/{variable}?at=` | one number per 5° region for colouring, newest on or before `at` |
| `GET /api/tiles/{variable}/{z}/{x}/{y}.mvt?time=` | 1° squares and their values inside one map tile |
| `GET /api/regions/{id}?at=` | a region's values for every variable |
| `GET /api/regions/{id}/history?variable=&from=&to=` | time series for the chart |
| `GET /api/regions/at?lon=&lat=` | which region contains a point |

Try them all at `http://localhost:8000/docs`; FastAPI generates that page from the code.

### Deliberately not done yet

- **A migration tool.** `db/schema.sql` only adds things and is safe to re-run, so the pipeline just re-applies it.
  Renaming or reshaping a table will need a tool that tracks versions (Alembic).
- **Auth and rate limits.** Read-only public data. See phase 3 for what protects it online.

## Adding Copernicus: two sources, one interface

`ingest.fetch(cfg, when)` hides where data comes from. ERDDAP variables go to `fetch_erddap` (build a URL,
read JSON); Copernicus variables go to `copernicus.fetch` (open a lazy xarray dataset, slice, read). Both
yield the same `(time, lat, lon, value)` tuples, so summarising, upserting, logging, the API and the map
didn't change at all. That is the *adapter* pattern: when you add a third source (Argo floats, reef
surveys), you write one new adapter and nothing downstream moves.

Other choices worth noticing:
- **Credentials live outside the code.** The toolbox reads `~/.copernicusmarine` (or environment variables
  on a server). The repo never sees a password, and a deployed job gets its own credentials the same way.
- **Fail fast in unattended jobs.** Without a login the toolbox would stop and wait for typing, hanging a
  nightly run forever. `require_login()` turns that into an immediate, logged error.
- **Lazy loading.** Slicing the xarray dataset only describes the request; bytes move when `.values` is read,
  after we have cut it down to one month and one depth.
- **Observations vs models.** Satellites measure but have gaps; models fill gaps but estimate. The map labels
  model layers so a reader knows which is which.

## Phase 2: the nightly job

```
 launchd (03:30, or on wake / login)
    --> nightly.py --> lock --> for each variable: newest data --> missing months --> region_stats
                                    |  retry temporary errors                          ingest_runs
                                    +--> still failing? log, notification, exit code 1      |
 map side panel <-- /api/status <-- "when did each variable last succeed?" <----------------+
```

**The scheduler and the job are separate.** `schedule.py` only decides *when*; `nightly.py` only knows *what*.
On the server, a systemd timer takes launchd's place. The job doesn't change.

**It works from what is missing, not from the date.** A simple job says "it's the 27th, load the 27th", and a
night when the Mac was off leaves a hole forever. This one compares what we have with what we want (the newest
data plus the 12 months before it) and loads the difference. Missed nights repair themselves.

**Most nights find nothing new, and that's fine.** Most of our sources are monthly. But they publish on no fixed
day and sometimes correct the newest month, so we ask nightly. Upserts make asking again harmless.

**Retry only what a retry can fix.** A 503, a timeout or a dropped connection may work in a minute; a malformed
request or a missing login will not. The line isn't always clear: a 404 normally means "doesn't exist", but NOAA's
server has returned one for a month it served minutes later, so we retry those too. Temporary errors get two more tries, after about 30 s and 2 min. The waits grow to give
a struggling server room (*exponential backoff*) and are slightly random (*jitter*) so clients that failed
together don't all return together.

**Contain failures.** Each variable is handled on its own, so NOAA being down doesn't stop Copernicus. Within one
variable, a single bad month is skipped so the older ones still load. If the newest data or two months in a row
fail, we stop: no point asking a dead server for the rest.
Every attempt has a 10-minute limit, because a job that hangs is worse than one that fails: it reports nothing.

**One run at a time.** A Postgres *advisory lock* makes a second run exit. Postgres releases it when the
connection closes, even after a crash. A lock file could be left behind and block every later night.

**Detect silence, not only errors.** The nasty failure is the job that never started: no error is logged
because nothing ran. So `/api/status` asks "when did this last *succeed*?" and calls 48 hours without success
overdue. The nightly job can't report its own absence; the API, which runs separately, can.

## From one ocean to all of them

The map started with the Pacific and grew to every ocean. The interesting part is what did *not* change: the
tables, the queries and the region ids. `g5_0_200` is the same square it always was, so old history still fits.
What did change shows how systems grow:

**Ask the data what is sea.** A hand-drawn Pacific outline doesn't scale to the world. `regions.py` now keeps every
square that has some sea in it, according to the coastline file the map draws. Checking 250,000 points against
thousands of coast segments one by one would be slow, so it sweeps line by line (a *scanline fill*): find where one
line of latitude crosses a coast, and everything between two crossings is all land or all sea.

**Ask for positions, not coordinates.** Datasets disagree on longitude (0..360 or -180..180) and on which way latitude
runs. The old code had a setting per dataset for both. For the whole globe we can ask for "first to last, every
Nth", which means the same thing everywhere. Two settings and a special case disappeared.

**A backfill has to know what "done" means.** The nightly job used to skip a month that had any rows. After
the map grew, every old month had rows, just only Pacific ones, so the other oceans would have stayed empty forever with no
error. Now each region records when it was added (`regions.added_at`), and a fetch counts only if it started
after the newest region appeared. Any future change of the grid triggers its own backfill, once.

**Let the job upgrade the database.** The nightly job applies the schema and the region list before downloading. Both are
safe to repeat, so there is no separate upgrade step to forget.

**Check instead of guessing a lifetime.** Browsers used to keep the region shapes for a day, so after an upgrade
you could see the old map until tomorrow. Now the API sends a fingerprint of the content (an *ETag*). The browser asks
"still this one?" and gets a tiny "304 Not Modified" or the new shapes.

**Every flat map lies somewhere.** Web Mercator stretches the polar seas enormously, so the map has a globe button. The
flat view starts at 20°E, through Africa, which keeps every ocean but the Arctic and Southern in one piece.

## Two sizes of squares

The 5° squares averaged away currents and coasts, so there is now a second grid of 1° squares: 43,354 instead of
1,950. Twenty-two times more of everything breaks things that were fine before, and each one has its own fix.

**Show detail only where it can be seen.** Zoomed out, a 1° square is a couple of pixels wide. So the map draws 5°
squares until zoom 3 and 1° squares after that. Maps call this *level of detail*. Both sizes are averaged from the same
download, so they can't disagree about the source.

**Send only what is on screen.** All the 1° shapes in one file would be about 10 MB before compression. Instead the map asks for
*vector tiles*: the world is cut into 8 × 8 pieces, and it fetches the few it is looking at, 30 KB or so each.
`/api/tiles` has PostGIS cut out the squares, attach the values and encode them (`ST_AsMVT`). We make tiles on request
instead of making files ahead of time (PMTiles), because values change nightly and every layer and month would need its own set.

**Sample finely enough.** A 5° square with a sample every 1° has 25 of them. A 1° square would have had one, which is not an
average. We now take a sample about every 0.25°, 16 per small square. That is a million points per layer and month, so they
travel as NetCDF (binary, 4 MB) instead of JSON text, and NumPy averages them as whole arrays instead of a Python loop.

**Load in bulk.** 45,000 single INSERTs per layer and month would be slow. `db.py` streams rows into a temporary table with
COPY, then upserts them in one statement. Same safety as before, one round trip.

**Watch queries that read everything.** "Which months exist?" used `distinct` over all rows: fine at 200,000, slow at 5
million. It now hops from one month to the next through the index (a *loose index scan*) and takes milliseconds.

**Decide what not to keep.** Salinity has a new value every 3 days, which at 1° means about 5 million rows a year for a map that
only shows months. The 1° grid keeps one time step per month; the small 5° grid keeps everything.

**Upgrade without a broken in-between.** `/api/map` says whether a month exists at 1° (`tile_time`). If not, the map keeps the
big squares, so it works all through the first long download. And because the 1° squares are new regions, the
nightly job sees by itself that every month is due again (see the previous section).

**The antimeridian again.** Our squares use longitudes 0..360 and tiles use -180..180. A square that only *touched* 180° was at first
included in the tile next door, wrapped around the world, and got smeared across the whole tile. The query now needs real overlap.

## Phase 3: online, on one server

```
 internet --443--> caddy --/api--> api --(cache)--> db <-- pipeline <-- systemd timer, 03:30 UTC
                     |                               ^
                     +--> page and pictures          +-- no port open to the internet
```

**One server, not several.** Database, API and web server share one 4 GB machine. If it breaks, the map is down until it is
rebuilt. For this map that is a fair trade: spreading out would cost several times more and be harder to run, and nearly all the
data can be downloaded again. The parts are already separate containers, so moving one to its own machine later is a small step.

**A reverse proxy in front.** Caddy is the only program the internet can talk to. It handles HTTPS and hands out plain files
itself, and passes on only `/api`. HTTPS also works without a domain name: Let's Encrypt gives certificates to bare IP addresses if
they last only 6 days, and Caddy renews them.

**Several layers of protection.** Hetzner's firewall opens three ports. The database publishes none, so its password can't
even be tried from outside. The API's connection is read-only and stops any query after 10 seconds. Each layer assumes the one
before it has failed. (Why not Ubuntu's own firewall? Docker's published ports bypass it.)

**Three caches, each closer to the visitor.** The API remembers answers, the visitor's browser keeps tiles for 5 minutes, and it
keeps the land pictures for a week. The API's cache doesn't expire by the clock. Its key includes a *data version* taken from
`ingest_runs`, so the first question after an ingest misses the cache by design. That avoids choosing between "short, so it rarely
helps" and "long, so people see old data". The price is one tiny query per request.

**What we skipped:** a CDN (worth it if visitors far from Europe find the map slow; the cache headers are ready for it), a
staging server, and Kubernetes.

## Choices so far

| Piece | Phase 0 | Phase 1 (now) | Likely next |
|---|---|---|---|
| Data access | ERDDAP griddap URLs | + chosen month, + Copernicus Marine (O2, pH, nutrients) | depth levels, Argo floats |
| Storage | JSON file | PostGIS, history kept | partitions by year if it grows large |
| API | none | FastAPI, read-only | CDN if far-away visitors find it slow |
| Map | MapLibre + GeoJSON | same, month picker + history chart, 1° squares as vector tiles | finer squares near reefs |
| Scheduling | by hand | nightly job, launchd on the Mac (phase 2), systemd timer on the server (phase 3) | alerts when a night fails |

## Phases

0. Static prototype: one snapshot, five surface variables, 5° grid. Done.
1. Database + API, keep history. Done.
2. Nightly automation. Done, and 1° squares as map tiles.
3. **Deploy online** (this): one Hetzner server, see [deploy.md](deploy.md).
4. Reefs (Allen Coral Atlas, Coral Reef Watch bleaching alerts).
5. Fish (OBIS occurrences, Global Fishing Watch).

## Things worth learning next

- Run `explain analyze` on the history query in `api/main.py` and find the index it uses. Then imagine the
  primary key ordered as (`time, region_id, variable`) and work out why that query would get slower.
- Open the browser's network tab and zoom past level 3. Watch which tiles load, and what happens when you pan or
  switch layers.
- Read one ERDDAP URL from `ingest.py` in your browser and change the stride. That is "push the query to the
  data server" in practice.
