import json

import pytest

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.preview import _validated_labels, _write_labels, write_preview


def test_preview_contains_noaa_imagery_and_simulator_controls(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="Testville", bbox=BBox(-118.0, 35.0, -117.99, 35.01)),
    )
    bundle.write_osm_layers(
        {
            "roads": {
                "type": "FeatureCollection",
                "features": [],
            }
        }
    )
    bundle.add_layer(
        "imagery2d",
        {
            "zoom": 17,
            "extension": "jpg",
            "meters_per_pixel": 0.98,
            "provider": "NOAA Digital Coast",
            "capture_dates": ["2025-04-17"],
        },
        "Aerial imagery: NOAA Digital Coast",
    )

    page = write_preview(bundle).read_text()

    assert "worldkit aerial simulator" in page
    assert "imagery2d/{z}/{x}/{y}." in page
    assert "bounds:bounds" in page
    assert "NOAA Digital Coast" in page
    assert "2025-04-17" in page
    assert "W/S" in page and "Q/E" in page
    assert "manual feature labels" in page
    assert "Nothing is classified automatically" in page
    assert "labels.geojson" in page
    assert "Referring instruction (optional)" in page
    assert "street names (" in page
    assert "buildStreetNameLayer(layers.roads)" in page
    assert "map.getZoom() >= 17" in page
    assert "Next attention item" in page
    assert "Mark review resolved" in page
    assert "review_status === 'attention_needed'" in page
    assert "...(active?.properties || {})" in page
    assert "JSON.stringify(collection,null,2)+'\\n'" in page


def test_manual_label_collection_requires_points_inside_bundle():
    bbox = [-118.0, 35.0, -117.99, 35.01]
    collection = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-117.995, 35.005]},
                "properties": {
                    "id": "label-1",
                    "category": "swimming pool",
                    "source": "manual",
                },
            }
        ],
    }

    assert _validated_labels(json.dumps(collection).encode(), bbox) == collection

    collection["features"][0]["geometry"]["coordinates"] = [-120.0, 35.005]
    with pytest.raises(ValueError, match="outside the bundle bounds"):
        _validated_labels(json.dumps(collection).encode(), bbox)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"category": ""}, "non-empty category"),
        ({"id": ""}, "non-empty id"),
    ],
)
def test_manual_label_collection_requires_identity(change, message):
    properties = {"id": "label-1", "category": "house", **change}
    collection = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-117.995, 35.005]},
                "properties": properties,
            }
        ],
    }

    with pytest.raises(ValueError, match=message):
        _validated_labels(
            json.dumps(collection).encode(), [-118.0, 35.0, -117.99, 35.01]
        )


@pytest.mark.parametrize("alias", ["pool", "swi", "swim", "swimm"])
def test_manual_label_collection_normalizes_pool_category_aliases(alias):
    collection = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-117.995, 35.005]},
                "properties": {"id": "label-1", "category": alias},
            }
        ],
    }

    normalized = _validated_labels(
        json.dumps(collection).encode(), [-118.0, 35.0, -117.99, 35.01]
    )

    assert normalized["features"][0]["properties"]["category"] == "swimming pool"


def test_write_labels_persists_geojson_atomically(tmp_path):
    collection = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-117.995, 35.005]},
                "properties": {"id": "label-1", "category": "house"},
            }
        ],
    }
    path = tmp_path / "labels.geojson"

    _write_labels(path, collection)

    assert json.loads(path.read_text()) == collection
    assert not (tmp_path / ".labels.geojson.tmp").exists()
