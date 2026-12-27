"""Settings shared by the pipeline scripts.

Everything that describes *what* we measure lives here, so adding a new
variable later (oxygen, pH, nutrients...) is a config change, not a code change.
"""

ERDDAP = "https://coastwatch.pfeg.noaa.gov/erddap"

# Size of one region (grid cell), in degrees. 5° is coarse but keeps the
# whole ocean at about 2,000 regions. See docs/architecture.md for why the region scheme is swappable.
CELL_DEG = 5.0

# One entry per variable shown on the map.
#   provider: "erddap" (default, no login) or "copernicus" (free account, see copernicus.py)
#   source  : human-readable credit shown on the map
#   dataset : ERDDAP griddap dataset id
#   var     : variable inside that dataset
#   extra   : extra dimension selectors between time and latitude (e.g. altitude)
#   stride  : take every Nth grid point (we only need ~1° samples for 5° cells)
VARIABLES = {
    "sst": {
        "label": "Sea surface temperature",
        "units": "°C",
        "dataset": "NOAA_DHW_monthly_Lon0360",
        "var": "sea_surface_temperature",
        "extra": "", "stride": 20,
        "source": "NOAA Coral Reef Watch, monthly 5 km",
    },
    "sst_anomaly": {
        "label": "Temperature anomaly",
        "units": "°C",
        "dataset": "NOAA_DHW_monthly_Lon0360",
        "var": "sea_surface_temperature_anomaly",
        "extra": "", "stride": 20,
        "source": "NOAA Coral Reef Watch, monthly 5 km",
    },
    "chlorophyll": {
        "label": "Chlorophyll-a",
        "units": "mg/m³",
        "dataset": "erdMH1chlamday_R2022NRT",
        "var": "chlorophyll",
        "extra": "", "stride": 24,
        "source": "NASA Aqua MODIS via NOAA CoastWatch, monthly 4 km",
    },
    "clarity_kd490": {
        "label": "Water clarity (Kd490)",
        "units": "1/m",
        "dataset": "nesdisVHNSQkd490Monthly_Lon0360",
        "var": "kd_490",
        "extra": "[(0.0)]", "stride": 27,
        "source": "NOAA S-NPP VIIRS, monthly 4 km",
    },
    "salinity": {
        "label": "Sea surface salinity",
        "units": "PSU",
        "dataset": "coastwatchSMOSv662SSS3day_Lon0360",
        "var": "sss",
        "extra": "[(0.0)]", "stride": 4,
        "source": "ESA SMOS via NOAA CoastWatch, 3-day 0.25°",
    },

    # --- Copernicus Marine global biogeochemistry model (GLOBAL_ANALYSISFORECAST_BGC_001_028) ---
    # A model, not a satellite: it fills cloud gaps and covers chemistry satellites can't see,
    # but values are estimates. 0.25° grid, monthly means, rolling two-year window.
    "oxygen": {
        "label": "Dissolved oxygen",
        "units": "mmol/m³",
        "provider": "copernicus",
        "dataset": "cmems_mod_glo_bgc-bio_anfc_0.25deg_P1M-m",
        "var": "o2", "stride": 4,
        "source": "Copernicus Marine global biogeochemistry model, monthly 0.25°",
    },
    "ph": {
        "label": "pH (acidity)",
        "units": "",
        "provider": "copernicus",
        "dataset": "cmems_mod_glo_bgc-car_anfc_0.25deg_P1M-m",
        "var": "ph", "stride": 4,
        "source": "Copernicus Marine global biogeochemistry model, monthly 0.25°",
    },
    "nitrate": {
        "label": "Nitrate",
        "units": "mmol/m³",
        "provider": "copernicus",
        "dataset": "cmems_mod_glo_bgc-nut_anfc_0.25deg_P1M-m",
        "var": "no3", "stride": 4,
        "source": "Copernicus Marine global biogeochemistry model, monthly 0.25°",
    },
    "phosphate": {
        "label": "Phosphate",
        "units": "mmol/m³",
        "provider": "copernicus",
        "dataset": "cmems_mod_glo_bgc-nut_anfc_0.25deg_P1M-m",
        "var": "po4", "stride": 4,
        "source": "Copernicus Marine global biogeochemistry model, monthly 0.25°",
    },
}
