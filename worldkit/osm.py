"""Pull OpenStreetMap data for an area via Overpass and emit GeoJSON layers."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from worldkit.area import BBox, USER_AGENT

log = logging.getLogger(__name__)

OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

# Tag keys that mark a feature we want, grouped into output layers.
LAYER_TAGS: dict[str, tuple[str, ...]] = {
    "buildings": ("building", "building:part"),
    "roads": ("highway",),
    "aeroways": ("aeroway",),  # runways/taxiways/aprons — Edwards AFB et al.
    "water": ("water", "waterway",),
    "landuse": ("landuse", "leisure", "natural"),
    "barriers": ("barrier",),
    "power": ("power",),
    "pois": ("amenity", "shop", "tourism", "man_made", "military", "emergency"),
}

# Closed ways with any of these keys are polygons rather than closed lines.
_AREA_KEYS = {
    "building", "building:part", "landuse", "leisure", "natural", "amenity",
    "water", "military", "man_made", "tourism", "shop", "emergency",
}
_AREA_AEROWAY = {"apron", "helipad", "heliport", "terminal", "hangar"}


def build_query(bbox: BBox, timeout_s: int = 180) -> str:
    bb = f"{bbox.south},{bbox.west},{bbox.north},{bbox.east}"
    keys = sorted({k for tags in LAYER_TAGS.values() for k in tags})
    clauses = "".join(f'nwr["{key}"]({bb});' for key in keys)
    return f"[out:json][timeout:{timeout_s}];({clauses});out geom qt;"


def fetch_osm(
    bbox: BBox,
    *,
    session: requests.Session | None = None,
    timeout_s: int = 180,
) -> dict[str, dict[str, Any]]:
    """Fetch OSM features in ``bbox`` and return {layer: FeatureCollection}."""
    sess = session or requests.Session()
    query = build_query(bbox, timeout_s)
    payload = _post_overpass(sess, query, timeout_s)
    layers: dict[str, list[dict[str, Any]]] = {name: [] for name in LAYER_TAGS}
    seen: set[tuple[str, int]] = set()
    for element in payload.get("elements", []):
        ident = (element["type"], element["id"])
        if ident in seen or not element.get("tags"):
            continue
        seen.add(ident)
        feature = _element_to_feature(element)
        if feature is None:
            continue
        layer = _classify(element["tags"])
        if layer is not None:
            layers[layer].append(feature)
    return {
        name: {"type": "FeatureCollection", "features": feats}
        for name, feats in layers.items()
    }


def _post_overpass(sess: requests.Session, query: str, timeout_s: int) -> dict:
    last_error: Exception | None = None
    for attempt, url in enumerate(OVERPASS_MIRRORS * 2):
        try:
            resp = sess.post(
                url,
                data={"data": query},
                headers={"User-Agent": USER_AGENT},
                timeout=timeout_s + 30,
            )
            if resp.status_code in (429, 504):
                raise requests.HTTPError(f"{resp.status_code} from {url}")
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as err:
            last_error = err
            wait = 2**attempt
            log.warning("Overpass request failed (%s); retrying in %ss", err, wait)
            time.sleep(wait)
    raise RuntimeError(f"all Overpass mirrors failed: {last_error}")


def _classify(tags: dict[str, str]) -> str | None:
    for layer, keys in LAYER_TAGS.items():
        if any(k in tags for k in keys):
            return layer
    return None


def _element_to_feature(element: dict[str, Any]) -> dict[str, Any] | None:
    geometry = _element_geometry(element)
    if geometry is None:
        return None
    properties = dict(element.get("tags", {}))
    if "building" in properties or "building:part" in properties:
        height = estimate_building_height_m(properties)
        if height is not None:
            properties["worldkit:height_m"] = height
    return {
        "type": "Feature",
        "id": f"{element['type']}/{element['id']}",
        "properties": properties,
        "geometry": geometry,
    }


#: metres per building storey used when only a level count is tagged
LEVEL_HEIGHT_M = 3.0
DEFAULT_BUILDING_HEIGHT_M = 4.0


def estimate_building_height_m(tags: dict[str, str]) -> float | None:
    """Best-effort roof height in metres for extruding 2.5D buildings.

    Priority: explicit ``height`` tag, then ``building:levels`` x 3 m, then a
    single-storey default. Returns None only if a tag exists but is garbage
    and no fallback applies (never happens in practice — the default covers it).
    """
    raw = tags.get("height") or tags.get("building:height")
    if raw:
        text = raw.lower().strip()
        feet = "ft" in text or "'" in text
        text = text.removesuffix("ft").removesuffix("'").removesuffix("m").strip()
        try:
            value = float(text)
            return round(value * 0.3048, 2) if feet else value
        except ValueError:
            pass
    levels = tags.get("building:levels")
    if levels:
        try:
            return max(float(levels), 1.0) * LEVEL_HEIGHT_M
        except ValueError:
            pass
    return DEFAULT_BUILDING_HEIGHT_M


def _element_geometry(element: dict[str, Any]) -> dict[str, Any] | None:
    kind = element["type"]
    if kind == "node":
        return {"type": "Point", "coordinates": [element["lon"], element["lat"]]}
    if kind == "way":
        coords = _way_coords(element)
        if len(coords) < 2:
            return None
        if coords[0] == coords[-1] and len(coords) >= 4 and _is_area(element["tags"]):
            return {"type": "Polygon", "coordinates": [coords]}
        return {"type": "LineString", "coordinates": coords}
    if kind == "relation":
        return _relation_geometry(element)
    return None


def _way_coords(element: dict[str, Any]) -> list[list[float]]:
    return [[pt["lon"], pt["lat"]] for pt in element.get("geometry") or [] if pt]


def _is_area(tags: dict[str, str]) -> bool:
    if tags.get("area") == "yes":
        return True
    if tags.get("area") == "no":
        return False
    if tags.get("aeroway") in _AREA_AEROWAY:
        return True
    return any(k in tags for k in _AREA_KEYS)


def _relation_geometry(element: dict[str, Any]) -> dict[str, Any] | None:
    """Assemble a (Multi)Polygon from relation member ways by ring stitching."""
    outers = _stitch_rings(element, roles=("outer", ""))
    if not outers:
        return None
    inners = _stitch_rings(element, roles=("inner",))
    polygons = [[ring] for ring in outers]
    for inner in inners:  # attach each hole to the first outer that contains it
        for poly in polygons:
            if _point_in_ring(inner[0], poly[0]):
                poly.append(inner)
                break
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def _stitch_rings(
    element: dict[str, Any], roles: tuple[str, ...]
) -> list[list[list[float]]]:
    segments = [
        _way_coords(member)
        for member in element.get("members", [])
        if member.get("type") == "way"
        and member.get("role", "") in roles
        and member.get("geometry")
    ]
    segments = [seg for seg in segments if len(seg) >= 2]
    rings: list[list[list[float]]] = []
    while segments:
        ring = segments.pop()
        progressed = True
        while ring[0] != ring[-1] and progressed:
            progressed = False
            for i, seg in enumerate(segments):
                if seg[0] == ring[-1]:
                    ring += seg[1:]
                elif seg[-1] == ring[-1]:
                    ring += seg[-2::-1]
                elif seg[-1] == ring[0]:
                    ring = seg[:-1] + ring
                elif seg[0] == ring[0]:
                    ring = seg[::-1][:-1] + ring
                else:
                    continue
                segments.pop(i)
                progressed = True
                break
        if ring[0] == ring[-1] and len(ring) >= 4:
            rings.append(ring)
    return rings


def _point_in_ring(point: list[float], ring: list[list[float]]) -> bool:
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside
