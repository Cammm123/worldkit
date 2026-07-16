"""Web Mercator tile math for the XYZ scheme."""

from __future__ import annotations

import math
from typing import Iterator

from worldkit.area import BBox


def lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    lat = max(min(lat, 85.05112878), -85.05112878)
    n = 2**zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tile_to_bbox(x: int, y: int, zoom: int) -> BBox:
    n = 2**zoom
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return BBox(west, south, east, north)


def tiles_for_bbox(bbox: BBox, zoom: int) -> Iterator[tuple[int, int, int]]:
    """Yield (zoom, x, y) for every tile touching the bbox."""
    x0, y0 = lonlat_to_tile(bbox.west, bbox.north, zoom)
    x1, y1 = lonlat_to_tile(bbox.east, bbox.south, zoom)
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            yield zoom, x, y


def count_tiles(bbox: BBox, zoom: int) -> int:
    x0, y0 = lonlat_to_tile(bbox.west, bbox.north, zoom)
    x1, y1 = lonlat_to_tile(bbox.east, bbox.south, zoom)
    return (x1 - x0 + 1) * (y1 - y0 + 1)


def meters_per_pixel(lat: float, zoom: int, tile_size: int = 256) -> float:
    return (
        2 * math.pi * 6_378_137.0 * math.cos(math.radians(lat)) / (tile_size * 2**zoom)
    )


def zoom_for_resolution(
    lat: float, target_m_per_px: float, *, max_zoom: int = 24
) -> int:
    """Smallest zoom whose resolution is at least as fine as the target."""
    if target_m_per_px <= 0:
        raise ValueError("target resolution must be positive")
    for zoom in range(1, max_zoom + 1):
        if meters_per_pixel(lat, zoom) <= target_m_per_px:
            return zoom
    return max_zoom
