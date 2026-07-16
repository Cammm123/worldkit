"""2D aerial imagery via Cesium ion.

Resolves an ion imagery asset (default: asset 2, Cesium World Imagery /
Bing Aerial) to its tile endpoint and downloads every web-mercator tile
covering the area at the requested zoom into ``imagery2d/<z>/<x>/<y>.<ext>``.

Auth: CESIUM_ION_TOKEN environment variable or explicit ``token=``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from worldkit.area import BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import tiles as tile_math

log = logging.getLogger(__name__)

ION_API = "https://api.cesium.com"
CESIUM_WORLD_IMAGERY_ASSET = 2
MAX_TILES_DEFAULT = 4096


def download_2d_imagery(
    bundle: WorldBundle,
    *,
    zoom: int,
    asset_id: int = CESIUM_WORLD_IMAGERY_ASSET,
    token: str | None = None,
    max_tiles: int = MAX_TILES_DEFAULT,
    workers: int = 8,
) -> dict[str, Any]:
    """Download the 2D tile pyramid level for the bundle's area."""
    token = token or os.environ.get("CESIUM_ION_TOKEN")
    if not token:
        raise RuntimeError(
            "Cesium ion token required: set CESIUM_ION_TOKEN or pass token="
        )
    bbox = bundle.aoi.bbox
    total = tile_math.count_tiles(bbox, zoom)
    if total > max_tiles:
        raise RuntimeError(
            f"{total} tiles at z{zoom} exceeds max_tiles={max_tiles}; "
            "lower --zoom, shrink the area, or raise --max-tiles"
        )

    sess = requests.Session()
    source = _resolve_endpoint(sess, asset_id, token)
    out_dir = bundle.root / "imagery2d"
    out_dir.mkdir(exist_ok=True)

    results: dict[str, int] = {"downloaded": 0, "failed": 0, "bytes": 0}
    jobs = list(tile_math.tiles_for_bbox(bbox, zoom))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_tile, sess, source, z, x, y, out_dir): (z, x, y)
            for z, x, y in jobs
        }
        for future in as_completed(futures):
            size = future.result()
            if size is None:
                results["failed"] += 1
            else:
                results["downloaded"] += 1
                results["bytes"] += size

    if results["failed"] or results["downloaded"] == 0:
        raise RuntimeError(
            f"ion asset {asset_id} failed to return "
            f"{results['failed'] or total} of {total} tiles; "
            "the partial download was left in imagery2d/ for retry. "
            "Common causes: asset pyramid capped below requested zoom, "
            "or asset lacks coverage for this area"
        )

    if _all_tiles_identical(out_dir, source["extension"]):
        log.warning(
            "all %d downloaded tiles are byte-identical — likely a nodata "
            "placeholder; ion asset %d may not cover this area at z%d",
            results["downloaded"], asset_id, zoom,
        )

    info = {
        "path": "imagery2d/",
        "scheme": "xyz",
        "zoom": zoom,
        "extension": source["extension"],
        "meters_per_pixel": round(
            tile_math.meters_per_pixel(bbox.center[0], zoom), 3
        ),
        "tiles": results["downloaded"],
        "failed": results["failed"],
        "bytes": results["bytes"],
        "provider": source["name"],
        "redistributable": False,
        "provider_terms": "https://cesium.com/legal/terms-of-service/",
    }
    bundle.add_layer("imagery2d", info, source["attribution"])
    log.info(
        "2D imagery: %d tiles (%.1f MB) at z%d from %s",
        results["downloaded"], results["bytes"] / 1e6, zoom, source["name"],
    )
    return info


def _resolve_endpoint(
    sess: requests.Session, asset_id: int, token: str
) -> dict[str, Any]:
    """Turn an ion asset id into a concrete tile-URL source description."""
    resp = sess.get(
        f"{ION_API}/v1/assets/{asset_id}/endpoint",
        params={"access_token": token},
        timeout=30,
    )
    resp.raise_for_status()
    endpoint = resp.json()
    if endpoint.get("type") != "IMAGERY":
        raise RuntimeError(f"ion asset {asset_id} is {endpoint.get('type')}, not IMAGERY")

    external = endpoint.get("externalType")
    if external == "BING":
        return _resolve_bing(sess, endpoint, asset_id)
    if external == "GOOGLE_2D_MAPS":
        return _resolve_google_2d(endpoint, asset_id)
    if external:
        raise RuntimeError(f"unsupported external imagery provider: {external}")

    # ion-hosted imagery: URL template + Bearer token
    return {
        "name": f"cesium-ion-asset-{asset_id}",
        "template": endpoint["url"].rstrip("/") + "/{z}/{x}/{y}.jpg",
        "headers": {"Authorization": f"Bearer {endpoint['accessToken']}"},
        "subdomains": [""],
        "extension": "jpg",
        "attribution": endpoint.get(
            "attribution", f"Imagery via Cesium ion asset {asset_id}"
        ),
    }


def _resolve_bing(
    sess: requests.Session, endpoint: dict[str, Any], asset_id: int
) -> dict[str, Any]:
    options = endpoint["options"]
    meta = sess.get(
        f"{options['url']}/REST/v1/Imagery/Metadata/{options.get('mapStyle', 'Aerial')}",
        params={"key": options["key"], "uriScheme": "https"},
        timeout=30,
    )
    meta.raise_for_status()
    resource = meta.json()["resourceSets"][0]["resources"][0]
    template = (
        resource["imageUrl"]
        .replace("{culture}", options.get("culture") or "en-US")
        .replace("http://", "https://")
    )
    return {
        "name": f"bing-{options.get('mapStyle', 'Aerial').lower()}-via-ion-{asset_id}",
        "template": template,
        "headers": {},
        "subdomains": resource.get("imageUrlSubdomains") or [""],
        "extension": "jpg",
        "attribution": "Imagery (c) Microsoft (Bing Maps) via Cesium ion",
    }


def _resolve_google_2d(
    endpoint: dict[str, Any], asset_id: int
) -> dict[str, Any]:
    """Cesium ion proxies Google's Map Tiles API; session + key ride as query params."""
    options = endpoint["options"]
    base = options["url"].rstrip("/")
    params = urlencode({"session": options["session"], "key": options["key"]})
    template = f"{base}/v1/2dtiles/{{z}}/{{x}}/{{y}}?{params}"
    image_format = options.get("imageFormat", "jpeg").lower()
    extension = "jpg" if image_format in ("jpg", "jpeg") else image_format
    return {
        "name": f"google-2d-via-ion-{asset_id}",
        "template": template,
        "headers": {},
        "subdomains": [""],
        "extension": extension,
        "attribution": f"Imagery (c) Google via Cesium ion asset {asset_id}",
    }


def _all_tiles_identical(out_dir: Path, extension: str) -> bool:
    """True if every tile on disk has the same bytes (nodata placeholder)."""
    tiles = list(out_dir.rglob(f"*.{extension}"))
    if len(tiles) < 2:
        return False
    first = hashlib.md5(tiles[0].read_bytes()).hexdigest()
    return all(hashlib.md5(t.read_bytes()).hexdigest() == first for t in tiles[1:])


def _fetch_tile(
    sess: requests.Session,
    source: dict[str, Any],
    z: int,
    x: int,
    y: int,
    out_dir: Path,
) -> int | None:
    path = out_dir / str(z) / str(x) / f"{y}.{source['extension']}"
    if path.exists():
        return path.stat().st_size
    url = (
        source["template"]
        .replace("{subdomain}", random.choice(source["subdomains"]))
        .replace("{quadkey}", tile_math.quadkey(x, y, z))
        .replace("{z}", str(z))
        .replace("{x}", str(x))
        .replace("{y}", str(y))
    )
    try:
        resp = sess.get(url, headers=source["headers"], timeout=60)
        resp.raise_for_status()
    except requests.RequestException as err:
        log.warning("tile %d/%d/%d failed: %s", z, x, y, err)
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(resp.content)
    return len(resp.content)
