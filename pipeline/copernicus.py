"""Read Copernicus Marine model data (oxygen, pH, nutrients) as ingest samples.

Copernicus needs a free account. Log in once on your machine and the toolbox remembers it:
    copernicusmarine login
That stores your credentials in ~/.copernicusmarine on your computer. Nothing here (and
nothing in the repo) ever holds the password.

Unlike ERDDAP, where we build a URL, here the toolbox gives us an xarray Dataset that is
*lazy*: slicing it only describes what we want, and data is downloaded when we read values.
So we slice down to one time step, the top depth level and every 4th grid point first, and
only then pull the numbers. Same idea as ERDDAP's stride: push the cutting to the server.
"""
import os
from pathlib import Path

import copernicusmarine

from config import LAT_MAX, LAT_MIN, LON_MAX, LON_MIN


def require_login():
    """Fail fast instead of letting the toolbox stop and wait for a typed password,
    which would hang an unattended (nightly) run forever."""
    if os.environ.get("COPERNICUSMARINE_SERVICE_USERNAME"):
        return
    home = Path.home() / ".copernicusmarine"
    if not any((home / f).exists() for f in (".copernicusmarine-credentials", ".netrc", "_netrc")) \
            and not (Path.home() / ".netrc").exists():
        raise RuntimeError("Not logged in to Copernicus Marine. Run once: copernicusmarine login")


def lon_ranges():
    # Copernicus global grids run -180..180, so the Pacific is two pieces either side of 180°.
    return [(LON_MIN, 179.99), (-180.0, LON_MAX - 360.0)]


def open_slice(cfg, when, lon0, lon1):
    ds = copernicusmarine.open_dataset(
        dataset_id=cfg["dataset"],
        variables=[cfg["var"]],
        minimum_longitude=lon0, maximum_longitude=lon1,
        minimum_latitude=LAT_MIN, maximum_latitude=LAT_MAX,
        minimum_depth=0, maximum_depth=1,  # top level only (~0.5 m)
    )
    da = ds[cfg["var"]]
    da = da.isel(time=-1) if when == "last" else da.sel(time=when, method="nearest")
    # Keep only the top level, whatever the vertical axis is called, and drop any other
    # length-1 dimension so we are left with a plain (latitude, longitude) grid.
    for dim in ("depth", "elevation"):
        if dim in da.dims:
            da = da.isel({dim: 0 if dim == "depth" else -1})
    da = da.squeeze(drop=False)
    s = cfg["stride"]
    return da.isel(latitude=slice(None, None, s), longitude=slice(None, None, s))


def samples_from(da):
    """Turn a 2-D (latitude, longitude) DataArray into (time, lat, lon360, value) tuples."""
    t = str(da["time"].values)[:19] + "Z"
    values = da.values  # this is where the download actually happens
    lats, lons = da["latitude"].values, da["longitude"].values
    for i, lat in enumerate(lats):
        for j, lon in enumerate(lons):
            v = values[i, j]
            if v == v:  # NaN (land) is the only value not equal to itself
                yield t, float(lat), float(lon) % 360, float(v)


def fetch(cfg, when="last"):
    require_login()
    for lon0, lon1 in lon_ranges():
        print(f"  open {cfg['dataset']} {cfg['var']} lon {lon0}..{lon1} @ {when}")
        yield from samples_from(open_slice(cfg, when, lon0, lon1))
