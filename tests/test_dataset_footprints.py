"""Footprints of an aggregate's datasets: parsed from extras.footprint, densified, placed in the Empty's frame."""
import math

import numpy as np

from blender_ogc3dtiles import dataset_footprints as fp
from blender_ogc3dtiles.tileset import feature_meta as fm
from blender_ogc3dtiles.tileset.native_backend import enu_from_ecef_matrix
from blender_ogc3dtiles.tileset.traversal import ecef_to_geodetic, geodetic_to_ecef

SQUARE = {"type": "Polygon", "coordinates": [[[2.30, 48.80], [2.40, 48.80], [2.40, 48.90], [2.30, 48.90],
                                              [2.30, 48.80]]]}


def _aggregate():
    rad = math.radians
    return {"asset": {"version": "1.1"}, "root": {"boundingVolume": {"sphere": [0, 0, 0, 7e6]}, "children": [
        {"boundingVolume": {"region": [rad(2.3), rad(48.8), rad(2.4), rad(48.9), 30, 90]},
         "content": {"uri": "paris/tileset.json"}, "extras": {"footprint": SQUARE, "heights": [30.0, 90.0]}},
        {"boundingVolume": {"sphere": [4.2e6, 1.7e5, 4.78e6, 300]}, "content": {"uri": "lyon/tileset.json"}},
        {"boundingVolume": {"sphere": [4.2e6, 1.7e5, 4.78e6, 300]}, "content": {"uri": "bad/tileset.json"},
         "extras": {"footprint": {"type": "Point", "coordinates": [1, 2]}, "heights": "high"}}]}}


def test_footprints_carried_through_the_dataset_list():
    m = fm.TilesetMetadata()
    m.note("https://x/aggregate/tileset.json", _aggregate(), asked_url="https://x/aggregate/tileset.json?set=s")
    rows = {r["url"].rsplit("/", 2)[-2]: r for r in m.datasets_of("https://x/aggregate/tileset.json?set=s")}
    assert rows["paris"]["footprint"] == (((2.3, 48.8), (2.4, 48.8), (2.4, 48.9), (2.3, 48.9)),)
    assert rows["paris"]["heights"] == (30.0, 90.0)
    assert rows["lyon"]["footprint"] is None and rows["lyon"]["heights"] is None   # a sphere only: its dot alone
    assert rows["bad"]["footprint"] is None and rows["bad"]["heights"] is None
    # by the dataset's URL however its query is spelled (cesium-native appends the parent's)
    rings, heights = m.footprint_of("https://x/aggregate/paris/tileset.json?set=s")
    assert len(rings[0]) == 4 and heights == (30.0, 90.0)
    assert m.footprint_of("https://x/aggregate/lyon/tileset.json") is None
    m.clear()
    assert m.footprint_of("https://x/aggregate/paris/tileset.json") is None


def test_parse_footprint_shapes():
    multi = {"type": "MultiPolygon", "coordinates": [SQUARE["coordinates"],
                                                     [[[0, 0], [1, 0], [1, 1]], [[0.2, 0.2], [0.3, 0.2], [0.3, 0.3]]]]}
    assert len(fm.parse_footprint(multi)) == 3                    # holes are outlines too
    assert fm.parse_footprint({"type": "Polygon", "coordinates": [[[0, 0], [1, 1]]]}) is None
    assert fm.parse_footprint({"type": "Polygon", "coordinates": [[[0, 95], [1, 95], [1, 96]]]}) is None
    assert fm.parse_footprint({"type": "Polygon", "coordinates": [[["a", 0], [1, 0], [1, 1]]]}) is None
    assert fm.parse_footprint(None) is None and fm.parse_heights([1]) is None


def test_densify_cuts_long_edges_and_closes_the_ring():
    ring = [(0.0, 0.0), (1.0, 0.0), (1.0, 0.01)]
    segs, per_ring = fp.densify_segments([ring], max_step_deg=0.1)
    assert np.allclose(segs[1:, 0], segs[:-1, 1])                 # a chain
    assert np.allclose(segs[0, 0], ring[0]) and np.allclose(segs[-1, 1], ring[0])     # closed
    assert np.hypot(*(segs[:, 1] - segs[:, 0]).T).max() <= 0.1 + 1e-9
    assert len(segs) == per_ring[0] == 10 + 1 + math.ceil(math.hypot(1.0, 0.01) / 0.1)
    # across the antimeridian: the short way
    segs, _n = fp.densify_segments([[(179.9, 0.0), (-179.9, 0.0), (-179.9, 0.1)]], max_step_deg=0.05)
    assert np.abs(segs[:, 1, 0] - segs[:, 0, 0]).max() < 0.06
    # several rings at once, each closed on itself
    segs, per_ring = fp.densify_segments([ring, [(5, 5), (6, 5), (6, 6), (5, 6)]], max_step_deg=0.5)
    assert per_ring.tolist() == [2 + 1 + 3, 2 + 2 + 2 + 2] and len(segs) == per_ring.sum()
    assert np.allclose(segs[per_ring[0] - 1, 1], ring[0]) and np.allclose(segs[-1, 1], (5, 5))


def test_footprints_ecef_counts_per_dataset():
    sq = fm.parse_footprint(SQUARE)
    ecef, counts = fp.footprints_ecef([(sq, (30.0, 90.0)), (None, None), (sq + sq, None)])
    assert counts[1] == 0 and counts[2] == 2 * counts[0] and len(ecef) == counts.sum()
    hs = [ecef_to_geodetic(*p)[2] for p in ecef[:, 0]]
    assert np.allclose(hs[:counts[0]], 30.0, atol=1e-3) and np.allclose(hs[counts[0]:], 0.0, atol=1e-3)


def test_ecef_matches_traversal():
    p = fp.lonlat_to_ecef([(2.35, 48.85)], 35.0)[0]
    assert np.allclose(p, geodetic_to_ecef(48.85, 2.35, 35.0), atol=1e-6)
    lat, lon, h = fp.ecef_to_lla(*p)
    assert np.allclose((lat, lon, h), ecef_to_geodetic(*p), atol=1e-9)
    assert np.allclose(fp.enu_from_ecef(48.85, 2.35, 35.0), enu_from_ecef_matrix(48.85, 2.35, 35.0))


def test_local_segments_on_the_ellipsoid_in_the_empty_frame():
    rings = fm.parse_footprint(SQUARE)
    centre = geodetic_to_ecef(48.85, 2.35, 60.0)
    segs = fp.local_segments(rings, (30.0, 90.0), centre)
    assert segs.shape[1:] == (2, 3)
    assert np.allclose(segs[1:, 0], segs[:-1, 1])                 # a chain
    assert np.allclose(segs[0, 0], segs[-1, 1])                   # closed
    # every vertex at the lowest height: back to ECEF through the Empty's frame
    E = fp.enu_from_ecef(*ecef_to_geodetic(*centre))
    pts = segs[:, 0] @ np.linalg.inv(E)[:3, :3].T + np.linalg.inv(E)[:3, 3]
    hs = [ecef_to_geodetic(*p)[2] for p in pts]
    assert np.allclose(hs, 30.0, atol=1e-3)
    # the curve is followed: the middle of a 7 km edge is a point of the outline, on the ground too
    assert len(segs) > 4
    # the square is about 7.3 km east-west and 11.1 km north-south around the centre
    assert 7000 < np.ptp(segs[:, 0, 0]) < 7700 and 11000 < np.ptp(segs[:, 0, 1]) < 11300
    # no heights: on the ellipsoid
    segs0 = fp.local_segments(rings, None, centre)
    assert np.allclose(segs0[:, 0, 2] - segs[:, 0, 2], -30.0, atol=0.5)
    # not georeferenced: nothing to draw
    assert fp.local_segments(rings, None, (10.0, 0.0, 0.0)) is None


def test_long_edge_follows_the_curve():
    # a 10-degree edge: the chord's middle would be 95 km under the ground
    rings = (((0.0, 0.0), (10.0, 0.0), (10.0, 1.0)),)
    centre = geodetic_to_ecef(0.3, 5.0, 0.0)
    segs = fp.local_segments(rings, None, centre)
    E = fp.enu_from_ecef(*ecef_to_geodetic(*centre))
    Ei = np.linalg.inv(E)
    mids = (segs[:, 0] + segs[:, 1]) / 2.0
    hs = [ecef_to_geodetic(*(Ei[:3, :3] @ m + Ei[:3, 3]))[2] for m in mids]
    assert min(hs) > -2.0                                         # each chord sags under a metre or so


def test_quad_arrays():
    segs = np.array([[[0, 0, 0], [1, 0, 0]], [[1, 0, 0], [1, 1, 0]]], dtype=np.float64)
    pos, other, side, idx = fp.quad_arrays(segs)
    assert pos.shape == (8, 3) and other.shape == (8, 3) and side.shape == (8, 2) and idx.shape == (4, 3)
    assert np.allclose(pos[:4], [[0, 0, 0], [0, 0, 0], [1, 0, 0], [1, 0, 0]])
    assert np.allclose(other[:4], [[1, 0, 0], [1, 0, 0], [0, 0, 0], [0, 0, 0]])
    # the same side of the line keeps its sign at both ends: the quad is no bow tie
    assert side[:4].tolist() == [[-1, 0], [1, 0], [1, 1], [-1, 1]] and idx.max() == 7
    assert idx[0].tolist() == [0, 1, 2] and idx[1].tolist() == [0, 2, 3]


def test_drape_height_ignores_padded_heights():
    import sys
    import types
    sys.modules.setdefault("bpy", types.ModuleType("bpy"))
    from blender_ogc3dtiles import dataset_footprints as fp
    assert fp.drape_height((152.0, 600.0)) == 152.0
    assert fp.drape_height((-20961.7, 22437.4)) == 0.0     # Lyon 2023's root region
    assert fp.drape_height(None) == 0.0
