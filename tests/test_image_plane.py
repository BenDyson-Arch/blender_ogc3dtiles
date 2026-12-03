"""image_plane: the pseudo URL, the pressing of the vertices, the footprints and From view."""
import math

import numpy as np
import pytest

from blender_ogc3dtiles import image_plane as ip
from blender_ogc3dtiles.tileset.traversal import build_ecef_to_enu_matrix, geodetic_to_ecef

ORIGIN = (48.8584, 2.2945, 35.0)


def _enu(P, origin=ORIGIN):
    M = np.asarray(build_ecef_to_enu_matrix(*origin))
    return P @ M[:3, :3].T + M[:3, 3]


def _ellipsoid_points(lat0, lon0, span_deg, n=7):
    pts = []
    for la in np.linspace(lat0 - span_deg, lat0 + span_deg, n):
        for lo in np.linspace(lon0 - span_deg, lon0 + span_deg, n):
            pts.append(geodetic_to_ecef(float(la), float(lo), 0.0))
    return np.asarray(pts)


# ── URL ──────────────────────────────────────────────────────────────────────
def test_url_round_trip_flat():
    u = ip.plane_url("FLAT", ORIGIN, 2.5, (2.2, 48.8, 2.4, 48.9))
    cfg = ip.parse_plane_url(u)
    assert cfg["shape"] == "FLAT"
    assert cfg["origin"] == pytest.approx(ORIGIN)
    assert cfg["height"] == pytest.approx(2.5)
    assert cfg["rect"] == pytest.approx((2.2, 48.8, 2.4, 48.9))


def test_curved_url_ignores_sideways_origin_moves():
    a = ip.plane_url("CURVED", (48.0, 2.0, 35.0), 0.0)
    b = ip.plane_url("CURVED", (10.0, 100.0, 35.0), 0.0)
    assert a == b
    assert ip.parse_plane_url(a)["height"] == pytest.approx(35.0)
    assert ip.plane_url("FLAT", (48.0, 2.0, 35.0), 0.0) != ip.plane_url("FLAT", (48.0, 2.1, 35.0), 0.0)


def test_no_rectangle_and_not_a_plane():
    assert ip.parse_plane_url(ip.plane_url("FLAT", ORIGIN, 0.0, (0, 0, 0, 0)))["rect"] is None
    assert ip.parse_plane_url("https://example.com/tileset.json") is None


# ── pressing ─────────────────────────────────────────────────────────────────
def test_flat_points_land_on_the_ground_and_keep_x_y():
    P = _ellipsoid_points(ORIGIN[0], ORIGIN[1], 0.05)       # about 11 km across
    before = _enu(P)
    cfg = {"shape": "FLAT", "origin": ORIGIN, "height": 0.0}
    after = _enu(ip.press_ecef(P, cfg))
    assert np.allclose(after[:, 2], 0.0, atol=1e-6)
    assert np.allclose(after[:, :2], before[:, :2], atol=1e-6)
    assert before[:, 2].min() < -36.0                       # they were below: the origin is 35 m up, plus curvature


def test_flat_height_offset():
    P = _ellipsoid_points(ORIGIN[0], ORIGIN[1], 0.01)
    after = _enu(ip.press_ecef(P, {"shape": "FLAT", "origin": ORIGIN, "height": 12.0}))
    assert np.allclose(after[:, 2], 12.0, atol=1e-6)


def test_curved_meets_flat_at_the_origin():
    lat, lon, h0 = ORIGIN
    P = np.asarray([geodetic_to_ecef(lat, lon, 0.0)])
    curved = ip.press_ecef(P, ip.parse_plane_url(ip.plane_url("CURVED", ORIGIN, 3.0)))
    flat = ip.press_ecef(P, ip.parse_plane_url(ip.plane_url("FLAT", ORIGIN, 3.0)))
    assert np.allclose(curved, flat, atol=1e-6)
    assert np.allclose(_enu(curved), [[0.0, 0.0, 3.0]], atol=1e-6)


def test_press_payload_keeps_the_tile_frame_and_recentres():
    lat, lon, _h = ORIGIN
    # a tile frame: ENU at a point 3 km away, rotated, as cesium-native's tile transforms are
    H = np.asarray(build_ecef_to_enu_matrix(lat + 0.03, lon, 0.0))
    H = np.linalg.inv(H)
    P = _ellipsoid_points(lat + 0.03, lon, 0.01, 5)
    Hinv = np.linalg.inv(H)
    local = P @ Hinv[:3, :3].T + Hinv[:3, 3]
    off = local.mean(axis=0)
    payload = {"verts": (local - off).astype(np.float32), "offset": list(off),
               "normals": np.tile(np.float32([0, 0, 1]), (len(P), 1))}
    cfg = {"shape": "FLAT", "origin": ORIGIN, "height": 0.0}
    ip.press_payload(payload, H, cfg)
    back = (payload["verts"].astype(np.float64) + payload["offset"]) @ H[:3, :3].T + H[:3, 3]
    assert np.allclose(_enu(back)[:, 2], 0.0, atol=0.01)            # float32 vertices: centimetres
    assert np.abs(payload["verts"]).max() < 2000.0
    up = H[:3, :3] @ payload["normals"][0]
    assert np.allclose(up, ip.enu_basis(lat, lon)[2], atol=1e-6)


# ── footprints ───────────────────────────────────────────────────────────────
def test_union_drops_contained_and_empty_rectangles():
    big = (2.0, 48.0, 3.0, 49.0)
    inside = (2.2, 48.2, 2.4, 48.4)
    apart = (10.0, 40.0, 11.0, 41.0)
    out = ip.footprint_union([inside, big, (5, 5, 5, 6), apart, big])
    assert sorted(out) == sorted([big, apart])


def test_union_keeps_overlapping_rectangles_both():
    a, b = (0.0, 0.0, 2.0, 2.0), (1.0, 1.0, 3.0, 3.0)
    assert sorted(ip.footprint_union([a, b])) == [a, b]


def test_union_splits_the_antimeridian():
    out = ip.footprint_union([(179.0, -1.0, -179.0, 1.0)])
    assert sorted(out) == [(-180.0, -1.0, -179.0, 1.0), (179.0, -1.0, 180.0, 1.0)]


def test_polygons_are_closed_outlines_in_radians():
    loops = ip.footprint_polygons([(2.0, 48.0, 3.0, 49.0)])
    assert len(loops) == 1 and len(loops[0]) == 8
    lon = [p[0] for p in loops[0]]
    lat = [p[1] for p in loops[0]]
    assert min(lon) == pytest.approx(math.radians(2.0)) and max(lat) == pytest.approx(math.radians(49.0))


def test_overlay_footprints():
    rect = (2.0, 48.0, 3.0, 49.0)
    world = (-180.0, -85.05, 180.0, 85.05)
    ovs = [("a", "URL"), ("b", "TMS"), ("c", "GEOJSON"), ("d", "WMTS")]
    got = ip.overlay_footprints(ovs, rect, {"b": (5.0, 45.0, 6.0, 46.0), "c": (7.0, 43.0, 7.5, 43.5), "d": world})
    assert got == [rect, (5.0, 45.0, 6.0, 46.0), (7.0, 43.0, 7.5, 43.5), rect]
    # a URL template without an area covers the world: the plane is not limited
    assert ip.overlay_footprints([("a", "URL")], None) is None
    assert ip.overlay_footprints([("b", "TMS")], None, {"b": (5.0, 45.0, 6.0, 46.0)}) == [(5.0, 45.0, 6.0, 46.0)]


def test_tms_bbox_degrees_and_metres():
    deg = b"""<TileMap version="1.0.0"><SRS>EPSG:4326</SRS>
      <BoundingBox minx="-5.5" miny="41.0" maxx="10.0" maxy="51.5"/></TileMap>"""
    assert ip.tms_bbox(deg) == (-5.5, 41.0, 10.0, 51.5)
    merc = b"""<TileMap><SRS>EPSG:3857</SRS>
      <BoundingBox minx="0" miny="0" maxx="1113194.9079" maxy="1118889.9748"/></TileMap>"""
    w, s, e, n = ip.tms_bbox(merc)
    assert (w, s) == pytest.approx((0.0, 0.0), abs=1e-9)
    assert (e, n) == pytest.approx((10.0, 10.0), abs=1e-4)
    assert ip.tms_bbox(b"<TileMap/>") is None
    assert ip.tms_resource_url("https://a.b/tiles/") == "https://a.b/tiles/tilemapresource.xml"


def test_geojson_bbox():
    doc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[2, 48], [3, 48], [3, 49], [2, 48]]]}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [4.5, 47.0, 120.0]}}]}
    assert ip.geojson_bbox(doc) == (2.0, 47.0, 4.5, 49.0)
    assert ip.geojson_bbox(b"not json") is None


def test_wmts_layer_bbox():
    xml = b"""<Capabilities><Contents>
      <Layer><ows:Title>a</ows:Title><ows:WGS84BoundingBox><ows:LowerCorner>-1 40</ows:LowerCorner>
      <ows:UpperCorner>1 42</ows:UpperCorner></ows:WGS84BoundingBox><ows:Identifier>OTHER</ows:Identifier></Layer>
      <Layer><ows:WGS84BoundingBox crs="urn:ogc:def:crs:OGC:2:84"><ows:LowerCorner>-5.2 41.3</ows:LowerCorner>
      <ows:UpperCorner>9.6 51.1</ows:UpperCorner></ows:WGS84BoundingBox><ows:Identifier>ORTHO</ows:Identifier></Layer>
    </Contents></Capabilities>"""
    assert ip.wmts_layer_bbox(xml, "ORTHO") == (-5.2, 41.3, 9.6, 51.1)
    assert ip.wmts_layer_bbox(xml, "MISSING") is None


# ── From view ────────────────────────────────────────────────────────────────
def test_ground_hits_looking_down_and_at_the_horizon():
    hits = ip.ground_hits((0, 0, 100), [(1, 0, -1), (0, 1, 0.2)], max_dist=1000.0)
    assert hits[0] == pytest.approx((100.0, 0.0))
    assert hits[1] == pytest.approx((0.0, 1000.0))       # above the horizon: stops at max_dist


def test_rect_of_points_across_the_antimeridian():
    assert ip.rect_of_points([(179.5, 1.0), (-179.5, -1.0)]) == pytest.approx((179.5, -1.0, -179.5, 1.0))
    assert ip.rect_of_points([(2.0, 48.0), (2.5, 48.5)]) == (2.0, 48.0, 2.5, 48.5)


# ── Area shown only when an overlay needs it; Height as the root's Z ─────────
def test_needs_area_for_kinds_without_extent():
    for kind in ("URL", "ION", "BING", "GOOGLE", "WMS", "DEBUG"):
        assert ip.needs_area([("a", kind)])
    assert not ip.needs_area([])
    assert not ip.needs_area([("a", "TMS"), ("b", "WMTS"), ("c", "GEOJSON")])


def test_needs_area_when_an_extent_is_unknown_or_the_world():
    ovs = [("a", "TMS"), ("b", "GEOJSON")]
    assert not ip.needs_area(ovs, {"a": (2.0, 48.0, 3.0, 49.0)})          # b not looked up yet: counts as found
    assert ip.needs_area(ovs, {"a": None})                                 # the server did not say
    assert ip.needs_area(ovs, {"b": (-180.0, -85.0, 180.0, 85.0)})         # the whole world says nothing
    assert ip.needs_area([("a", "TMS"), ("u", "URL")], {"a": (2.0, 48.0, 3.0, 49.0)})


def test_height_is_not_in_the_entry_url():
    # the entry's URL is built with height 0 (ui.plane.entry_url): only shape, origin and area restart the plane
    a = ip.plane_url("FLAT", ORIGIN, 0.0, (2.2, 48.8, 2.4, 48.9))
    assert ip.parse_plane_url(a)["height"] == 0.0
    assert "z=" not in a
    assert ip.height_driver_path(3) == "ogc3dtiles.tilesets[3].plane_height"
