"""Settings shared by the pipeline scripts.

Everything that describes *what* we measure lives here, so adding a new
variable later (oxygen, pH, nutrients...) is a config change, not a code change.
"""

ERDDAP = "https://coastwatch.pfeg.noaa.gov/erddap"

# The Pacific "box" we work inside. Longitudes use 0..360 so the basin is one
# continuous range instead of being split at the antimeridian (180°).
LON_MIN, LON_MAX = 120.0, 290.0
LAT_MIN, LAT_MAX = -60.0, 60.0

# Size of one region (grid cell), in degrees. 5° is coarse but keeps the first
# draft small. See docs/architecture.md for why the region scheme is swappable.
CELL_DEG = 5.0

# Rough outline of the Pacific basin (lon 0..360, lat). A cell belongs to the
# Pacific when its centre is inside this polygon. It mainly exists to cut out
# the Caribbean, Gulf of Mexico and the Indian Ocean side of Australia.
PACIFIC_OUTLINE = [
    (120, 65), (120, -5), (142, -10), (147, -44), (147, -60),
    (292, -60), (290, -54), (283, 0), (280, 7), (276, 9), (268, 14),
    (263, 16.5), (254, 22), (246, 32), (236, 49), (215, 61), (200, 66),
    (191, 66), (160, 66), (120, 65),
]

# One entry per variable shown on the map.
#   dataset : ERDDAP griddap dataset id
#   var     : variable inside that dataset
#   lon360  : True if the dataset uses 0..360 longitudes, False for -180..180
#   lat_desc: True if the dataset stores latitude north-to-south
#   extra   : extra dimension selectors between time and latitude (e.g. altitude)
#   stride  : take every Nth grid point (we only need ~1° samples for 5° cells)
VARIABLES = {
    "sst": {
        "label": "Sea surface temperature",
        "units": "°C",
        "dataset": "NOAA_DHW_monthly_Lon0360",
        "var": "sea_surface_temperature",
        "lon360": True, "lat_desc": True, "extra": "", "stride": 20,
        "source": "NOAA Coral Reef Watch, monthly 5 km",
    },
    "sst_anomaly": {
        "label": "Temperature anomaly",
        "units": "°C",
        "dataset": "NOAA_DHW_monthly_Lon0360",
        "var": "sea_surface_temperature_anomaly",
        "lon360": True, "lat_desc": True, "extra": "", "stride": 20,
        "source": "NOAA Coral Reef Watch, monthly 5 km",
    },
    "chlorophyll": {
        "label": "Chlorophyll-a",
        "units": "mg/m³",
        "dataset": "erdMH1chlamday_R2022NRT",
        "var": "chlorophyll",
        "lon360": False, "lat_desc": True, "extra": "", "stride": 24,
        "source": "NASA Aqua MODIS via NOAA CoastWatch, monthly 4 km",
    },
    "clarity_kd490": {
        "label": "Water clarity (Kd490)",
        "units": "1/m",
        "dataset": "nesdisVHNSQkd490Monthly_Lon0360",
        "var": "kd_490",
        "lon360": True, "lat_desc": True, "extra": "[(0.0)]", "stride": 27,
        "source": "NOAA S-NPP VIIRS, monthly 4 km",
    },
    "salinity": {
        "label": "Sea surface salinity",
        "units": "PSU",
        "dataset": "coastwatchSMOSv662SSS3day_Lon0360",
        "var": "sss",
        "lon360": True, "lat_desc": False, "extra": "[(0.0)]", "stride": 4,
        "source": "ESA SMOS via NOAA CoastWatch, 3-day 0.25°",
    },
}
