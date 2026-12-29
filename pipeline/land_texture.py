"""Build the land picture tiles the map draws (web/data/land-tiles/{z}/{x}/{y}.webp).

This is a one-off build step, not part of the nightly refresh: the land doesn't change.
Only rerun it to change how the land looks, or after changing web/data/land.geojson.

    pip install numpy scipy pillow
    pip download --no-deps basemap_data==2.0.0 && unzip basemap_data-*.whl -d basemap
    curl -O https://naturalearth.s3.amazonaws.com/50m_raster/SR_50M.zip          # and unzip
    curl -O https://naturalearth.s3.amazonaws.com/50m_raster/NE1_50M_SR_W.zip    # and unzip
    python pipeline/land_texture.py basemap/mpl_toolkits/basemap_data/bmng.jpg SR_50M.tif NE1_50M_SR_W.tif

What it combines (all public domain):
  - colour: NASA Blue Marble Next Generation, a cloud-free satellite composite
  - relief: Natural Earth shaded relief, which makes the mountains stand out
  - snow-free colour: Natural Earth I land cover, used where the satellite saw spring snow on
    land that isn't permanent ice, so northern Canada and Siberia don't come out white

Why tiles rather than one big image: the browser only downloads the pieces it is looking at.
Each tile is 1024 px but drawn as 512, so it stays sharp on high-density screens.
"""
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

DATA = Path(__file__).resolve().parent.parent / "web" / "data"
OUT = DATA / "land-tiles"
TILE, MAX_ZOOM = 1024, 3
SIZE = TILE * 2 ** MAX_ZOOM  # the whole world, in Web Mercator pixels
Image.MAX_IMAGE_PIXELS = None


def to_mercator(image):
    """Stretch a plain lon/lat picture (90N..90S) into Web Mercator (about 85N..85S)."""
    a = np.asarray(image.resize((SIZE, image.height), Image.LANCZOS), dtype=np.float32)
    y = (np.arange(SIZE) + 0.5) / SIZE
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * y))))
    row = np.clip((90 - lat) / 180 * image.height - 0.5, 0, image.height - 1.001)
    top = row.astype(int)
    f = (row - top).astype(np.float32).reshape(-1, *[1] * (a.ndim - 1))
    return a[top] * (1 - f) + a[top + 1] * f


def land_mask():
    """0..1 coverage of the land polygons the map draws, with smooth edges."""
    n = SIZE * 2
    mask = Image.new("L", (n, n))
    draw = ImageDraw.Draw(mask)
    features = json.loads((DATA / "land.geojson").read_text())["features"]
    land = next(f for f in features if f["properties"]["kind"] == "land")

    def pixels(ring, shift):
        lon, lat = np.array(ring, dtype=float).T[:2]
        lat = np.radians(np.clip(lat, -85.0511, 85.0511))
        y = (1 - np.arcsinh(np.tan(lat)) / np.pi) / 2
        return list(zip((lon + 180 + shift) / 360 * n, y * n))

    for shift in (-360, 0, 360):  # land.geojson uses longitudes past 180
        for outer, *holes in land["geometry"]["coordinates"]:
            draw.polygon(pixels(outer, shift), fill=255)
            for hole in holes:
                draw.polygon(pixels(hole, shift), fill=0)
    return np.asarray(mask.resize((SIZE, SIZE), Image.BOX), dtype=np.float32) / 255


def smoothstep(x, lo, hi):
    t = np.clip((x - lo) / (hi - lo), 0, 1)
    return t * t * (3 - 2 * t)


def compose(satellite, relief, landcover):
    sat = to_mercator(Image.open(satellite).convert("RGB")) / 255
    cover = to_mercator(Image.open(landcover).convert("RGB")) / 255

    # Spring snow: bright and colourless from space, but not ice in the land-cover map.
    snow = smoothstep(sat.min(axis=2), 0.22, 0.42) * (1 - smoothstep(np.ptp(sat, axis=2), 0.10, 0.22))
    ice = smoothstep(ndimage.gaussian_filter(cover.min(axis=2), 3), 0.84, 0.90)
    snow[int(SIZE * 0.37):] = 0  # north of about 42N only
    swap = ndimage.gaussian_filter(snow * (1 - ice), 1.5)[..., None]
    out = sat * (1 - swap) + cover ** 2.6 * np.float32([0.58, 0.60, 0.42]) * swap

    # The satellite's sea is blue: replace it with the nearest land colour, so no blue rim shows
    # where the map's simplified coastline doesn't match the real one.
    r, g, b = np.moveaxis(sat, 2, 0)
    sea = (b > r + 0.06) & (b > g + 0.03) & (sat.min(axis=2) < 0.6)
    sea |= sat.max(axis=2) < 0.10
    sea = ndimage.binary_dilation(ndimage.binary_opening(sea, iterations=2), iterations=4)
    nearest = ndimage.distance_transform_edt(sea, return_distances=False, return_indices=True)
    out = out[nearest[0], nearest[1]]

    shade = to_mercator(Image.open(relief).convert("L")) / 255
    shade /= np.median(shade)
    out = out * np.clip(1 + 0.85 * (shade - 1), 0.6, 1.3)[..., None]
    # Lift the very dark forests, and hold ice below paper white.
    return np.clip(out, 0, 1) ** 0.75 * 0.88


def main(satellite, relief, landcover):
    rgb, alpha = compose(satellite, relief, landcover), land_mask()
    world = Image.fromarray((np.dstack([rgb, alpha]) * 255).round().astype(np.uint8), "RGBA")
    for z in range(MAX_ZOOM, -1, -1):
        n = 2 ** z
        level = world if z == MAX_ZOOM else world.resize((TILE * n, TILE * n), Image.LANCZOS)
        for x in range(n):
            (OUT / str(z) / str(x)).mkdir(parents=True, exist_ok=True)
            for y in range(n):
                box = (x * TILE, y * TILE, (x + 1) * TILE, (y + 1) * TILE)
                level.crop(box).save(OUT / str(z) / str(x) / f"{y}.webp", quality=72, method=4)


if __name__ == "__main__":
    main(*sys.argv[1:4])
