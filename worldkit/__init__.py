"""worldkit — build self-contained geo world bundles for agentic navigation.

Pick a city (or bbox), pull OpenStreetMap vectors, then optionally add
2D aerial imagery (Cesium ion) for high-altitude agents or a regional
3D Tiles cache (Google Photorealistic 3D Tiles) for ground/low-altitude
agents. Everything lands in a bundle directory described by manifest.json.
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
