from worldkit.area import BBox
from worldkit.osm import (
    _element_geometry,
    _element_to_feature,
    _relation_geometry,
    build_query,
    estimate_building_height_m,
)


def _way(coords, tags):
    return {
        "type": "way",
        "id": 1,
        "tags": tags,
        "geometry": [{"lat": lat, "lon": lon} for lon, lat in coords],
    }


def test_closed_building_way_is_polygon():
    ring = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
    geom = _element_geometry(_way(ring, {"building": "yes"}))
    assert geom["type"] == "Polygon"
    assert geom["coordinates"][0][0] == geom["coordinates"][0][-1]


def test_closed_highway_stays_linestring():
    ring = [[0, 0], [1, 0], [1, 1], [0, 0]]
    geom = _element_geometry(_way(ring, {"highway": "residential"}))
    assert geom["type"] == "LineString"


def test_relation_ring_stitching():
    # Square outer boundary split across two member ways, plus one hole.
    outer_a = [[0, 0], [4, 0], [4, 4]]
    outer_b = [[4, 4], [0, 4], [0, 0]]
    inner = [[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]

    def member(coords, role):
        return {
            "type": "way",
            "role": role,
            "geometry": [{"lat": lat, "lon": lon} for lon, lat in coords],
        }

    relation = {
        "type": "relation",
        "id": 9,
        "tags": {"building": "yes", "type": "multipolygon"},
        "members": [
            member(outer_a, "outer"),
            member(outer_b, "outer"),
            member(inner, "inner"),
        ],
    }
    geom = _relation_geometry(relation)
    assert geom["type"] == "Polygon"
    assert len(geom["coordinates"]) == 2  # outer ring + hole
    assert geom["coordinates"][0][0] == geom["coordinates"][0][-1]


def test_height_estimation():
    assert estimate_building_height_m({"height": "12.5"}) == 12.5
    assert estimate_building_height_m({"height": "12 m"}) == 12.0
    assert estimate_building_height_m({"height": "30 ft"}) == 9.14
    assert estimate_building_height_m({"building:levels": "3"}) == 9.0
    assert estimate_building_height_m({}) == 4.0  # single-storey default


def test_building_feature_gets_height_property():
    ring = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
    feature = _element_to_feature(
        _way(ring, {"building": "yes", "building:levels": "2"})
    )
    assert feature["properties"]["worldkit:height_m"] == 6.0


def test_build_query_mentions_all_bbox_edges():
    query = build_query(BBox(-118.0, 35.0, -117.9, 35.1))
    assert "35.0,-118.0,35.1,-117.9" in query
    assert query.startswith("[out:json]")
    assert "out geom" in query
