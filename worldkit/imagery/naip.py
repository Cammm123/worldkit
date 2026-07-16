"""Public-domain 2D aerial imagery from USDA NAIP.

The USDA CONUS NAIP ImageServer is a dynamic image service rather than a
cached XYZ service.  Each Web Mercator tile is therefore requested through
ArcGIS ``exportImage`` and stored in the bundle's regular XYZ layout.
"""

from __future__ import annotations

import logging
import hashlib
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from worldkit.area import BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import tiles as tile_math

log = logging.getLogger(__name__)

NAIP_IMAGE_SERVER = (
    "https://apps.geo.fpac.usda.gov/geo-imagery/rest/services/"
    "naip/conus_naip/ImageServer"
)
NAIP_ATTRIBUTION = "Aerial imagery: USDA National Agriculture Imagery Program (NAIP)"
NAIP_PUBLIC_DOMAIN_URL = (
    "https://www.usgs.gov/centers/eros/science/"
    "usgs-eros-archive-aerial-photography-national-agriculture-imagery-program-naip"
)
MAX_TILES_DEFAULT = 4096
NAIP_SERVICE_GSD_M = 0.3

# Published extent of the CONUS service.  Keep this check client-side so a
# request outside coverage cannot silently produce a bundle of blank tiles.
NAIP_CONUS_EXTENT = BBox(
    -124.69213859958876,
    24.43492768884977,
    -66.8381405790631,
    49.471987956901216,
)


def download_naip_imagery(
    bundle: WorldBundle,
    *,
    zoom: int,
    max_tiles: int = MAX_TILES_DEFAULT,
    workers: int = 8,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Download current USDA NAIP imagery as aligned lossless XYZ PNG tiles."""
    bundle.ensure_fresh_imagery_target()
    bbox = bundle.aoi.bbox
    if not _within_conus(bbox):
        raise RuntimeError(
            "USDA NAIP imagery is only available within the continental "
            "United States; choose another imagery source for this area"
        )

    total = tile_math.count_tiles(bbox, zoom)
    if total > max_tiles:
        raise RuntimeError(
            f"{total} tiles at z{zoom} exceeds max_tiles={max_tiles}; "
            "lower --zoom, shrink the area, or raise --max-tiles"
        )

    sess = session or _retrying_session()
    capture_dates = _query_capture_dates(sess, bbox)
    target = bundle.root / "imagery2d"
    with tempfile.TemporaryDirectory(prefix=".worldkit-naip-", dir=bundle.root) as tmp:
        out_dir = Path(tmp) / "imagery2d"
        out_dir.mkdir()

        results = {"downloaded": 0, "failed": 0, "bytes": 0}
        jobs = list(tile_math.tiles_for_bbox(bbox, zoom))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_fetch_tile, sess, z, x, y, out_dir): (z, x, y)
                for z, x, y in jobs
            }
            for future in as_completed(futures):
                size = future.result()
                if size is None:
                    results["failed"] += 1
                else:
                    results["downloaded"] += 1
                    results["bytes"] += size

        if results["failed"]:
            raise RuntimeError(
                f"USDA NAIP failed to return {results['failed']} of {total} tiles; "
                "no partial imagery was installed"
            )

        content_sha256 = _tree_sha256(out_dir)
        out_dir.replace(target)

    info = {
        "path": "imagery2d/",
        "scheme": "xyz",
        "zoom": zoom,
        "extension": "png",
        "tile_size": 256,
        "meters_per_pixel": round(
            tile_math.meters_per_pixel(bbox.center[0], zoom), 3
        ),
        "native_gsd_m": NAIP_SERVICE_GSD_M,
        "tiles": results["downloaded"],
        "failed": 0,
        "bytes": results["bytes"],
        "provider": "USDA National Agriculture Imagery Program (NAIP)",
        "provider_id": "usda-naip",
        "source_url": NAIP_IMAGE_SERVER,
        "capture_dates": capture_dates,
        "license": "U.S. public domain",
        "redistributable": True,
        "provider_terms": NAIP_PUBLIC_DOMAIN_URL,
        "attribution": NAIP_ATTRIBUTION,
        "content_sha256": content_sha256,
    }
    bundle.add_layer("imagery2d", info, NAIP_ATTRIBUTION)
    log.info(
        "NAIP imagery: %d tiles (%.1f MB) at z%d%s",
        results["downloaded"],
        results["bytes"] / 1e6,
        zoom,
        f"; captured {', '.join(capture_dates)}" if capture_dates else "",
    )
    return info


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _retrying_session() -> requests.Session:
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
    )
    session = requests.Session()
    session.headers["User-Agent"] = "worldkit/0.1 NAIP benchmark imagery"
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def _within_conus(bbox: BBox) -> bool:
    return (
        bbox.west >= NAIP_CONUS_EXTENT.west
        and bbox.south >= NAIP_CONUS_EXTENT.south
        and bbox.east <= NAIP_CONUS_EXTENT.east
        and bbox.north <= NAIP_CONUS_EXTENT.north
    )


def _query_capture_dates(session: requests.Session, bbox: BBox) -> list[str]:
    """Return distinct YYYY-MM-DD acquisition dates touching the AOI."""
    response = session.get(
        f"{NAIP_IMAGE_SERVER}/query",
        params={
            "f": "json",
            "where": "Category = 1",
            "geometry": ",".join(str(value) for value in bbox.as_list()),
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "QQDATE",
            "returnGeometry": "false",
        },
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(f"USDA NAIP catalog query failed: {payload['error']}")
    dates: set[str] = set()
    for feature in payload.get("features", []):
        timestamp_ms = feature.get("attributes", {}).get("QQDATE")
        if timestamp_ms is not None:
            captured = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
            dates.add(captured.date().isoformat())
    return sorted(dates)


def _fetch_tile(
    session: requests.Session,
    zoom: int,
    x: int,
    y: int,
    out_dir: Path,
) -> int | None:
    path = out_dir / str(zoom) / str(x) / f"{y}.png"
    if path.exists():
        return path.stat().st_size

    tile_bbox = tile_math.tile_to_bbox(x, y, zoom)
    try:
        response = session.get(
            f"{NAIP_IMAGE_SERVER}/exportImage",
            params={
                "f": "image",
                "bbox": ",".join(str(value) for value in tile_bbox.as_list()),
                "bboxSR": "4326",
                "imageSR": "3857",
                "size": "256,256",
                "format": "png24",
                "interpolation": "RSP_BilinearInterpolation",
            },
            timeout=60,
        )
        response.raise_for_status()
        if not response.headers.get("Content-Type", "").lower().startswith("image/"):
            raise requests.RequestException("service returned a non-image response")
        if not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise requests.RequestException("service response is not a PNG")
    except requests.RequestException as error:
        log.warning("NAIP tile %d/%d/%d failed: %s", zoom, x, y, error)
        return None

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(response.content)
    return len(response.content)
