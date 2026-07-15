import math

import pytest

from worldkit.area import AreaOfInterest, BBox


def test_bbox_validates():
    with pytest.raises(ValueError):
        BBox(1, 1, 1, 1)
    with pytest.raises(ValueError):
        BBox(-1, 2, 1, -2)


def test_from_center_radius_extent():
    bbox = BBox.from_center_radius(35.0, -118.0, 1000)
    assert bbox.contains(35.0, -118.0)
    assert math.isclose(bbox.height_m, 2000, rel_tol=0.01)
    assert math.isclose(bbox.width_m, 2000, rel_tol=0.01)


def test_intersects_and_contains():
    a = BBox(0, 0, 2, 2)
    assert a.intersects(BBox(1, 1, 3, 3))
    assert not a.intersects(BBox(2.1, 0, 3, 2))
    assert a.contains(1, 1) and not a.contains(3, 1)


def test_aoi_default_origin_is_center():
    aoi = AreaOfInterest(name="x", bbox=BBox(0, 0, 2, 4))
    assert aoi.origin == (2, 1)
