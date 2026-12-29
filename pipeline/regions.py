"""Build the map's regions: a 5° and a 1° grid over the whole ocean.

Run:  python pipeline/regions.py           (5° GeoJSON file only)
      python pipeline/regions.py --db      (also load both grids into the database)
Out:  web/data/regions.geojson, and the `regions` table with --db

Each region gets a stable id like "g5_-10_200" (grid size, south edge, west
edge). The rest of the system only ever refers to regions by this id, so the
grid can later be swapped for H3 hexagons or Longhurst provinces without
touching the map or the stats format.

A square becomes a region when at least part of it is sea, judged by the same coastlines the
map draws (web/data/land.geojson).
"""
import json
import math
import sys
from bisect import bisect
from pathlib import Path

from config import CELL_DEG, FINE_DEG

SIZES = (CELL_DEG, FINE_DEG)

DATA = Path(__file__).resolve().parent.parent / "web" / "data"
OUT = DATA / "regions.geojson"
NORTH = 85         # web maps can't draw closer to the pole than about 85°


def land_edges():
    """Every coastline edge as (lon, lat, lon, lat). Outer rings only: a hole in the land is
    a lake (the Caspian), and lakes are not part of the ocean."""
    features = json.loads((DATA / "land.geojson").read_text())["features"]
    land = next(f for f in features if f["properties"]["kind"] == "land")
    return [(*a, *b) for polygon in land["geometry"]["coordinates"]
            for a, b in zip(polygon[0], polygon[0][1:])]


def scheme(size):
    return f"grid{int(size)}"


def sea_cells(size=CELL_DEG):
    """The (south, west) edges of every grid square that contains some sea.

    Testing each sample point against each coastline would take minutes. Instead, sweep one
    line of latitude at a time: find where it crosses a coast, sort those longitudes, and the
    line alternates sea, land, sea, land... between them (a "scanline fill").
    """
    edges = land_edges()
    cells = set()
    step = min(0.5, size / 4)   # how finely each square is checked for sea
    for i in range(int((NORTH + 90) / step)):
        lat = -90 + (i + 0.5) * step
        crossings = sorted(x0 + (lat - y0) / (y1 - y0) * (x1 - x0)
                           for x0, y0, x1, y1 in edges if (y0 > lat) != (y1 > lat))
        for j in range(int(360 / step)):
            lon = -180 + (j + 0.5) * step
            if bisect(crossings, lon) % 2 == 0:   # an even number of coasts to the west: sea
                cells.add(cell_of(lat, lon % 360, size))
    return cells


def region_id(lat0, lon0, size=CELL_DEG):
    return f"g{int(size)}_{int(lat0)}_{int(lon0)}"


def cell_of(lat, lon, size=CELL_DEG):
    """Which cell a point (lon in 0..360) falls into, as (south, west) edges."""
    return (math.floor(lat / size) * size,
            math.floor(lon / size) * size)


def build(size=CELL_DEG):
    features = []
    for lat0, lon0 in sorted(sea_cells(size)):
        lat1, lon1 = lat0 + size, lon0 + size
        # Longitudes stay in 0..360 on purpose: no square ever straddles the antimeridian
        # (180°), and ids stay the same as when the map covered only the Pacific.
        ring = [[lon0, lat0], [lon1, lat0], [lon1, lat1], [lon0, lat1], [lon0, lat0]]
        features.append({
            "type": "Feature",
            "id": len(features),
            "properties": {
                "region_id": region_id(lat0, lon0, size),
                "name": describe(lat0, lon0, size),
            },
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        })
    return {"type": "FeatureCollection", "features": features}


def describe(lat0, lon0, size=CELL_DEG):
    def fmt_lat(v):
        return "0°" if v == 0 else f"{abs(v):g}°{'N' if v > 0 else 'S'}"

    def fmt_lon(v):
        v = ((v + 180) % 360) - 180
        if v in (0, -180):   # neither east nor west
            return f"{abs(v):g}°"
        return f"{abs(v):g}°{'E' if v > 0 else 'W'}"

    return (f"{fmt_lat(lat0)}–{fmt_lat(lat0 + size)}, "
            f"{fmt_lon(lon0)}–{fmt_lon(lon0 + size)}")


def load(conn):
    """Put both grids into the database. Returns how many regions there are."""
    import db
    return sum(db.upsert_regions(conn, build(size), scheme(size)) for size in SIZES)


if __name__ == "__main__":
    fc = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(fc, separators=(",", ":")))
    print(f"wrote {len(fc['features'])} regions to {OUT}")
    if "--db" in sys.argv:
        import db
        from config import VARIABLES
        with db.connect() as conn:
            db.apply_schema(conn)
            n = load(conn)
            db.upsert_variables(conn, VARIABLES)
        print(f"loaded {n} regions and {len(VARIABLES)} variables into the database")
