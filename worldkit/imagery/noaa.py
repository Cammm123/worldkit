"""Benchmark imagery from NOAA Digital Coast's Data Access Viewer.

The DAV mission API is used only for discovery.  Imagery comes from the
mission's public Bulk Download STAC catalog and is persisted as aligned,
lossless XYZ PNG tiles so a benchmark never depends on a live basemap.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import warnings
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from worldkit.area import BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import tiles as tile_math

log = logging.getLogger(__name__)

DAV_MISSIONS_URL = "https://coast.noaa.gov/dataviewer/api/v1/missions"
NOAA_ATTRIBUTION = "Aerial imagery: NOAA Digital Coast Data Access Viewer"
NOAA_DATA_VIEWER_URL = "https://coast.noaa.gov/dataviewer/"
MAX_TILES_DEFAULT = 4096

_EXCLUDED_IMAGERY = re.compile(
    r"\b(?:infrared|near[ -]?infrared|nir|cir|oblique|hyperspectral)\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_REDISTRIBUTABLE_LICENSES = {
    "NLPL",
    "PDDL-1.0",
    "CC0-1.0",
    "CC-BY-3.0",
    "CC-BY-4.0",
    "PUBLIC-DOMAIN",
}


class NoaaImageryUnavailable(RuntimeError):
    """NOAA discovery, coverage, catalog, or source imagery was unavailable."""


class _TileBudgetExceeded(RuntimeError):
    pass


def download_noaa_imagery(
    bundle: WorldBundle,
    *,
    zoom: int | None = None,
    max_tiles: int = MAX_TILES_DEFAULT,
    workers: int = 4,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Download the newest suitable complete NOAA mission for the bundle AOI.

    ``workers`` is accepted as part of the common imagery-provider interface.
    GDAL datasets are intentionally rendered sequentially because their
    handles and block caches are not safely shared between Python threads.
    """
    if zoom is not None and zoom < 0:
        raise ValueError("zoom must be non-negative")
    if max_tiles <= 0:
        raise ValueError("max_tiles must be positive")
    if workers <= 0:
        raise ValueError("workers must be positive")
    _assert_empty_imagery_target(bundle)

    sess = session or _retrying_session()
    missions = _discover_missions(sess, bundle.aoi.bbox)
    allow_file_sources = session is not None and not isinstance(
        session, requests.Session
    )
    rejected: list[dict[str, Any]] = []
    budget_errors: list[_TileBudgetExceeded] = []
    for mission in missions:
        try:
            info = _download_noaa_mission(
                bundle,
                mission,
                zoom=zoom,
                max_tiles=max_tiles,
                session=sess,
                allow_file_sources=allow_file_sources,
            )
        except _TileBudgetExceeded as error:
            budget_errors.append(error)
            if zoom is not None:
                raise RuntimeError(str(error)) from error
            safe_reason = _safe_error_text(error)
            rejected.append(
                {"mission_id": mission["mission_id"], "reason": safe_reason}
            )
        except NoaaImageryUnavailable as error:
            safe_reason = _safe_error_text(error)
            rejected.append(
                {"mission_id": mission["mission_id"], "reason": safe_reason}
            )
            log.warning(
                "NOAA mission %s rejected: %s",
                mission["mission_id"],
                safe_reason,
            )
        else:
            if rejected:
                info["rejected_missions"] = rejected
            return info

    if budget_errors:
        raise RuntimeError(str(budget_errors[0])) from budget_errors[0]
    summary = "; ".join(
        f"{item['mission_id']}: {item['reason']}" for item in rejected[:5]
    )
    raise NoaaImageryUnavailable(
        "NOAA had no natural-color mission with complete usable coverage"
        + (f" ({summary})" if summary else "")
    )


def _download_noaa_mission(
    bundle: WorldBundle,
    mission: dict[str, Any],
    *,
    zoom: int | None,
    max_tiles: int,
    session: requests.Session,
    allow_file_sources: bool,
) -> dict[str, Any]:
    sess = session
    selected_zoom = zoom
    if selected_zoom is None:
        selected_zoom = tile_math.zoom_for_resolution(
            bundle.aoi.bbox.center[0], mission["native_gsd_m"]
        )

    # Enforce the bundle budget before opening the STAC catalog.  A catalog
    # may contain thousands of source assets even for a modest output AOI.
    total_tiles = tile_math.count_tiles(bundle.aoi.bbox, selected_zoom)
    if total_tiles > max_tiles:
        raise _TileBudgetExceeded(
            f"{total_tiles} tiles at z{selected_zoom} exceeds "
            f"max_tiles={max_tiles}; lower --zoom, shrink the area, or "
            "raise --max-tiles"
        )

    catalog_url = _bulk_download_catalog_url(mission["bulk_download_url"])
    items, item_collection_url = _load_stac_items(
        sess, catalog_url, mission["mission_id"]
    )
    assets = _select_tiff_assets(
        items,
        bundle.aoi.bbox,
        allow_file_sources=allow_file_sources,
    )
    if not assets:
        raise NoaaImageryUnavailable(
            f"NOAA mission {mission['mission_id']} has no STAC TIFF assets "
            "intersecting the requested area"
        )
    if not _rectangles_cover(
        [asset["bbox"] for asset in assets], bundle.aoi.bbox
    ):
        raise NoaaImageryUnavailable(
            f"NOAA mission {mission['mission_id']} STAC TIFFs do not fully "
            "cover the requested area"
        )

    staging = Path(
        tempfile.mkdtemp(prefix=".imagery2d-noaa-", dir=bundle.root)
    )
    try:
        rendered = _render_xyz(
            assets,
            bundle.aoi.bbox,
            selected_zoom,
            staging,
        )
        output_sha256 = _hash_paths(rendered["paths"], staging)
        stac_licenses = sorted(
            {asset["license"] for asset in assets if asset.get("license")}
        )
        all_assets_licensed = all(asset.get("license") for asset in assets)
        stac_item_datetimes = sorted(
            {
                asset["datetime"]
                for asset in assets
                if asset.get("datetime")
            }
        )
        license_value: str | list[str]
        if not all_assets_licensed:
            license_value = "Incomplete STAC license metadata; see source_assets"
        elif len(stac_licenses) == 1:
            license_value = stac_licenses[0]
        elif stac_licenses:
            license_value = stac_licenses
        else:
            license_value = "See mission-specific NOAA metadata"
        info = {
            "path": "imagery2d/",
            "scheme": "xyz",
            "zoom": selected_zoom,
            "extension": "png",
            "tile_size": 256,
            "meters_per_pixel": round(
                tile_math.meters_per_pixel(
                    bundle.aoi.bbox.center[0], selected_zoom
                ),
                3,
            ),
            "native_gsd_m": round(mission["native_gsd_m"], 4),
            "tiles": len(rendered["paths"]),
            "failed": 0,
            "bytes": rendered["bytes"],
            "provider": mission["provider"],
            "provider_id": "noaa-digital-coast",
            "mission_id": mission["mission_id"],
            "mission_title": mission["title"],
            "mission_year": mission["year"],
            "horizontal_accuracy": mission["horizontal_accuracy"],
            "horizontal_accuracy_cm": mission["horizontal_accuracy_cm"],
            "radiometric_resolution_bits": mission[
                "radiometric_resolution_bits"
            ],
            "source_url": NOAA_DATA_VIEWER_URL,
            "metadata_url": mission["metadata_url"],
            "stac_catalog_url": _provenance_url(catalog_url),
            "stac_item_collection_url": _provenance_url(
                item_collection_url
            ),
            "source_assets": [
                {
                    "item_id": asset["item_id"],
                    "asset_key": asset["asset_key"],
                    "href": _provenance_url(asset["href"]),
                    "bbox": asset["bbox"].as_list(),
                    "license": asset.get("license"),
                    "datetime": asset.get("datetime"),
                    "proj_epsg": asset.get("proj_epsg"),
                    "checksum": asset.get("checksum"),
                }
                for asset in assets
            ],
            "content_sha256": output_sha256,
            "stac_item_datetimes": stac_item_datetimes,
            "license": license_value,
            "redistributable": all_assets_licensed
            and _licenses_are_redistributable(stac_licenses),
            "provider_terms": mission["metadata_url"] or NOAA_DATA_VIEWER_URL,
            "attribution": NOAA_ATTRIBUTION,
        }

        # The rename is atomic because the temporary directory is created on
        # the same filesystem as the bundle.  The manifest is touched only
        # after every source and output coverage check has passed.
        target = bundle.root / "imagery2d"
        os.replace(staging, target)
        bundle.add_layer("imagery2d", info, NOAA_ATTRIBUTION)
    except NoaaImageryUnavailable:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as error:
        shutil.rmtree(staging, ignore_errors=True)
        try:
            import rasterio

            raster_errors: tuple[type[BaseException], ...] = (
                rasterio.errors.RasterioError,
                OSError,
                ValueError,
            )
        except ImportError:
            raster_errors = (OSError, ValueError)
        if isinstance(error, raster_errors):
            raise NoaaImageryUnavailable(
                f"NOAA mission {mission['mission_id']} imagery could not be "
                f"rendered: {error}"
            ) from error
        raise

    log.info(
        "NOAA Digital Coast mission %s: %d tiles (%.1f MB) at z%d",
        mission["mission_id"],
        info["tiles"],
        info["bytes"] / 1e6,
        selected_zoom,
    )
    return info


def _assert_empty_imagery_target(bundle: WorldBundle) -> None:
    bundle.ensure_fresh_imagery_target()


def _discover_missions(
    session: requests.Session, bbox: BBox
) -> list[dict[str, Any]]:
    payload = {
        "aoi": _aoi_wkt(bbox),
        "published": "true",
        "dataTypes": ["Imagery"],
        "sort": "desc",
        "sortField": "year",
        "pageSize": 100,
        "page": 0,
    }
    response_payload = _post_json(session, DAV_MISSIONS_URL, payload)
    raw_missions = response_payload.get("missions", {})
    if isinstance(raw_missions, dict):
        raw_missions = raw_missions.get("data", [])
    if isinstance(raw_missions, dict):
        raw_missions = list(raw_missions.values())
    if not isinstance(raw_missions, list):
        raise NoaaImageryUnavailable(
            "NOAA DAV returned an invalid missions response"
        )

    candidates: list[dict[str, Any]] = []
    for raw in raw_missions:
        candidate = _mission_candidate(raw)
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        raise NoaaImageryUnavailable(
            "NOAA Digital Coast has no suitable published natural-color "
            "imagery mission for the requested area"
        )

    candidates.sort(
        key=lambda item: (
            item["year"] if item["year"] is not None else -1,
            -item["native_gsd_m"],
            -(
                item["horizontal_accuracy_cm"]
                if item["horizontal_accuracy_cm"] is not None
                else float("inf")
            ),
            _sortable_mission_id(item["mission_id"]),
        ),
        reverse=True,
    )
    return candidates


def _discover_mission(
    session: requests.Session, bbox: BBox
) -> dict[str, Any]:
    """Return the highest-ranked mission (compatibility helper)."""
    return _discover_missions(session, bbox)[0]


def _mission_candidate(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    attributes = raw.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}
    data_type = raw.get("dataType") or attributes.get("dataType")
    if str(data_type).lower() != "imagery":
        return None

    details = attributes.get("details")
    if not isinstance(details, dict):
        details = {}
    imagery = details.get("imagery") or details.get("Imagery")
    if not isinstance(imagery, dict):
        imagery = raw.get("imagery")
    if not isinstance(imagery, dict):
        imagery = {}

    providers = attributes.get("providers") or raw.get("providers") or []
    if isinstance(providers, dict):
        providers = [providers]
    provider_names = [_provider_name(provider) for provider in providers]
    provider_names.extend(
        str(value)
        for value in (
            raw.get("providerName"),
            attributes.get("providerName"),
            imagery.get("providerName"),
        )
        if value
    )
    provider_names = [name for name in provider_names if name]
    if not any(_is_noaa_provider(name) for name in provider_names):
        return None

    searchable = " ".join(
        str(value)
        for value in (
            raw.get("title"),
            attributes.get("title"),
            details.get("projectDescription"),
            details.get("sensor"),
            imagery.get("sensor"),
            imagery.get("description"),
        )
        if value
    )
    if _EXCLUDED_IMAGERY.search(searchable):
        return None

    native_gsd = _positive_float(
        _first_present(
            imagery,
            "spatialResolution",
            "spatial_resolution",
            "nativeSpatialResolution",
            "native_gsd_m",
            "gsd",
        )
    )
    bands = _band_count(imagery)
    if native_gsd is None or bands is None or bands < 3:
        return None

    links = attributes.get("links") or raw.get("links") or []
    if not isinstance(links, list):
        links = []
    bulk_url = None
    metadata_url = None
    for link in links:
        if not isinstance(link, dict):
            continue
        title = str(
            link.get("title") or ""
        ).strip()
        link_type = str(link.get("linkTypeName") or "").strip()
        if title.lower() == "metadata" or link_type.lower() == "metadata":
            metadata_url = link.get("uri") or link.get("href") or link.get("url")
        if title.lower() == "bulk download" or link_type.lower() == "data file(s)":
            bulk_url = link.get("uri") or link.get("href") or link.get("url")
    mission_id = raw.get("missionId", raw.get("id"))
    if mission_id is None or not bulk_url:
        return None

    title = str(raw.get("title") or attributes.get("title") or mission_id)
    return {
        "mission_id": mission_id,
        "title": title,
        "year": _mission_year(raw, attributes, imagery, title),
        "provider": next(
            (name for name in provider_names if _is_noaa_provider(name)),
            provider_names[0],
        ),
        "native_gsd_m": native_gsd,
        "bulk_download_url": str(bulk_url),
        "metadata_url": str(metadata_url) if metadata_url else None,
        "horizontal_accuracy": _accuracy_metadata(imagery),
        "horizontal_accuracy_cm": _accuracy_cm(imagery),
        "radiometric_resolution_bits": _positive_float(
            imagery.get("radiometricResolution")
        ),
    }


def _aoi_wkt(bbox: BBox) -> str:
    points = (
        (bbox.west, bbox.south),
        (bbox.east, bbox.south),
        (bbox.east, bbox.north),
        (bbox.west, bbox.north),
        (bbox.west, bbox.south),
    )
    coordinates = ", ".join(f"{lon} {lat}" for lon, lat in points)
    return f"SRID=4269;POLYGON(({coordinates}))"


def _bulk_download_catalog_url(bulk_url: str) -> str:
    parts = urlsplit(bulk_url)
    path = parts.path
    if path.lower().endswith("/stac/catalog.json"):
        catalog_path = path
    elif path.endswith("/"):
        catalog_path = f"{path}stac/catalog.json"
    elif Path(path).suffix:
        catalog_path = f"{path.rsplit('/', 1)[0]}/stac/catalog.json"
    else:
        catalog_path = f"{path.rstrip('/')}/stac/catalog.json"
    return urlunsplit(
        (parts.scheme, parts.netloc, catalog_path, parts.query, "")
    )


def _load_stac_items(
    session: requests.Session, catalog_url: str, mission_id: Any
) -> tuple[list[tuple[dict[str, Any], str]], str]:
    root = _get_json(session, catalog_url)
    aggregate_name = (
        f"noaa_imagery_item_collection_m{mission_id}.json".lower()
    )
    root_links = _links(root)
    aggregate_links = [
        link
        for link in root_links
        if _href_basename(str(link.get("href", ""))).lower()
        == aggregate_name
    ]
    aggregate_url = (
        urljoin(catalog_url, aggregate_links[0]["href"])
        if aggregate_links
        else urljoin(catalog_url, aggregate_name)
    )
    aggregate = _get_json(
        session, aggregate_url, missing_ok=not aggregate_links
    )
    if aggregate is not None:
        items = _features(aggregate, aggregate_url)
        if not items:
            items = _crawl_stac(session, aggregate, aggregate_url)
        if not items:
            raise NoaaImageryUnavailable(
                "NOAA STAC aggregate item collection contains no items"
            )
        return items, aggregate_url

    items = _features(root, catalog_url)
    if not items:
        items = _crawl_stac(session, root, catalog_url)
    if not items:
        raise NoaaImageryUnavailable("NOAA STAC catalog contains no items")
    return items, catalog_url


def _crawl_stac(
    session: requests.Session,
    root: dict[str, Any],
    root_url: str,
) -> list[tuple[dict[str, Any], str]]:
    documents: list[tuple[dict[str, Any], str]] = [(root, root_url)]
    visited = {root_url}
    items: list[tuple[dict[str, Any], str]] = []
    while documents:
        document, document_url = documents.pop(0)
        items.extend(_features(document, document_url))
        for link in _links(document):
            rel = str(link.get("rel", "")).lower()
            if rel not in {"item", "child", "collection"}:
                continue
            href = link.get("href")
            if not href:
                continue
            target_url = urljoin(document_url, str(href))
            if target_url in visited:
                continue
            visited.add(target_url)
            if len(visited) > 10_000:
                raise NoaaImageryUnavailable(
                    "NOAA STAC catalog exceeded the safe traversal limit"
                )
            child = _get_json(session, target_url)
            if child.get("type") == "Feature":
                items.append((child, target_url))
            else:
                documents.append((child, target_url))
    return items


def _select_tiff_assets(
    items: list[tuple[dict[str, Any], str]],
    requested: BBox,
    *,
    allow_file_sources: bool = False,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for item, item_url in items:
        item_bbox = _item_bbox(item)
        if item_bbox is None or not item_bbox.intersects(requested):
            continue
        raw_assets = item.get("assets")
        if not isinstance(raw_assets, dict):
            continue
        candidates: list[
            tuple[tuple[int, str], str, dict[str, Any], list[int] | None]
        ] = []
        for key, asset in raw_assets.items():
            if not isinstance(asset, dict) or not _is_tiff_asset(asset):
                continue
            rgb_indexes = _stac_rgb_band_indexes(asset)
            if rgb_indexes == []:
                continue
            roles = asset.get("roles") or []
            if isinstance(roles, str):
                roles = [roles]
            data_rank = 0 if "data" in [str(role).lower() for role in roles] else 1
            key_rank = 0 if str(key).lower() in {"data", "image", "cog"} else 1
            candidates.append(
                ((data_rank + key_rank, str(key)), str(key), asset, rgb_indexes)
            )
        if not candidates:
            continue
        _, asset_key, asset, rgb_indexes = min(
            candidates, key=lambda entry: entry[0]
        )
        href = urljoin(item_url, str(asset["href"]))
        _validate_asset_url(href, allow_file=allow_file_sources)
        properties = item.get("properties")
        if not isinstance(properties, dict):
            properties = {}
        license_id = properties.get("license") or item.get("license")
        captured = (
            properties.get("datetime")
            or properties.get("start_datetime")
            or properties.get("created")
        )
        checksum = (
            asset.get("file:checksum")
            or asset.get("checksum:multihash")
            or asset.get("checksum")
        )
        selected.append(
            {
                "item_id": str(item.get("id") or _href_basename(item_url)),
                "asset_key": asset_key,
                "href": href,
                "bbox": item_bbox,
                "license": str(license_id) if license_id else None,
                "datetime": str(captured) if captured else None,
                "proj_epsg": asset.get("proj:epsg") or properties.get("proj:epsg"),
                "checksum": str(checksum) if checksum else None,
                "rgb_band_indexes": rgb_indexes,
            }
        )
    selected.sort(key=lambda asset: (asset["item_id"], asset["href"]))
    return selected


def _render_xyz(
    assets: list[dict[str, Any]],
    requested: BBox,
    zoom: int,
    staging: Path,
) -> dict[str, Any]:
    try:
        import numpy as np
        import rasterio
        from rasterio.enums import ColorInterp, Resampling
        from rasterio.errors import NotGeoreferencedWarning
        from rasterio.transform import from_bounds
        from rasterio.vrt import WarpedVRT
        from rasterio.warp import transform_bounds
    except ImportError as error:
        raise NoaaImageryUnavailable(
            "NOAA imagery requires numpy and rasterio; install worldkit's "
            "imagery dependencies"
        ) from error

    datasets: list[dict[str, Any]] = []
    actual_bounds: list[BBox] = []
    try:
        with rasterio.Env(
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            AWS_NO_SIGN_REQUEST="YES",
            GDAL_HTTP_CONNECTTIMEOUT="10",
            GDAL_HTTP_TIMEOUT="60",
            GDAL_HTTP_MAX_RETRY="3",
            GDAL_HTTP_RETRY_DELAY="1",
        ):
            with ExitStack() as stack:
                for asset in assets:
                    dataset = stack.enter_context(
                        rasterio.open(
                            _rasterio_href(asset["href"]),
                            "r",
                            driver="GTiff",
                        )
                    )
                    if dataset.crs is None:
                        raise NoaaImageryUnavailable(
                            f"NOAA source {asset['item_id']} has no CRS"
                        )
                    if dataset.count < 3:
                        raise NoaaImageryUnavailable(
                            f"NOAA source {asset['item_id']} has fewer than "
                            "three imagery bands"
                        )
                    bounds = BBox(
                        *transform_bounds(
                            dataset.crs,
                            "EPSG:4326",
                            *dataset.bounds,
                            densify_pts=21,
                        )
                    )
                    alpha_index = next(
                        (
                            index
                            for index, interpretation in enumerate(
                                dataset.colorinterp, start=1
                            )
                            if interpretation == ColorInterp.alpha
                        ),
                        None,
                    )
                    rgb_indexes = _rgb_band_indexes(
                        dataset,
                        asset.get("rgb_band_indexes"),
                        ColorInterp,
                    )
                    if any(
                        dataset.dtypes[index - 1] != "uint8"
                        for index in rgb_indexes
                    ):
                        raise NoaaImageryUnavailable(
                            f"NOAA source {asset['item_id']} is not 8-bit RGB; "
                            "refusing a lossy radiometric conversion"
                        )
                    actual_bounds.append(bounds)
                    datasets.append(
                        {
                            "dataset": dataset,
                            "asset": asset,
                            "bbox": bounds,
                            "rgb_indexes": rgb_indexes,
                            "alpha_index": alpha_index,
                        }
                    )

                if not _rectangles_cover(actual_bounds, requested):
                    raise NoaaImageryUnavailable(
                        "NOAA source GeoTIFF bounds do not fully cover the "
                        "requested area"
                    )

                aoi_mercator = transform_bounds(
                    "EPSG:4326",
                    "EPSG:3857",
                    *requested.as_list(),
                    densify_pts=21,
                )
                paths: list[Path] = []
                total_bytes = 0
                for z, x, y in tile_math.tiles_for_bbox(requested, zoom):
                    tile_bbox = tile_math.tile_to_bbox(x, y, z)
                    west, south, east, north = transform_bounds(
                        "EPSG:4326",
                        "EPSG:3857",
                        *tile_bbox.as_list(),
                        densify_pts=0,
                    )
                    transform = from_bounds(west, south, east, north, 256, 256)
                    output = np.zeros((3, 256, 256), dtype="uint8")
                    covered = np.zeros((256, 256), dtype=bool)

                    for opened in datasets:
                        if not opened["bbox"].intersects(tile_bbox):
                            continue
                        dataset = opened["dataset"]
                        has_alpha = opened["alpha_index"] is not None
                        vrt_options: dict[str, Any] = {
                            "crs": "EPSG:3857",
                            "transform": transform,
                            "width": 256,
                            "height": 256,
                            "resampling": Resampling.bilinear,
                        }
                        if not has_alpha:
                            vrt_options["add_alpha"] = True
                        with WarpedVRT(dataset, **vrt_options) as vrt:
                            data = vrt.read(opened["rgb_indexes"], masked=False)
                            band_masks = vrt.read_masks(opened["rgb_indexes"])
                            valid = np.all(band_masks > 0, axis=0)
                            alpha_index = (
                                opened["alpha_index"] if has_alpha else vrt.count
                            )
                            alpha = vrt.read([alpha_index], masked=False)[0]
                            valid = valid & (alpha == 255)
                        valid &= ~covered
                        if valid.any():
                            output[:, valid] = data[:, valid]
                            covered[valid] = True

                    required = _required_pixel_mask(
                        transform, aoi_mercator, np
                    )
                    if np.any(required & ~covered):
                        raise NoaaImageryUnavailable(
                            f"NOAA source masks leave uncovered pixels in "
                            f"tile {z}/{x}/{y}"
                        )

                    rgba = np.zeros((4, 256, 256), dtype="uint8")
                    rgba[:3] = output
                    rgba[3, covered] = 255
                    path = staging / str(z) / str(x) / f"{y}.png"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", NotGeoreferencedWarning)
                        with rasterio.open(
                            path,
                            "w",
                            driver="PNG",
                            width=256,
                            height=256,
                            count=4,
                            dtype="uint8",
                        ) as destination:
                            destination.write(rgba)
                            destination.colorinterp = (
                                ColorInterp.red,
                                ColorInterp.green,
                                ColorInterp.blue,
                                ColorInterp.alpha,
                            )
                    paths.append(path)
                    total_bytes += path.stat().st_size
    except NoaaImageryUnavailable:
        raise
    except (rasterio.errors.RasterioError, OSError, ValueError) as error:
        raise NoaaImageryUnavailable(
            f"NOAA source imagery could not be opened or warped: {error}"
        ) from error
    return {"paths": paths, "bytes": total_bytes}


def _rectangles_cover(rectangles: Iterable[BBox], requested: BBox) -> bool:
    """Return whether the exact union of rectangles covers ``requested``."""
    clipped: list[tuple[float, float, float, float]] = []
    for rectangle in rectangles:
        west = max(rectangle.west, requested.west)
        south = max(rectangle.south, requested.south)
        east = min(rectangle.east, requested.east)
        north = min(rectangle.north, requested.north)
        if west < east and south < north:
            clipped.append((west, south, east, north))
    if not clipped:
        return False

    x_edges = sorted(
        {requested.west, requested.east}
        | {value for west, _, east, _ in clipped for value in (west, east)}
    )
    tolerance = 1e-12
    for left, right in zip(x_edges, x_edges[1:]):
        if right - left <= tolerance:
            continue
        midpoint = (left + right) / 2
        intervals = sorted(
            (south, north)
            for west, south, east, north in clipped
            if west - tolerance <= midpoint <= east + tolerance
        )
        cursor = requested.south
        for south, north in intervals:
            if north <= cursor + tolerance:
                continue
            if south > cursor + tolerance:
                return False
            cursor = max(cursor, north)
            if cursor >= requested.north - tolerance:
                break
        if cursor < requested.north - tolerance:
            return False
    return True


def _required_pixel_mask(transform: Any, bounds: tuple[float, ...], np: Any) -> Any:
    west, south, east, north = bounds
    columns = np.arange(256, dtype="float64") + 0.5
    rows = np.arange(256, dtype="float64") + 0.5
    xs = transform.c + columns * transform.a
    ys = transform.f + rows * transform.e
    return (
        (ys[:, None] >= south)
        & (ys[:, None] <= north)
        & (xs[None, :] >= west)
        & (xs[None, :] <= east)
    )


def _post_json(
    session: requests.Session, url: str, payload: dict[str, Any]
) -> dict[str, Any]:
    try:
        response = session.post(url, json=payload, timeout=30)
        response.raise_for_status()
        _validate_noaa_url(getattr(response, "url", url))
        result = response.json()
    except (requests.RequestException, OSError, ValueError) as error:
        raise NoaaImageryUnavailable(
            f"NOAA DAV mission discovery failed: {error}"
        ) from error
    if not isinstance(result, dict):
        raise NoaaImageryUnavailable("NOAA DAV returned invalid JSON")
    return result


def _get_json(
    session: requests.Session,
    url: str,
    *,
    missing_ok: bool = False,
) -> dict[str, Any] | None:
    _validate_noaa_url(url)
    try:
        response = session.get(url, timeout=60)
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            if (
                missing_ok
                and error.response is not None
                and error.response.status_code == 404
            ):
                return None
            raise
        _validate_noaa_url(getattr(response, "url", url))
        result = response.json()
    except (requests.RequestException, OSError, ValueError) as error:
        raise NoaaImageryUnavailable(
            f"NOAA STAC catalog request failed for {_provenance_url(url)}: "
            f"{error}"
        ) from error
    if not isinstance(result, dict):
        raise NoaaImageryUnavailable(
            f"NOAA STAC document is invalid: {_provenance_url(url)}"
        )
    return result


def _validate_noaa_url(url: str) -> None:
    parts = urlsplit(str(url))
    hostname = (parts.hostname or "").lower()
    trusted = (
        hostname == "noaa.gov"
        or hostname.endswith(".noaa.gov")
        or hostname == "coastalimagery.blob.core.windows.net"
    )
    if parts.scheme.lower() != "https" or not trusted:
        raise NoaaImageryUnavailable(
            f"NOAA catalog referenced an untrusted URL: {_provenance_url(url)}"
        )


def _validate_asset_url(url: str, *, allow_file: bool) -> None:
    if allow_file and urlsplit(str(url)).scheme.lower() == "file":
        return
    _validate_noaa_url(url)


def _retrying_session() -> requests.Session:
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        respect_retry_after_header=True,
    )
    session = requests.Session()
    session.headers["User-Agent"] = "worldkit/0.1 NOAA benchmark imagery"
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def _features(
    document: dict[str, Any], document_url: str
) -> list[tuple[dict[str, Any], str]]:
    if document.get("type") == "Feature":
        return [(document, document_url)]
    raw = document.get("features")
    if not isinstance(raw, list):
        return []
    return [(item, document_url) for item in raw if isinstance(item, dict)]


def _links(document: dict[str, Any]) -> list[dict[str, Any]]:
    links = document.get("links")
    if not isinstance(links, list):
        return []
    return [link for link in links if isinstance(link, dict)]


def _item_bbox(item: dict[str, Any]) -> BBox | None:
    bbox = item.get("bbox")
    if isinstance(bbox, (list, tuple)):
        try:
            if len(bbox) == 4:
                return BBox(*(float(value) for value in bbox))
            if len(bbox) == 6:
                return BBox(
                    float(bbox[0]),
                    float(bbox[1]),
                    float(bbox[3]),
                    float(bbox[4]),
                )
        except (TypeError, ValueError):
            return None
    geometry = item.get("geometry")
    if not isinstance(geometry, dict):
        return None
    coordinates: list[tuple[float, float]] = []
    _flatten_coordinates(geometry.get("coordinates"), coordinates)
    if not coordinates:
        return None
    try:
        return BBox(
            min(point[0] for point in coordinates),
            min(point[1] for point in coordinates),
            max(point[0] for point in coordinates),
            max(point[1] for point in coordinates),
        )
    except ValueError:
        return None


def _flatten_coordinates(value: Any, output: list[tuple[float, float]]) -> None:
    if (
        isinstance(value, (list, tuple))
        and len(value) >= 2
        and isinstance(value[0], (int, float))
        and isinstance(value[1], (int, float))
    ):
        output.append((float(value[0]), float(value[1])))
        return
    if isinstance(value, (list, tuple)):
        for child in value:
            _flatten_coordinates(child, output)


def _is_tiff_asset(asset: dict[str, Any]) -> bool:
    href = asset.get("href")
    if not href:
        return False
    suffix = Path(urlsplit(str(href)).path).suffix.lower()
    media_type = str(asset.get("type") or "").lower()
    return suffix in {".tif", ".tiff"} or "tiff" in media_type


def _stac_rgb_band_indexes(asset: dict[str, Any]) -> list[int] | None:
    """Return 1-based RGB indexes, None without metadata, or [] if non-RGB."""
    bands = asset.get("eo:bands")
    if not isinstance(bands, list):
        return None
    common_names = [
        str(band.get("common_name") or "").lower()
        if isinstance(band, dict)
        else ""
        for band in bands
    ]
    try:
        return [common_names.index(color) + 1 for color in ("red", "green", "blue")]
    except ValueError:
        return []


def _rgb_band_indexes(
    dataset: Any,
    stac_indexes: list[int] | None,
    color_interp: Any,
) -> list[int]:
    if stac_indexes:
        if max(stac_indexes) > dataset.count:
            raise NoaaImageryUnavailable(
                "NOAA STAC RGB band metadata exceeds the source band count"
            )
        return stac_indexes
    interpretations = list(dataset.colorinterp)
    try:
        return [
            interpretations.index(color) + 1
            for color in (color_interp.red, color_interp.green, color_interp.blue)
        ]
    except ValueError as error:
        raise NoaaImageryUnavailable(
            "NOAA source does not identify red, green, and blue bands"
        ) from error


def _provider_name(provider: Any) -> str:
    if isinstance(provider, str):
        return provider
    if not isinstance(provider, dict):
        return ""
    name = provider.get("name") or provider.get("providerName") or ""
    abbreviation = (
        provider.get("abbreviated_name")
        or provider.get("abbreviation")
        or provider.get("abbr")
        or ""
    )
    if name and abbreviation and str(abbreviation).lower() not in str(name).lower():
        return f"{name} ({abbreviation})"
    return str(name or abbreviation)


def _is_noaa_provider(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered.startswith("noaa ") or lowered == "noaa" or lowered.startswith(
        "national oceanic and atmospheric administration"
    )


def _band_count(imagery: dict[str, Any]) -> int | None:
    value = _first_present(
        imagery,
        "numberOfBands",
        "number_of_bands",
        "bandCount",
        "band_count",
        "bands",
    )
    if isinstance(value, (list, tuple)):
        return len(value)
    number = _positive_float(value)
    return int(number) if number is not None else None


def _positive_float(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value") or value.get("resolution")
    if isinstance(value, str):
        match = re.search(r"[-+]?\d+(?:\.\d+)?", value)
        value = match.group(0) if match else None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _accuracy_metadata(imagery: dict[str, Any]) -> dict[str, Any] | None:
    value = _positive_float(imagery.get("horizontalAccuracy"))
    if value is None:
        return None
    return {
        "value": value,
        "unit": imagery.get("horizontalAccuracyUnit"),
        "description": imagery.get("horizontalAccuracyDescription"),
    }


def _accuracy_cm(imagery: dict[str, Any]) -> float | None:
    value = _positive_float(imagery.get("horizontalAccuracy"))
    unit = str(imagery.get("horizontalAccuracyUnit") or "").strip().lower()
    if value is None:
        return None
    if unit in {"cm", "centimeter", "centimeters", "centimetre", "centimetres"}:
        return value
    if unit in {"m", "meter", "meters", "metre", "metres"}:
        return value * 100
    if unit in {"mm", "millimeter", "millimeters", "millimetre", "millimetres"}:
        return value / 10
    if unit in {"ft", "foot", "feet"}:
        return value * 30.48
    return None


def _licenses_are_redistributable(licenses: list[str]) -> bool:
    """Return true only for explicit license identifiers we recognize."""
    if not licenses:
        return False
    return all(value.strip().upper() in _REDISTRIBUTABLE_LICENSES for value in licenses)


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _mission_year(
    raw: dict[str, Any],
    attributes: dict[str, Any],
    imagery: dict[str, Any],
    title: str,
) -> int | None:
    for value in (
        raw.get("year"),
        attributes.get("year"),
        imagery.get("year"),
        raw.get("startDate"),
        attributes.get("startDate"),
        title,
    ):
        match = _YEAR.search(str(value or ""))
        if match:
            return int(match.group(1))
        try:
            year = int(value)
        except (TypeError, ValueError):
            continue
        if 1900 <= year <= 2100:
            return year
    return None


def _sortable_mission_id(value: Any) -> tuple[int, str]:
    text = str(value)
    try:
        return 1, f"{int(text):020d}"
    except ValueError:
        return 0, text


def _href_basename(href: str) -> str:
    return Path(unquote(urlsplit(href).path)).name


def _provenance_url(url: str) -> str:
    parts = urlsplit(str(url))
    if not parts.scheme:
        return str(url).split("?", 1)[0].split("#", 1)[0]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _safe_error_text(error: Exception) -> str:
    text = " ".join(str(error).split())
    return re.sub(r"(https?://[^\s?#]+)[?#][^\s]+", r"\1?<redacted>", text)[:500]


def _rasterio_href(url: str) -> str:
    """Keep remote query signatures, but remove query text from file URIs."""
    parts = urlsplit(str(url))
    if parts.scheme == "file":
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return str(url)


def _hash_paths(paths: list[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()
