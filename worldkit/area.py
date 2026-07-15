"""Area-of-interest selection: geocoding, bounding boxes, local frames."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import requests

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "worldkit/0.1 (https://github.com/worlds-project/worldkit)"
EARTH_RADIUS_M = 6_378_137.0


@dataclass(frozen=True)
class BBox:
    """Geographic bounding box in WGS84 degrees."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self) -> None:
        if not (self.west < self.east and self.south < self.north):
            raise ValueError(f"degenerate bbox: {self}")
        if not (-90 <= self.south and self.north <= 90):
            raise ValueError(f"latitude out of range: {self}")

    @property
    def center(self) -> tuple[float, float]:
        """(lat, lon) center."""
        return ((self.south + self.north) / 2, (self.west + self.east) / 2)

    @classmethod
    def from_center_radius(cls, lat: float, lon: float, radius_m: float) -> "BBox":
        dlat = math.degrees(radius_m / EARTH_RADIUS_M)
        dlon = dlat / max(math.cos(math.radians(lat)), 1e-6)
        return cls(lon - dlon, lat - dlat, lon + dlon, lat + dlat)

    def intersects(self, other: "BBox") -> bool:
        return not (
            other.west >= self.east
            or other.east <= self.west
            or other.south >= self.north
            or other.north <= self.south
        )

    def contains(self, lat: float, lon: float) -> bool:
        return self.south <= lat <= self.north and self.west <= lon <= self.east

    @property
    def width_m(self) -> float:
        lat = math.radians(self.center[0])
        return math.radians(self.east - self.west) * EARTH_RADIUS_M * math.cos(lat)

    @property
    def height_m(self) -> float:
        return math.radians(self.north - self.south) * EARTH_RADIUS_M

    def as_list(self) -> list[float]:
        return [self.west, self.south, self.east, self.north]


@dataclass(frozen=True)
class AreaOfInterest:
    """A named area plus the local East-North-Up origin consumers should use."""

    name: str
    bbox: BBox
    origin: tuple[float, float] = field(default=None)  # (lat, lon)

    def __post_init__(self) -> None:
        if self.origin is None:
            object.__setattr__(self, "origin", self.bbox.center)


def geocode(
    query: str,
    *,
    radius_m: float | None = None,
    center: tuple[float, float] | None = None,
    session: requests.Session | None = None,
) -> AreaOfInterest:
    """Resolve a place name to an AreaOfInterest via Nominatim.

    By default the place's own bounding box is used. Pass ``radius_m`` to
    clip to a box of that radius around ``center`` (or the geocoded center),
    which is usually what a simulation wants — administrative boundaries of
    desert towns like California City span tens of kilometres.
    """
    sess = session or requests.Session()
    resp = sess.get(
        NOMINATIM_URL,
        params={"q": query, "format": "jsonv2", "limit": 1},
        headers={"User-Agent": USER_AGENT},
        timeout=30,
    )
    resp.raise_for_status()
    results = resp.json()
    if not results:
        raise LookupError(f"Nominatim found no match for {query!r}")
    hit = results[0]

    anchor = center or (float(hit["lat"]), float(hit["lon"]))
    if radius_m is not None:
        bbox = BBox.from_center_radius(anchor[0], anchor[1], radius_m)
    else:
        south, north, west, east = (float(v) for v in hit["boundingbox"])
        bbox = BBox(west, south, east, north)
    return AreaOfInterest(name=hit.get("display_name", query), bbox=bbox, origin=anchor)
