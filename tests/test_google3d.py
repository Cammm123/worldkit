import json

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle
from worldkit.imagery.google3d import _max_age, provision_3d_streaming


def test_max_age_parsing():
    assert _max_age("public, max-age=86400, stale-while-revalidate=3600") == 86400
    assert _max_age("no-store") == 0
    assert _max_age("no-cache, max-age=100") == 0
    assert _max_age("public") == 0
    assert _max_age(None) > 0  # sane default when header absent


def test_provision_writes_streaming_config(tmp_path):
    aoi = AreaOfInterest(name="Testville", bbox=BBox(-118.0, 35.0, -117.9, 35.1))
    bundle = WorldBundle.create(tmp_path / "b", aoi)
    info = provision_3d_streaming(bundle, api_key=None, validate=False)

    config = json.loads((bundle.root / "imagery3d" / "streaming.json").read_text())
    assert config["streaming_only"] is True
    assert config["root_url"].startswith("https://tile.googleapis.com")
    viewer = (bundle.root / "imagery3d" / "view3d.html").read_text()
    assert "showCreditsOnScreen: true" in viewer
    assert "-118.0" in viewer and "35.1" in viewer  # camera targets the bbox
    assert info["key_validated"] is False
    assert bundle.manifest["layers"]["imagery3d"]["type"] == "streaming"
    # no tile content may land in the bundle
    assert not list((bundle.root / "imagery3d").glob("*.glb"))
