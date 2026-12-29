"""Build the seafloor relief tiles the map draws (web/data/sea-relief/{z}/{x}/{y}.webp).

A one-off build step, like land_texture.py: the seafloor doesn't change.

    pip install numpy scipy pillow
    python pipeline/sea_relief.py          # downloads about 65 MB of elevation tiles, once

The depths are ETOPO1 (NOAA, public domain), read from the open Terrain Tiles on AWS.

The tiles hold only light and shadow: white or black, with the strength in the transparency.
That is what lets one set of tiles work over every layer and month. The map draws the colours
of the data, and lays the same relief on top.
"""
import io
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "data" / "sea-relief"
CACHE = ROOT / ".cache" / "terrarium"
SOURCE = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/5/{x}/{y}.png"
TILE, MAX_ZOOM = 1024, 3
SIZE = TILE * 2 ** MAX_ZOOM  # the whole world, in Web Mercator pixels


def fetch(xy):
    x, y = xy
    path = CACHE / f"{x}-{y}.png"
    if not path.exists():
        with urllib.request.urlopen(SOURCE.format(x=x, y=y), timeout=60) as r:
            path.write_bytes(r.read())
    a = np.asarray(Image.open(io.BytesIO(path.read_bytes())).convert("RGB"), dtype=np.float32)
    return x, y, a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768  # metres, sea below 0


def elevation():
    CACHE.mkdir(parents=True, exist_ok=True)
    world = np.zeros((SIZE, SIZE), dtype=np.float32)
    with ThreadPoolExecutor(16) as pool:
        for x, y, tile in pool.map(fetch, [(x, y) for x in range(32) for y in range(32)]):
            world[y * 256:(y + 1) * 256, x * 256:(x + 1) * 256] = tile
    return world


def hillshade(height, metres_per_pixel, exaggeration):
    """Light from the north-west, 45 degrees up. 0 is flat ground, below 0 shadow, above 0 lit."""
    dy, dx = np.gradient(height)
    dx, dy = dx / metres_per_pixel * exaggeration, dy / metres_per_pixel * exaggeration
    up = np.sqrt(0.5)
    return (dx * 0.5 + dy * 0.5 + up) / np.sqrt(dx * dx + dy * dy + 1) - up


def main():
    height = elevation()
    y = (np.arange(SIZE) + 0.5) / SIZE
    lat = np.arctan(np.sinh(np.pi * (1 - 2 * y)))
    metres = (40_075_016 / SIZE * np.cos(lat)).astype(np.float32)[:, None]  # Mercator stretches the poles

    # Fine ridges plus broad shapes, so it reads both zoomed in and zoomed out.
    shade = 0.6 * hillshade(ndimage.gaussian_filter(height, 1.2), metres, 14) \
        + 0.7 * hillshade(ndimage.gaussian_filter(height, 6), metres, 22)
    strength = np.clip(np.where(shade < 0, -shade * 0.75, shade * 0.55), 0, 0.7)
    strength[height >= 0] = 0  # sea only
    # Dropping barely visible steps makes the files a lot smaller.
    alpha = (strength * 255 / 12).round().astype(np.uint8) * 12
    grey = np.where(shade < 0, 0, 255).astype(np.uint8)
    grey[alpha == 0] = 0
    world = Image.fromarray(np.dstack([grey, grey, grey, alpha]), "RGBA")

    for z in range(MAX_ZOOM, -1, -1):
        n = 2 ** z
        # RGBa: average with the transparency taken into account, so no grey halos appear
        level = world if z == MAX_ZOOM else world.convert("RGBa").resize((TILE * n,) * 2, Image.LANCZOS).convert("RGBA")
        for x in range(n):
            (OUT / str(z) / str(x)).mkdir(parents=True, exist_ok=True)
            for y in range(n):
                box = (x * TILE, y * TILE, (x + 1) * TILE, (y + 1) * TILE)
                level.crop(box).save(OUT / str(z) / str(x) / f"{y}.webp", quality=20, alpha_quality=30, method=4)


if __name__ == "__main__":
    main()
