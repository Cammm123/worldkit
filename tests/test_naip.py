from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery.naip import download_naip_imagery


class FakeResponse:
    def __init__(self, *, payload=None, content=b"", content_type="application/json"):
        self._payload = payload
        self.content = content
        self.headers = {"Content-Type": content_type}

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    # Scene names mirror the live service, which encodes source GSD in
    # centimetres: 060 is the 0.6 m product NAIP flies outside buy-up states.
    scene_names = ("m_3511864_ne_11_060_20240629", "m_3511856_se_11_060_20240629")

    def __init__(self):
        self.calls = []

    def get(self, url, *, params, timeout):
        self.calls.append((url, params, timeout))
        if url.endswith("/query"):
            return FakeResponse(
                payload={
                    "features": [
                        {"attributes": {"QQDATE": 1719619200000, "Name": name}}
                        for name in self.scene_names
                    ]
                }
            )
        return FakeResponse(
            content=b"\x89PNG\r\n\x1a\nfake-png", content_type="image/png"
        )


def test_download_naip_writes_xyz_tiles_and_manifest(tmp_path):
    aoi = AreaOfInterest(
        name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
    )
    bundle = WorldBundle.create(tmp_path / "bundle", aoi)
    session = FakeSession()

    info = download_naip_imagery(
        bundle, zoom=17, workers=1, session=session, max_tiles=10
    )

    files = list((bundle.root / "imagery2d" / "17").glob("*/*.png"))
    assert len(files) == info["tiles"]
    assert info["provider_id"] == "usda-naip"
    assert info["capture_dates"] == ["2024-06-29"]
    assert info["redistributable"] is True
    assert info["native_gsd_m"] == 0.6
    assert info["service_gsd_m"] == 0.3
    assert info["source_gsd_m_observed"] == [0.6]
    assert info["content_sha256"]
    query_call = next(call for call in session.calls if call[0].endswith("/query"))
    assert query_call[1]["outFields"] == "QQDATE,Name"
    assert bundle.manifest["layers"]["imagery2d"] == info
    export_call = next(call for call in session.calls if call[0].endswith("/exportImage"))
    assert export_call[1]["bboxSR"] == "4326"
    assert export_call[1]["imageSR"] == "3857"
    assert export_call[1]["size"] == "256,256"
    assert export_call[1]["format"] == "png24"


def test_naip_rejects_area_outside_conus(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="London", bbox=BBox(-0.2, 51.4, 0.0, 51.6)),
    )
    try:
        download_naip_imagery(bundle, zoom=17, session=FakeSession())
    except RuntimeError as error:
        assert "continental United States" in str(error)
    else:
        raise AssertionError("expected an out-of-coverage error")


def test_naip_rejects_existing_other_imagery_provider(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(
            name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
        ),
    )
    bundle.add_layer(
        "imagery2d",
        {"provider": "NOAA Digital Coast", "provider_id": "noaa-digital-coast"},
        "Aerial imagery: NOAA Digital Coast",
    )
    try:
        download_naip_imagery(bundle, zoom=17, session=FakeSession())
    except RuntimeError as error:
        assert "earlier" in str(error)
    else:
        raise AssertionError("expected an imagery-provider conflict")


class InvalidImageSession(FakeSession):
    def get(self, url, *, params, timeout):
        if url.endswith("/query"):
            return super().get(url, params=params, timeout=timeout)
        return FakeResponse(content=b"not an image", content_type="text/plain")


def test_naip_failure_never_installs_partial_tiles(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(
            name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
        ),
    )

    try:
        download_naip_imagery(
            bundle, zoom=17, workers=1, session=InvalidImageSession(), max_tiles=10
        )
    except RuntimeError as error:
        assert "no partial imagery" in str(error)
    else:
        raise AssertionError("expected a tile failure")

    assert not (bundle.root / "imagery2d").exists()
    assert "imagery2d" not in bundle.manifest["layers"]


class MixedGsdSession(FakeSession):
    # A buy-up 0.3 m quad next to a standard 0.6 m quad.
    scene_names = ("m_3511864_ne_11_030_20240629", "m_3511856_se_11_060_20240629")


class UnnamedSceneSession(FakeSession):
    scene_names = ()


def test_native_gsd_reports_coarsest_intersecting_scene(tmp_path):
    """Mixed coverage is only as good as its worst scene."""
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(
            name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
        ),
    )
    info = download_naip_imagery(
        bundle, zoom=17, workers=1, session=MixedGsdSession(), max_tiles=10
    )
    assert info["source_gsd_m_observed"] == [0.3, 0.6]
    assert info["native_gsd_m"] == 0.6


def test_native_gsd_is_null_when_scene_names_are_unavailable(tmp_path):
    """Absent evidence must not be recorded as the service grid."""
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(
            name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
        ),
    )
    info = download_naip_imagery(
        bundle, zoom=17, workers=1, session=UnnamedSceneSession(), max_tiles=10
    )
    assert info["native_gsd_m"] is None
    assert info["service_gsd_m"] == 0.3


def test_derived_zoom_stops_before_upsampling():
    from worldkit.imagery import tiles as tile_math

    lat = 35.1275
    z = tile_math.zoom_for_resolution(lat, 0.6)
    assert tile_math.meters_per_pixel(lat, z) <= 0.6
    assert tile_math.meters_per_pixel(lat, z - 1) > 0.6
    assert z == 18


def test_upsampling_zoom_is_warned(tmp_path, caplog):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(
            name="California City", bbox=BBox(-117.968, 35.122, -117.967, 35.123)
        ),
    )
    with caplog.at_level("WARNING"):
        download_naip_imagery(
            bundle, zoom=19, workers=1, session=FakeSession(), max_tiles=64
        )
    messages = [record.getMessage() for record in caplog.records]
    assert any("upsamples the source 2.5x" in message for message in messages)
    assert any("z18 is the closest honest zoom" in message for message in messages)
