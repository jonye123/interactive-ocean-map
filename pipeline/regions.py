"""Build the map's regions: a 5° grid over the Pacific, written as GeoJSON.

Run:  python pipeline/regions.py           (GeoJSON file only)
      python pipeline/regions.py --db      (also load into the database)
Out:  web/data/regions.geojson, and the `regions` table with --db

Each region gets a stable id like "g5_-10_200" (grid size, south edge, west
edge). The rest of the system only ever refers to regions by this id, so the
grid can later be swapped for H3 hexagons or Longhurst provinces without
touching the map or the stats format.
"""
import json
import math
import sys
from pathlib import Path

from config import CELL_DEG, LAT_MAX, LAT_MIN, LON_MAX, LON_MIN, PACIFIC_OUTLINE

SCHEME = f"grid{int(CELL_DEG)}"

OUT = Path(__file__).resolve().parent.parent / "web" / "data" / "regions.geojson"


def point_in_polygon(x, y, poly):
    """Ray casting: count how many polygon edges a ray to the right crosses."""
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def region_id(lat0, lon0):
    return f"g{int(CELL_DEG)}_{int(lat0)}_{int(lon0)}"


def cell_of(lat, lon):
    """Which cell a point (lon in 0..360) falls into, as (south, west) edges."""
    return (math.floor(lat / CELL_DEG) * CELL_DEG,
            math.floor(lon / CELL_DEG) * CELL_DEG)


def iter_cells():
    lat = LAT_MIN
    while lat < LAT_MAX:
        lon = LON_MIN
        while lon < LON_MAX:
            cx, cy = lon + CELL_DEG / 2, lat + CELL_DEG / 2
            if point_in_polygon(cx, cy, PACIFIC_OUTLINE):
                yield lat, lon
            lon += CELL_DEG
        lat += CELL_DEG


def build():
    features = []
    for lat0, lon0 in iter_cells():
        lat1, lon1 = lat0 + CELL_DEG, lon0 + CELL_DEG
        # Longitudes stay in 0..360 on purpose: MapLibre draws them continuously
        # across the antimeridian instead of tearing the Pacific in two.
        ring = [[lon0, lat0], [lon1, lat0], [lon1, lat1], [lon0, lat1], [lon0, lat0]]
        features.append({
            "type": "Feature",
            "id": len(features),
            "properties": {
                "region_id": region_id(lat0, lon0),
                "name": describe(lat0, lon0),
            },
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        })
    return {"type": "FeatureCollection", "features": features}


def describe(lat0, lon0):
    def fmt_lat(v):
        return "0°" if v == 0 else f"{abs(v):g}°{'N' if v > 0 else 'S'}"

    def fmt_lon(v):
        v = ((v + 180) % 360) - 180
        return f"{abs(v):g}°{'E' if v >= 0 else 'W'}"

    return (f"{fmt_lat(lat0)}–{fmt_lat(lat0 + CELL_DEG)}, "
            f"{fmt_lon(lon0)}–{fmt_lon(lon0 + CELL_DEG)}")


if __name__ == "__main__":
    fc = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(fc, separators=(",", ":")))
    print(f"wrote {len(fc['features'])} regions to {OUT}")
    if "--db" in sys.argv:
        import db
        from config import VARIABLES
        with db.connect() as conn:
            n = db.upsert_regions(conn, fc, SCHEME)
            db.upsert_variables(conn, VARIABLES)
        print(f"loaded {n} regions and {len(VARIABLES)} variables into the database")
