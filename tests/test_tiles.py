from worldkit.area import BBox
from worldkit.imagery import tiles


def test_lonlat_tile_roundtrip():
    z = 17
    x, y = tiles.lonlat_to_tile(-117.967083, 35.12255, z)
    bbox = tiles.tile_to_bbox(x, y, z)
    assert bbox.contains(35.12255, -117.967083)


def test_tiles_for_bbox_counts():
    bbox = BBox.from_center_radius(35.12255, -117.967083, 1000)
    listed = list(tiles.tiles_for_bbox(bbox, 15))
    assert len(listed) == tiles.count_tiles(bbox, 15)
    assert all(z == 15 for z, _, _ in listed)


def test_quadkey_known_value():
    # Bing documentation example: tile (3, 5) at level 3 -> "213"
    assert tiles.quadkey(3, 5, 3) == "213"


def test_zoom_for_resolution_monotonic():
    coarse = tiles.zoom_for_resolution(35.0, 10.0)
    fine = tiles.zoom_for_resolution(35.0, 0.5)
    assert fine > coarse
    assert tiles.meters_per_pixel(35.0, fine) <= 0.5
