from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.preview import write_preview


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
