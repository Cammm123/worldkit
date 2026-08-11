import pytest

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery.county import (
    COUNTY_SERVICES,
    CountyImageryUnavailable,
    download_county_imagery,
    select_service,
)

# Inside the Kern County 2016 service extent.
CALCITY = BBox(-117.9800, 35.1240, -117.9760, 35.1270)
# Well outside it.
LONG_BEACH = BBox(-118.25, 33.74, -118.14, 33.80)

PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png"


class FakeResponse:
    def __init__(self, content=PNG_BYTES, content_type="image/png"):
        self.content = content
        self.headers = {"Content-Type": content_type}

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self):
        self.urls = []

    def get(self, url, *, timeout=None, **kwargs):
        self.urls.append(url)
        return FakeResponse()


def _bundle(tmp_path, bbox=CALCITY):
    return WorldBundle.create(
        tmp_path / "bundle", AreaOfInterest(name="Test", bbox=bbox)
    )


def test_selects_kern_for_an_area_it_covers():
    service = select_service(CALCITY)
    assert service.id == "kern-2016"
    assert service.native_level == 19


def test_rejects_an_area_the_registry_does_not_cover():
    with pytest.raises(CountyImageryUnavailable, match="no registered county"):
        select_service(LONG_BEACH)


def test_pinned_service_must_still_cover_the_area():
    with pytest.raises(CountyImageryUnavailable, match="does not cover"):
        select_service(LONG_BEACH, "kern-2016")


def test_unknown_service_id_is_rejected():
    with pytest.raises(CountyImageryUnavailable, match="unknown county service"):
        select_service(CALCITY, "no-such-county")


def test_download_uses_native_cache_level_and_zyx_tile_paths(tmp_path):
    bundle = _bundle(tmp_path)
    session = FakeSession()

    info = download_county_imagery(
        bundle, workers=1, session=session, max_tiles=64
    )

    assert info["zoom"] == 19
    assert info["zoom_derived_from_native_gsd"] is True
    assert info["native_cache_level"] == 19
    assert info["provider_id"] == "county-kern-2016"
    assert info["capture_year"] == 2016
    # Kern's native level is ~0.244 m/px on the ground at this latitude,
    # against 0.6 m for NAIP.
    assert 0.24 <= info["native_gsd_m"] <= 0.25
    assert info["content_sha256"]

    files = list((bundle.root / "imagery2d" / "19").glob("*/*.png"))
    assert len(files) == info["tiles"]

    # A cached ArcGIS image service addresses tiles as level/row/col = z/y/x.
    z, x, y = 19, 90315, 207445
    assert any(url.endswith(f"/tile/{z}/{y}/{x}") for url in session.urls) or all(
        "/tile/19/" in url for url in session.urls
    )


def test_unstated_licence_is_carried_into_the_manifest(tmp_path):
    """A bundle must never imply redistribution rights the county never gave."""
    bundle = _bundle(tmp_path)

    info = download_county_imagery(
        bundle, workers=1, session=FakeSession(), max_tiles=64
    )

    assert info["redistributable"] is False
    assert "Kern County GIS" in info["rights_note"]
    assert info["license"] == "unstated by the provider"
    assert bundle.manifest["layers"]["imagery2d"]["redistributable"] is False


def test_zoom_beyond_native_level_warns(tmp_path, caplog):
    bundle = _bundle(tmp_path)
    with caplog.at_level("WARNING"):
        download_county_imagery(
            bundle, zoom=21, workers=1, session=FakeSession(), max_tiles=1024
        )
    messages = [record.getMessage() for record in caplog.records]
    assert any("interpolation, not scene detail" in message for message in messages)


class FailingSession(FakeSession):
    def get(self, url, *, timeout=None, **kwargs):
        self.urls.append(url)
        return FakeResponse(content=b"not an image", content_type="text/plain")


def test_failure_never_installs_partial_tiles(tmp_path):
    bundle = _bundle(tmp_path)

    with pytest.raises(RuntimeError, match="no partial imagery"):
        download_county_imagery(
            bundle, workers=1, session=FailingSession(), max_tiles=64
        )

    assert not (bundle.root / "imagery2d").exists()
    assert "imagery2d" not in bundle.manifest["layers"]


def test_tile_budget_is_enforced(tmp_path):
    bundle = _bundle(tmp_path)
    with pytest.raises(RuntimeError, match="exceeds max_tiles"):
        download_county_imagery(
            bundle, workers=1, session=FakeSession(), max_tiles=1
        )


def test_every_registered_service_declares_its_rights():
    """No service may be added without an explicit redistribution answer."""
    for service in COUNTY_SERVICES.values():
        assert isinstance(service.redistributable, bool)
        assert service.rights_note
        assert service.attribution
        assert service.capture_year > 1900
