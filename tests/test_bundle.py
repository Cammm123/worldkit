import pytest

from worldkit.area import AreaOfInterest, BBox
from worldkit.bundle import WorldBundle


def test_new_manifest_uses_2d_schema(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )
    assert bundle.manifest["schema_version"] == 2


def test_existing_imagery_target_is_rejected(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )
    (bundle.root / "imagery2d").mkdir()

    with pytest.raises(RuntimeError, match="choose a new --out"):
        bundle.ensure_fresh_imagery_target()


def test_unrecorded_files_from_interrupted_build_are_rejected(tmp_path):
    root = tmp_path / "bundle"
    first = WorldBundle.create(
        root,
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )
    (first.root / "osm").mkdir()

    resumed = WorldBundle.create(
        root,
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )
    with pytest.raises(RuntimeError, match="earlier"):
        resumed.ensure_fresh_imagery_target()


def test_prior_non_osm_attribution_is_rejected(tmp_path):
    bundle = WorldBundle.create(
        tmp_path / "bundle",
        AreaOfInterest(name="Testville", bbox=BBox(-122.43, 37.77, -122.42, 37.78)),
    )
    bundle.manifest["attribution"].append("Aerial imagery: prior provider")

    with pytest.raises(RuntimeError, match="cannot mix sources"):
        bundle.ensure_fresh_imagery_target()
