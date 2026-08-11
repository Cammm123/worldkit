import pytest

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery import pipeline
from worldkit.imagery.noaa import NoaaImageryUnavailable


def _bundle(tmp_path):
    return WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )


def _provider(bundle, provider_id, provider, zoom):
    info = {
        "provider_id": provider_id,
        "provider": provider,
        "zoom": zoom,
        "tiles": 1,
        "bytes": 100,
        "meters_per_pixel": 0.25,
        "extension": "png",
    }
    bundle.add_layer("imagery2d", info, f"Aerial imagery: {provider}")
    return info


def test_auto_selects_noaa_without_calling_naip(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path)
    calls = []

    def noaa(bundle, **kwargs):
        calls.append(("noaa", kwargs["zoom"]))
        return _provider(bundle, "noaa-digital-coast", "NOAA Digital Coast", 19)

    def naip(bundle, **kwargs):
        calls.append(("naip", kwargs["zoom"]))
        return _provider(bundle, "usda-naip", "USDA NAIP", kwargs["zoom"])

    monkeypatch.setattr(pipeline, "download_noaa_imagery", noaa)
    monkeypatch.setattr(pipeline, "download_naip_imagery", naip)

    info = pipeline.fetch_imagery(bundle)

    assert calls == [("noaa", None)]
    assert info["selected_source"] == "noaa"
    assert info["fallback_used"] is False
    assert info["actual_provider"] == "NOAA Digital Coast"


def test_auto_falls_back_whole_aoi_to_naip_with_provenance(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path)
    calls = []

    def unavailable(bundle, **kwargs):
        calls.append("noaa")
        raise NoaaImageryUnavailable("no complete natural-color coverage")

    def naip(bundle, **kwargs):
        calls.append(("naip", kwargs["zoom"]))
        return _provider(bundle, "usda-naip", "USDA NAIP", kwargs["zoom"])

    monkeypatch.setattr(pipeline, "download_noaa_imagery", unavailable)
    monkeypatch.setattr(pipeline, "download_naip_imagery", naip)

    info = pipeline.fetch_imagery(bundle)

    # No zoom was requested, so the pipeline must defer to NAIP's own
    # GSD-derived choice rather than pinning a level that may upsample.
    assert calls == ["noaa", ("naip", None)]
    assert info["selected_source"] == "naip"
    assert info["fallback_used"] is True
    assert info["fallback_from"] == "NOAA Digital Coast"
    assert "natural-color coverage" in info["fallback_reason"]
    assert bundle.manifest["layers"]["imagery2d"] == info


def test_forced_noaa_never_falls_back(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path)

    def unavailable(bundle, **kwargs):
        raise NoaaImageryUnavailable("outside NOAA coverage")

    monkeypatch.setattr(pipeline, "download_noaa_imagery", unavailable)
    monkeypatch.setattr(
        pipeline,
        "download_naip_imagery",
        lambda *args, **kwargs: pytest.fail("NAIP must not be called"),
    )

    with pytest.raises(NoaaImageryUnavailable, match="outside NOAA coverage"):
        pipeline.fetch_imagery(bundle, source="noaa")


def test_forced_naip_skips_noaa_and_honors_zoom(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path)
    monkeypatch.setattr(
        pipeline,
        "download_noaa_imagery",
        lambda *args, **kwargs: pytest.fail("NOAA must not be called"),
    )
    monkeypatch.setattr(
        pipeline,
        "download_naip_imagery",
        lambda bundle, **kwargs: _provider(
            bundle, "usda-naip", "USDA NAIP", kwargs["zoom"]
        ),
    )

    info = pipeline.fetch_imagery(bundle, source="naip", zoom=19)

    assert info["zoom"] == 19
    assert info["requested_source"] == "naip"
    assert info["fallback_used"] is False


def test_auto_refuses_fallback_if_failed_noaa_left_installed_tiles(
    tmp_path, monkeypatch
):
    bundle = _bundle(tmp_path)

    def unsafe_failure(bundle, **kwargs):
        (bundle.root / "imagery2d").mkdir()
        raise NoaaImageryUnavailable("render failed")

    monkeypatch.setattr(pipeline, "download_noaa_imagery", unsafe_failure)
    monkeypatch.setattr(
        pipeline,
        "download_naip_imagery",
        lambda *args, **kwargs: pytest.fail("unsafe fallback must not run"),
    )

    with pytest.raises(RuntimeError, match="source mixing"):
        pipeline.fetch_imagery(bundle)
