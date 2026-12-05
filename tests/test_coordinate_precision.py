"""Coordinate precision: every way a tile's place reaches Blender keeps metres of ECEF in float64 until they are taken
off, and only small numbers become float32 (see "Coordinate precision" in docs/dev/gltf-to-blender)."""
import json
import struct
from types import SimpleNamespace as NS

import numpy as np
import pytest

from blender_ogc3dtiles.tileset import native_backend as nb
from blender_ogc3dtiles.tileset import native_mesh as nm

YUP = nm._YUP_TO_ZUP3
GOOGLE_T = (4_642_640.3, 1_028_772.6, -4_236_011.9)        # a Google Photorealistic node translation (Rome), glTF space
ROME = (41.89861, 12.47694, 68.0)


def _rot(seed):
    return np.linalg.qr(np.random.default_rng(seed).standard_normal((3, 3)))[0]


def _quat(R):
    """(x, y, z, w) of a rotation matrix with a positive determinant."""
    w = np.sqrt(max(0.0, 1 + R[0, 0] + R[1, 1] + R[2, 2])) / 2
    return [(R[2, 1] - R[1, 2]) / (4 * w), (R[0, 2] - R[2, 0]) / (4 * w), (R[1, 0] - R[0, 1]) / (4 * w), w]


def _node(matrix=None, t=None, r=None, s=None, mesh=None, children=()):
    return NS(matrix=matrix, translation=t, rotation=r, scale=s, mesh=mesh, children=list(children))


def _payload_error(pos, T):
    """Largest distance (m) between where a vertex lands (float32 centred vertices plus the float64 offset) and where
    it is, worked out in float64."""
    exact = (pos.astype(np.float64) @ T[:3, :3].T + T[:3, 3]) @ YUP.T
    p = nm.finalize_payload({"verts": nm.zup_positions(pos, T), "faces": np.zeros((0, 3), np.int32), "points": True,
                             "materials": []})
    assert p["verts"].dtype == np.float32
    return np.abs(p["verts"].astype(np.float64) + p["offset"] - exact).max()


def test_nested_nodes_matrix_and_trs_compose_in_float64():
    """A root node with a column-major ``matrix`` (rotation and an Earth-sized translation), a child with TRS
    (rotation, scale, translation) and a grandchild with a translation only: the chain is composed in float64, and
    the vertices land within a hundredth of a millimetre."""
    R0, R1 = _rot(1), _rot(2)
    if np.linalg.det(R1) < 0:
        R1 = -R1
    M0 = np.eye(4)
    M0[:3, :3], M0[:3, 3] = R0, GOOGLE_T
    nodes = [_node(matrix=list(M0.T.reshape(-1)), children=[1]),
             _node(t=[12.5, -3.25, 870.0], r=_quat(R1), s=[1.5, 1.5, 1.5], children=[2]),
             _node(t=[0.125, 7.0, -2.5], mesh=0)]
    model = NS(nodes=nodes, meshes=[NS(primitives=["prim"])], scenes=[NS(nodes=[0])], scene=0)
    [(prim, T)] = list(nm._iter_primitives(model))
    M1 = np.eye(4)
    M1[:3, :3], M1[:3, 3] = R1 * 1.5, (12.5, -3.25, 870.0)
    M2 = np.eye(4)
    M2[:3, 3] = (0.125, 7.0, -2.5)
    assert prim == "prim" and T.dtype == np.float64
    assert np.allclose(T, M0 @ M1 @ M2, rtol=0, atol=1e-8)
    pos = ((np.random.default_rng(3).random((3000, 3), dtype=np.float32) - 0.5) * 300).astype(np.float32)
    assert _payload_error(pos, T) < 2e-5


def test_quantized_positions_under_a_large_node_offset():
    """KHR_mesh_quantization: 16-bit integers (read as float32, which holds them exactly) that the node's matrix
    scales by 1/100 and moves by 4,600 km; and normalized ones (-1 to 1, float32) scaled by 300 m."""
    rng = np.random.default_rng(5)
    T = np.eye(4)
    T[:3, :3] = _rot(6) * 0.01
    T[:3, 3] = GOOGLE_T
    q = rng.integers(-32768, 32768, (5000, 3)).astype(np.float32)
    assert _payload_error(q, T) < 2e-5
    T[:3, :3] = _rot(7) * 300.0
    n = (rng.integers(-32767, 32768, (5000, 3)) / 32767.0).astype(np.float32)
    assert _payload_error(n, T) < 2e-5


def test_tile_matrix_through_the_scene_frame_keeps_vertices_in_place():
    """The holder in ECEF (tile transform, RTC centre of 6,370 km, the centroid taken off) times the scene's ENU frame
    is worked out in float64; what Blender keeps (the matrix in float32, the vertices in float32) puts a vertex of a
    tile near the origin within a tenth of a millimetre of its place."""
    enu = nb.enu_from_ecef_matrix(*ROME)
    ecef_of_origin = np.linalg.inv(enu)[:3, 3]
    T_tile = np.eye(4)
    rtc = list(ecef_of_origin + (35.0, -80.0, 20.0))            # a b3dm RTC_CENTER 90 m from the origin
    pos = ((np.random.default_rng(8).random((2000, 3), dtype=np.float32) - 0.5) * 120).astype(np.float32)
    payload = nm.finalize_payload({"verts": nm.zup_positions(pos, np.eye(4)), "faces": np.zeros((0, 3), np.int32),
                                   "points": True, "materials": []})
    nm.tile_matrices(payload, nb.tile_ecef_matrix(T_tile, rtc, 1))
    M = enu @ payload["tile_ecef"]
    exact = (enu @ nb.tile_ecef_matrix(T_tile, rtc, 1) @ np.c_[pos.astype(np.float64) @ YUP.T, np.ones(len(pos))].T).T
    M32 = M.astype(np.float32)
    V = payload["verts"]
    world32 = (V @ M32[:3, :3].T + M32[:3, 3]).astype(np.float32)          # as Blender works it out, in float32
    assert np.abs(world32 - exact[:, :3]).max() < 1e-4


@pytest.mark.parametrize("km, bound", [(1, 3.1e-5), (10, 4.9e-4), (100, 3.9e-3), (1000, 3.2e-2)])
def test_blender_float32_matrix_far_from_the_origin(km, bound):
    """An object matrix is float32. A tile ``km`` from the scene origin: its translation is kept to half of float32's
    spacing there (1 km: 0.03 mm, 10 km: 0.5 mm, 100 km: 3.9 mm, 1,000 km: 3.1 cm), one shift for the whole tile.
    Drawing it (the GPU, Cycles) takes each vertex to world space in float32 as well: each vertex is then off by up to
    that much again, on its own."""
    rng = np.random.default_rng(km)
    d = rng.standard_normal(3)
    t = d / np.linalg.norm(d) * km * 1000.0
    M = np.eye(4)
    M[:3, :3], M[:3, 3] = _rot(km), t
    M32 = M.astype(np.float32)
    shift = M32[:3, 3].astype(np.float64) - t
    assert np.abs(shift).max() <= bound
    V = ((rng.random((2000, 3)) - 0.5) * 100).astype(np.float32)
    exact = V.astype(np.float64) @ M[:3, :3].T + t
    world32 = V @ M32[:3, :3].T + M32[:3, 3]
    err = world32.astype(np.float64) - exact
    assert np.abs(err).max() <= 2 * bound + 1e-5
    if km >= 100:
        assert np.abs(err - shift).max() > 0           # not one shift any more: each vertex on its own


def _glb(doc):
    js = json.dumps(doc).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def _doc(glb):
    n = struct.unpack_from("<I", glb, 12)[0]
    return json.loads(glb[20:20 + n])


def _node_mat(n):
    if "matrix" in n:
        return np.array(n["matrix"], dtype=np.float64).reshape(4, 4).T
    return nm._node_matrix(_node(t=n.get("translation"), r=n.get("rotation"), s=n.get("scale")))


@pytest.mark.parametrize("up_axis", [1, 2])
@pytest.mark.parametrize("with_rtc", [False, True])
def test_glb_path_root_translation_moves_into_the_holder(up_axis, with_rtc):
    """GLB path: a root node with a matrix carrying 4,600 km and a second TRS root next to it. The translation of the
    first is taken off both and comes back on the holder (float64): the GLB's vertices land where they did, and the
    importer's float32 objects only see metres."""
    R = _rot(9)
    M = np.eye(4)
    M[:3, :3], M[:3, 3] = R, GOOGLE_T
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0, 1]}],
           "nodes": [{"matrix": list(M.T.reshape(-1)), "mesh": 0},
                     {"translation": [GOOGLE_T[0] + 40.0, GOOGLE_T[1] - 15.5, GOOGLE_T[2] + 2.0], "mesh": 0}],
           "meshes": [{"primitives": []}]}
    if with_rtc:
        doc["extensions"] = {"CESIUM_RTC": {"center": [10.0, 20.0, 30.0]}}
        doc["extensionsUsed"] = ["CESIUM_RTC"]
    before = [_node_mat(n) for n in doc["nodes"]]
    glb, rtc, shift = nb._glb_strip_basisu(_glb(doc), {})
    after = [_node_mat(n) for n in _doc(glb)["nodes"]]
    assert shift == list(GOOGLE_T)
    assert np.abs(after[0][:3, 3]).max() == 0 and np.abs(after[1][:3, 3]).max() < 50
    T_tile = np.eye(4)
    C = np.eye(4)
    C[:3, :3] = YUP                                             # the importer: glTF Y-up to Blender Z-up
    H0 = nb.tile_ecef_matrix(T_tile, rtc, up_axis)
    H1 = nb.tile_ecef_matrix(T_tile, nb.with_root_shift(rtc, shift, up_axis), up_axis)
    for b, a in zip(before, after):
        assert np.allclose(H0 @ C @ b, H1 @ C @ a, rtol=0, atol=1e-6)


def test_glb_path_small_or_missing_root_translation_is_left_alone():
    doc = {"asset": {"version": "2.0"}, "nodes": [{"translation": [10.0, 0.0, 5.0], "children": [1]},
                                                  {"translation": [9e6, 0.0, 0.0]}]}
    glb = _glb(doc)
    out, rtc, shift = nb._glb_strip_basisu(glb, {})
    assert out == glb and rtc is None and shift is None        # (a child's translation is not a root's)
    assert nb.with_root_shift([1.0, 2.0, 3.0], None) == [1.0, 2.0, 3.0]


def test_glb_path_float32_objects_before_and_after_the_fold():
    """What the fold is for: the holder (ENU · tile, float64, written as float32) times the node's float32 matrix, as
    Blender multiplies them. With the 4,600 km in the node, a vertex lands up to tenths of a metre off; folded into
    the holder, within a millimetre."""
    enu = nb.enu_from_ecef_matrix(*ROME)
    C = np.eye(4)
    C[:3, :3] = YUP
    N = np.eye(4)
    N[:3, :3] = _rot(11) if np.linalg.det(_rot(11)) > 0 else -_rot(11)
    # a translation that puts the tile 150 m from the origin: ECEF of the origin back in glTF space
    target = np.linalg.inv(enu) @ np.array([150.0, -60.0, 20.0, 1.0])
    N[:3, 3] = YUP.T @ target[:3]
    v = np.c_[(np.random.default_rng(12).random((500, 3)) - 0.5) * 200, np.ones(500)]
    exact = (enu @ C @ N @ v.T).T[:, :3]

    def blender(holder, node):
        H32, N32 = holder.astype(np.float32), (C @ node @ np.linalg.inv(C)).astype(np.float32)
        W = (H32 @ N32).astype(np.float32)                      # parent @ child in float32
        return (v.astype(np.float32) @ (W @ C.astype(np.float32)).T)[:, :3].astype(np.float64)

    off = np.abs(blender(enu, N) - exact).max()
    shift = list(N[:3, 3])
    folded = N.copy()
    folded[:3, 3] = 0.0
    on = np.abs(blender(enu @ nb.tile_ecef_matrix(np.eye(4), nb.with_root_shift(None, shift, 1), 1), folded)
                - exact).max()
    assert off > 0.05 and on < 1e-3
