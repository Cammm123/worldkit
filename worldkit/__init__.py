"""Build reproducible 2D OSM + aerial-imagery worlds for navigation tests.

NOAA Digital Coast is the primary imagery source. USDA NAIP supplies a
whole-area fallback when NOAA has no suitable natural-color coverage.
Everything is persisted locally and described by ``manifest.json``.
"""

from worldkit.area import AreaOfInterest, BBox, geocode
from worldkit.bundle import WorldBundle
from worldkit.osm import fetch_osm

__version__ = "0.1.0"

__all__ = [
    "AreaOfInterest",
    "BBox",
    "WorldBundle",
    "fetch_osm",
    "geocode",
]
