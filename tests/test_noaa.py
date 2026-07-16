from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_bounds

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import tiles
from worldkit.imagery.noaa import (
    DAV_MISSIONS_URL,
    NoaaImageryUnavailable,
    download_noaa_imagery,
)

pytestmark = pytest.mark.filterwarnings(
    "ignore:Dataset has no geotransform.*:rasterio.errors.NotGeoreferencedWarning"
)


AOI = BBox(-117.968, 35.122, -117.967, 35.123)
COVERAGE = BBox(-117.9681, 35.1219, -117.9669, 35.1231)
CATALOG_URL = "https://example.noaa.gov/mission/stac/catalog.json"
AGGREGATE_URL = (
    "https://example.noaa.gov/mission/stac/"
    "noaa_imagery_item_collection_m4242.json"
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, mission_payload, documents):
        self.mission_payload = mission_payload
        self.documents = documents
        self.post_calls = []
        self.get_calls = []

    def post(self, url, *, json, timeout):
        self.post_calls.append((url, json, timeout))
        return FakeResponse(self.mission_payload)

    def get(self, url, *, timeout):
        self.get_calls.append((url, timeout))
        return FakeResponse(self.documents[url])


def _bundle(tmp_path: Path, bbox: BBox = AOI) -> WorldBundle:
    return WorldBundle.create(
        tmp_path / "bundle", AreaOfInterest(name="NOAA test", bbox=bbox)
    )


def _mission_payload() -> dict:
    def mission(
        mission_id,
        title,
        provider,
        *,
        resolution=0.5,
        bands=3,
        bytes_per_pixel=None,
        year=2025,
    ):
        return {
            "missionId": mission_id,
            "title": title,
            "dataType": "Imagery",
            "year": year,
            "attributes": {
                "providers": [{"name": provider}],
                "details": {
                    "imagery": {
                        "spatialResolution": resolution,
                        "bands": str(bands),
                        "bytesPerPixel": bytes_per_pixel or bands,
                        "horizontalAccuracy": 150,
                        "horizontalAccuracyUnit": "cm",
                        "horizontalAccuracyDescription": "95% confidence",
                        "radiometricResolution": "8",
                    }
                },
                "links": [
                    {
                        "title": "Metadata",
                        "uri": "https://example.noaa.gov/metadata/4242",
                    },
                    {
                        "title": "Bulk Download",
                        "uri": "https://example.noaa.gov/mission/index.html",
                    }
                ],
            },
        }

    return {
        "missions": {
            "data": [
                mission(9000, "2026 Commercial RGB", "Private Survey Inc."),
                mission(8500, "2026 Partner RGB", "Not NOAA Survey LLC"),
                mission(
                    8000,
                    "2026 NOAA Oblique Imagery",
                    "NOAA National Geodetic Survey",
                ),
                mission(
                    7000,
                    "2026 NOAA Two Band",
                    "NOAA National Geodetic Survey",
                    bands=2,
                    bytes_per_pixel=4,
                ),
                mission(
                    4242,
                    "2025 NOAA Natural Color Orthoimagery",
                    "NOAA National Geodetic Survey",
                ),
                mission(
                    4000,
                    "2024 NOAA Natural Color Orthoimagery",
                    "NOAA National Geodetic Survey",
                    resolution=0.2,
                    year=2024,
                ),
            ]
        }
    }


def _single_noaa_mission_payload() -> dict:
    payload = _mission_payload()
    payload["missions"]["data"] = [
        mission
        for mission in payload["missions"]["data"]
        if mission["missionId"] == 4242
    ]
    return payload


def _write_geotiff(
    path: Path, *, alpha_gap: bool = False, dtype: str = "uint8"
) -> None:
    transform = from_bounds(*COVERAGE.as_list(), 1024, 1024)
    count = 5 if alpha_gap else 3
    data = np.zeros((count, 1024, 1024), dtype=dtype)
    data[0] = 55
    data[1] = 125
    data[2] = 205
    if alpha_gap:
        data[3] = 100
        data[4] = 255
        data[4, 400:624, 400:624] = 0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=1024,
        height=1024,
        count=count,
        dtype=dtype,
        crs="EPSG:4326",
        transform=transform,
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as dataset:
        dataset.write(data)
        if alpha_gap:
            dataset.colorinterp = (
                ColorInterp.red,
                ColorInterp.green,
                ColorInterp.blue,
                ColorInterp.gray,
                ColorInterp.alpha,
            )


def _documents(source: Path, *, item_bbox: BBox = COVERAGE) -> dict:
    return {
        CATALOG_URL: {
            "type": "Catalog",
            "links": [
                {
                    "rel": "item",
                    "href": "source-tile-1.json",
                }
            ],
        },
        AGGREGATE_URL: {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": "source-tile-1",
                    "bbox": item_bbox.as_list(),
                    "geometry": None,
                    "properties": {
                        "license": "NLPL",
                        "datetime": "2025-04-04T17:48:33Z",
                    },
                    "assets": {
                        "visual": {
                            "href": "thumbnail.jpg",
                            "type": "image/jpeg",
                        },
                        "data": {
                            "href": source.as_uri() + "?temporary=not-recorded",
                            "type": "image/tiff; application=geotiff",
                            "roles": ["data"],
                            "proj:epsg": 4326,
                            "file:checksum": "sha256:test-source",
                            "eo:bands": [
                                {"common_name": "red"},
                                {"common_name": "green"},
                                {"common_name": "blue"},
                            ],
                        },
                    },
                }
            ],
        },
    }


def test_noaa_auto_zoom_renders_xyz_and_records_provenance(tmp_path):
    source = tmp_path / "noaa.tif"
    _write_geotiff(source)
    session = FakeSession(_mission_payload(), _documents(source))
    bundle = _bundle(tmp_path)

    info = download_noaa_imagery(
        bundle, session=session, max_tiles=100, workers=1
    )

    expected_zoom = tiles.zoom_for_resolution(AOI.center[0], 0.5)
    output = list(
        (bundle.root / "imagery2d" / str(expected_zoom)).glob("*/*.png")
    )
    assert info["zoom"] == expected_zoom
    assert len(output) == info["tiles"] == tiles.count_tiles(AOI, expected_zoom)
    assert not list((bundle.root / "imagery2d").rglob("*.aux.xml"))
    assert info["provider_id"] == "noaa-digital-coast"
    assert info["mission_id"] == 4242
    assert info["mission_year"] == 2025
    assert info["native_gsd_m"] == 0.5
    assert info["horizontal_accuracy"] == {
        "value": 150.0,
        "unit": "cm",
        "description": "95% confidence",
    }
    assert info["horizontal_accuracy_cm"] == 150.0
    assert info["radiometric_resolution_bits"] == 8.0
    assert info["metadata_url"] == "https://example.noaa.gov/metadata/4242"
    assert info["license"] == "NLPL"
    assert info["redistributable"] is True
    assert info["stac_item_datetimes"] == ["2025-04-04T17:48:33Z"]
    assert info["stac_catalog_url"] == CATALOG_URL
    assert info["stac_item_collection_url"] == AGGREGATE_URL
    assert info["source_assets"] == [
        {
            "item_id": "source-tile-1",
            "asset_key": "data",
            "href": source.as_uri(),
            "bbox": COVERAGE.as_list(),
            "license": "NLPL",
            "datetime": "2025-04-04T17:48:33Z",
            "proj_epsg": 4326,
            "checksum": "sha256:test-source",
        }
    ]
    assert len(info["content_sha256"]) == 64
    assert bundle.manifest["layers"]["imagery2d"] == info
    assert session.post_calls[0][0] == DAV_MISSIONS_URL
    request = session.post_calls[0][1]
    assert request["aoi"].startswith("SRID=4269;POLYGON((")
    assert request["dataTypes"] == ["Imagery"]
    assert request["published"] == "true"
    assert set(request) == {
        "aoi",
        "published",
        "dataTypes",
        "sort",
        "sortField",
        "pageSize",
        "page",
    }
    assert [call[0] for call in session.get_calls] == [
        CATALOG_URL,
        AGGREGATE_URL,
    ]

    with rasterio.open(output[0]) as rendered:
        rgb = rendered.read()
    assert rgb.shape == (4, 256, 256)
    assert int(rgb[0].max()) == 55
    assert int(rgb[1].max()) == 125
    assert int(rgb[2].max()) == 205
    assert int(rgb[3].max()) == 255


def test_noaa_requires_exact_stac_bbox_union_and_leaves_no_partial_state(
    tmp_path,
):
    source = tmp_path / "noaa.tif"
    _write_geotiff(source)
    west = BBox(COVERAGE.west, COVERAGE.south, -117.96755, COVERAGE.north)
    east = BBox(-117.96745, COVERAGE.south, COVERAGE.east, COVERAGE.north)
    documents = _documents(source)
    first = documents[AGGREGATE_URL]["features"][0]
    first["bbox"] = west.as_list()
    second = {
        **first,
        "id": "source-tile-2",
        "bbox": east.as_list(),
    }
    documents[AGGREGATE_URL]["features"].append(second)
    session = FakeSession(_single_noaa_mission_payload(), documents)
    bundle = _bundle(tmp_path)

    with pytest.raises(NoaaImageryUnavailable, match="do not fully cover"):
        download_noaa_imagery(bundle, session=session, max_tiles=100)

    assert "imagery2d" not in bundle.manifest["layers"]
    assert not (bundle.root / "imagery2d").exists()
    assert not list(bundle.root.glob(".imagery2d-noaa-*"))


def test_noaa_honors_alpha_mask_and_discards_staged_tiles_on_gap(tmp_path):
    source = tmp_path / "masked-noaa.tif"
    _write_geotiff(source, alpha_gap=True)
    session = FakeSession(_single_noaa_mission_payload(), _documents(source))
    bundle = _bundle(tmp_path)

    with pytest.raises(NoaaImageryUnavailable, match="uncovered pixels"):
        download_noaa_imagery(
            bundle, zoom=18, session=session, max_tiles=100, workers=1
        )

    assert "imagery2d" not in bundle.manifest["layers"]
    assert not (bundle.root / "imagery2d").exists()
    assert not list(bundle.root.glob(".imagery2d-noaa-*"))


def test_noaa_uses_declared_rgb_band_order(tmp_path):
    source = tmp_path / "reordered.tif"
    _write_geotiff(source)
    documents = _documents(source)
    asset = documents[AGGREGATE_URL]["features"][0]["assets"]["data"]
    asset["eo:bands"] = [
        {"common_name": "blue"},
        {"common_name": "green"},
        {"common_name": "red"},
    ]
    session = FakeSession(_mission_payload(), documents)
    bundle = _bundle(tmp_path)

    info = download_noaa_imagery(
        bundle, zoom=18, session=session, max_tiles=100, workers=1
    )
    output = next((bundle.root / "imagery2d" / "18").glob("*/*.png"))

    with rasterio.open(output) as rendered:
        rgba = rendered.read()
    assert info["extension"] == "png"
    assert int(rgba[0].max()) == 205
    assert int(rgba[1].max()) == 125
    assert int(rgba[2].max()) == 55


def test_noaa_tries_older_mission_when_newest_has_incomplete_coverage(tmp_path):
    source = tmp_path / "older-complete.tif"
    _write_geotiff(source)
    partial = BBox(COVERAGE.west, COVERAGE.south, AOI.center[1], COVERAGE.north)
    documents = _documents(source, item_bbox=partial)
    older_url = (
        "https://example.noaa.gov/mission/stac/"
        "noaa_imagery_item_collection_m4000.json"
    )
    older = copy.deepcopy(documents[AGGREGATE_URL])
    older["features"][0]["bbox"] = COVERAGE.as_list()
    documents[older_url] = older
    session = FakeSession(_mission_payload(), documents)
    bundle = _bundle(tmp_path)

    info = download_noaa_imagery(
        bundle, session=session, max_tiles=100, workers=1
    )

    assert info["mission_id"] == 4000
    assert info["rejected_missions"][0]["mission_id"] == 4242
    assert "do not fully cover" in info["rejected_missions"][0]["reason"]


def test_noaa_rejects_non_8_bit_source_instead_of_lossy_conversion(tmp_path):
    source = tmp_path / "uint16.tif"
    _write_geotiff(source, dtype="uint16")
    session = FakeSession(_single_noaa_mission_payload(), _documents(source))
    bundle = _bundle(tmp_path)

    with pytest.raises(NoaaImageryUnavailable, match="not 8-bit RGB"):
        download_noaa_imagery(
            bundle, zoom=18, session=session, max_tiles=100, workers=1
        )

    assert not (bundle.root / "imagery2d").exists()


def test_noaa_enforces_tile_budget_before_stac_listing(tmp_path):
    session = FakeSession(_mission_payload(), {})
    bundle = _bundle(tmp_path)

    with pytest.raises(RuntimeError, match="exceeds max_tiles"):
        download_noaa_imagery(
            bundle, zoom=24, max_tiles=1, session=session, workers=1
        )

    assert session.post_calls
    assert session.get_calls == []
    assert "imagery2d" not in bundle.manifest["layers"]
