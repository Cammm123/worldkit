"""County aerial imagery: finer than NAIP, inland, and usually older.

County GIS departments publish their own ortho flights, frequently at two to
four times NAIP's pixel density, and in exactly the inland places NOAA Digital
Coast does not reach. That makes them the natural third tier below NOAA-first.

Two properties separate this provider from NOAA and NAIP:

* **The imagery is older.** A county flight is a one-off capture, not an annual
  programme. Ground truth scanned from current imagery will disagree with it.
  ``capture_year`` is recorded so consumers can align label provenance.
* **The licence is usually unstated.** These services are reachable without a
  token, but reachable is not the same as redistributable. Each entry records
  ``redistributable`` explicitly, and it is ``False`` until a county confirms
  otherwise in writing.

Registered services are ArcGIS *cached* image services whose tiling scheme is
the standard Web Mercator pyramid, so cache levels map one-to-one onto worldkit
XYZ zooms and tiles are copied without reprojection.
"""

from __future__ import annotations

import hashlib
import logging
import math
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from worldkit.area import BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import tiles as tile_math

log = logging.getLogger(__name__)

MAX_TILES_DEFAULT = 4096

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


class CountyImageryUnavailable(RuntimeError):
    """No registered county service covers the requested area."""


@dataclass(frozen=True)
class CountyService:
    """A cached county ArcGIS image service.

    ``native_level`` is the deepest cache level that carries real detail. A
    cache often advertises levels below its own source resolution; requesting
    those returns interpolated pixels, so worldkit stops here by default.
    """

    id: str
    name: str
    county: str
    url: str
    native_level: int
    extent: BBox
    capture_year: int
    attribution: str
    redistributable: bool
    rights_note: str
    provider_terms: str

    def native_gsd_m(self, lat: float) -> float:
        return tile_math.meters_per_pixel(lat, self.native_level)

    def covers(self, bbox: BBox) -> bool:
        return (
            bbox.west >= self.extent.west
            and bbox.south >= self.extent.south
            and bbox.east <= self.extent.east
            and bbox.north <= self.extent.north
        )


def _extent_from_3857(xmin: float, ymin: float, xmax: float, ymax: float) -> BBox:
    def to_lon(x: float) -> float:
        return x / 20037508.342789244 * 180.0

    def to_lat(y: float) -> float:
        return math.degrees(
            2 * math.atan(math.exp(y / 20037508.342789244 * math.pi)) - math.pi / 2
        )

    return BBox(to_lon(xmin), to_lat(ymin), to_lon(xmax), to_lat(ymax))


COUNTY_SERVICES: dict[str, CountyService] = {
    "kern-2016": CountyService(
        id="kern-2016",
        name="Kern County 2016 aerial imagery",
        county="Kern County, California",
        url=(
            "https://maps.kerncounty.com/arcgis/rest/services/"
            "KernCounty2016_cached/ImageServer"
        ),
        # The service reports pixelSizeX 0.2986 m in Web Mercator units, which
        # is exactly cache level 19. Levels 20-23 exist in the LOD table but
        # measurably carry no detail beyond level 19.
        native_level=19,
        extent=_extent_from_3857(
            -13380566.94429645,
            4132962.366111127,
            -13092481.756420596,
            4275593.5622654855,
        ),
        capture_year=2016,
        attribution="Aerial imagery: Kern County, California (2016 county flight)",
        # The service returns an empty copyrightText and a null licenseInfo,
        # and the layer is absent from the county open-data catalog. Treat it
        # as internal-use until Kern County GIS confirms terms in writing.
        redistributable=False,
        rights_note=(
            "Kern County publishes no licence for this service: copyrightText is "
            "empty and licenseInfo is null. Reachable without a token is not the "
            "same as redistributable. Confirm terms with Kern County GIS before "
            "distributing a bundle that contains these tiles."
        ),
        provider_terms="https://maps.kerncounty.com/arcgis/rest/services",
    ),
}


def select_service(bbox: BBox, service_id: str | None = None) -> CountyService:
    """Return the registered service covering ``bbox``."""
    if service_id is not None:
        try:
            service = COUNTY_SERVICES[service_id]
        except KeyError:
            known = ", ".join(sorted(COUNTY_SERVICES)) or "none"
            raise CountyImageryUnavailable(
                f"unknown county service {service_id!r}; registered: {known}"
            ) from None
        if not service.covers(bbox):
            raise CountyImageryUnavailable(
                f"{service.name} does not cover the complete area; its extent is "
                f"{[round(v, 4) for v in service.extent.as_list()]}"
            )
        return service

    covering = [s for s in COUNTY_SERVICES.values() if s.covers(bbox)]
    if not covering:
        known = ", ".join(sorted(COUNTY_SERVICES)) or "none"
        raise CountyImageryUnavailable(
            "no registered county imagery service covers the complete area "
            f"(registered: {known})"
        )
    # Prefer the finest, then the most recent.
    covering.sort(key=lambda s: (-s.native_level, -s.capture_year))
    return covering[0]


def download_county_imagery(
    bundle: WorldBundle,
    *,
    zoom: int | None = None,
    service_id: str | None = None,
    max_tiles: int = MAX_TILES_DEFAULT,
    workers: int = 8,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Download county imagery as aligned XYZ PNG tiles.

    ``zoom=None`` uses the service's native cache level rather than the deepest
    level it advertises, so the bundle is not padded with interpolation.
    """
    bundle.ensure_fresh_imagery_target()
    bbox = bundle.aoi.bbox
    service = select_service(bbox, service_id)

    zoom_derived = zoom is None
    if zoom_derived:
        zoom = service.native_level
    native_gsd_m = service.native_gsd_m(bbox.center[0])
    mpp = tile_math.meters_per_pixel(bbox.center[0], zoom)
    if zoom > service.native_level:
        log.warning(
            "z%d is below %s's native cache level z%d (%.3f m/px); the extra "
            "pixels are interpolation, not scene detail",
            zoom,
            service.name,
            service.native_level,
            native_gsd_m,
        )

    total = tile_math.count_tiles(bbox, zoom)
    if total > max_tiles:
        raise RuntimeError(
            f"{total} tiles at z{zoom} exceeds max_tiles={max_tiles}; "
            "lower --zoom, shrink the area, or raise --max-tiles"
        )

    sess = session or _retrying_session()
    target = bundle.root / "imagery2d"
    with tempfile.TemporaryDirectory(prefix=".worldkit-county-", dir=bundle.root) as tmp:
        out_dir = Path(tmp) / "imagery2d"
        out_dir.mkdir()

        results = {"downloaded": 0, "failed": 0, "bytes": 0}
        jobs = list(tile_math.tiles_for_bbox(bbox, zoom))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_fetch_tile, sess, service, z, x, y, out_dir)
                for z, x, y in jobs
            ]
            for future in as_completed(futures):
                size = future.result()
                if size is None:
                    results["failed"] += 1
                else:
                    results["downloaded"] += 1
                    results["bytes"] += size

        if results["failed"]:
            raise RuntimeError(
                f"{service.name} failed to return {results['failed']} of {total} "
                "tiles; no partial imagery was installed"
            )

        content_sha256 = _tree_sha256(out_dir)
        out_dir.replace(target)

    info = {
        "path": "imagery2d/",
        "scheme": "xyz",
        "zoom": zoom,
        "extension": "png",
        "tile_size": 256,
        "meters_per_pixel": round(mpp, 3),
        "native_gsd_m": round(native_gsd_m, 3),
        "native_cache_level": service.native_level,
        "zoom_derived_from_native_gsd": zoom_derived,
        "tiles": results["downloaded"],
        "failed": 0,
        "bytes": results["bytes"],
        "provider": service.name,
        "provider_id": f"county-{service.id}",
        "county": service.county,
        "source_url": service.url,
        "capture_dates": [str(service.capture_year)],
        "capture_year": service.capture_year,
        # Counties cache as JPEG. Transcoding to PNG keeps the bundle layout
        # uniform and adds no further loss, but the tiles are not lossless
        # originals and should not be described as such.
        "source_encoding": "jpeg (cached); stored as png",
        "license": "unstated by the provider",
        "redistributable": service.redistributable,
        "rights_note": service.rights_note,
        "provider_terms": service.provider_terms,
        "attribution": service.attribution,
        "content_sha256": content_sha256,
    }
    bundle.add_layer("imagery2d", info, service.attribution)
    log.info(
        "County imagery: %d tiles (%.1f MB) at z%d from %s (%d capture, %.3f m/px)",
        results["downloaded"],
        results["bytes"] / 1e6,
        zoom,
        service.name,
        service.capture_year,
        mpp,
    )
    if not service.redistributable:
        log.warning("%s", service.rights_note)
    return info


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
    session.headers["User-Agent"] = "worldkit/0.1 county benchmark imagery"
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def _fetch_tile(
    session: requests.Session,
    service: CountyService,
    zoom: int,
    x: int,
    y: int,
    out_dir: Path,
) -> int | None:
    path = out_dir / str(zoom) / str(x) / f"{y}.png"
    if path.exists():
        return path.stat().st_size

    # A cached ArcGIS image service addresses tiles as level/row/col, which is
    # z/y/x in XYZ order.
    try:
        response = session.get(f"{service.url}/tile/{zoom}/{y}/{x}", timeout=60)
        response.raise_for_status()
        body = response.content
        if not response.headers.get("Content-Type", "").lower().startswith("image/"):
            raise requests.RequestException("service returned a non-image response")
        png = _to_png(body)
    except (requests.RequestException, ValueError) as error:
        log.warning("county tile %d/%d/%d failed: %s", zoom, x, y, error)
        return None

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return len(png)


def _to_png(body: bytes) -> bytes:
    """Return ``body`` as PNG, transcoding the JPEG half of a MIXED cache.

    The transcode is pixel-exact: it re-encodes already-decoded samples and
    introduces no additional loss beyond what the cache already carries.
    """
    if body.startswith(_PNG_MAGIC):
        return body
    if not body.startswith(_JPEG_MAGIC):
        raise ValueError("tile is neither PNG nor JPEG")

    import warnings

    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.io import MemoryFile

    # Tiles are deliberately plain images: their position comes from the XYZ
    # path, not from an embedded geotransform.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        with MemoryFile(body) as src, src.open() as dataset:
            pixels = dataset.read()
        with MemoryFile() as dst:
            with dst.open(
                driver="PNG",
                height=pixels.shape[1],
                width=pixels.shape[2],
                count=pixels.shape[0],
                dtype="uint8",
            ) as writer:
                writer.write(pixels)
            return dst.read()


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()
