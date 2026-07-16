from worldkit.cli import _default_zoom


def test_provider_specific_default_zooms():
    assert _default_zoom("naip", None) == 19
    assert _default_zoom("auto", None) is None
    assert _default_zoom("noaa", None) is None
    assert _default_zoom("naip", 20) == 20
