"""Pooled mesh tiles: the worker's arrays (tileset.mesh_arrays)."""
import numpy as np

from blender_ogc3dtiles.tileset import mesh_arrays, seam_normals, weld
from blender_ogc3dtiles.tileset.native_mesh import finalize_payload


def test_edges_follow_blenders_corner_edge():
    F = np.array([[0, 1, 2], [2, 1, 3], [3, 4, 2]], np.int32)
    ev, ce = mesh_arrays.edges_of(F.ravel(), 3)
    assert len(ev) == 7
    cv = F.ravel()
    for c in range(9):
        a, b = cv[c], cv[(c // 3) * 3 + (c % 3 + 1) % 3]
        assert sorted((int(a), int(b))) == sorted(ev[ce[c]].tolist())


def _payload():
    V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
                  [1, 0, 0], [2, 0, 0], [2, 1, 0], [1, 1, 0]], np.float32)
    F = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], np.int32)
    uv = V[:, :2] / 2.0
    return {"verts": V, "faces": F, "uvs": uv[F.reshape(-1)], "normals": None, "colors": None, "points": False,
            "materials": [{"name": "a", "image": 0}], "images": {0: {"kind": "pixels"}}}


def test_welded_arrays_with_seam_normals():
    mesh_arrays.configure(True)
    seam_normals.configure(True)
    weld.configure(True)
    try:
        p = finalize_payload(_payload())
    finally:
        mesh_arrays.configure(False)
        seam_normals.configure(False)
        weld.configure(False)
    a = p["mesh_arrays"]
    assert a["n_v"] == 6 and a["n_f"] == 4 and a["n_e"] == 9      # two quads sharing an edge, welded
    assert a["pos"].dtype == np.float32 and a["corner_vert"].dtype == np.int32 and len(a["uv"]) == 24
    # one normal per vertex (POINT_NORMALS): a flat quad pair, every corner of a vertex agrees: no copy
    assert a["cn"] is None and a["vn"] is not None and len(a["vn"]) == 3 * a["n_v"]
    assert "ply" not in p                                         # no PLY file for a pooled mesh tile


def test_point_normals_split_at_creases_only():
    """A fold sharper than seam_normals.SHARP_DEG: the fold's vertices are copied (one normal per side); each
    corner's normal is the per-corner normal it had before."""
    V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 1.5], [2, 1, 1.5]], np.float32)
    F = np.array([[0, 1, 2], [0, 2, 3], [1, 4, 5], [1, 5, 2]], np.int32)
    uv = V[:, :2] / 2.0
    pay = {"verts": V, "faces": F, "uvs": uv[F.reshape(-1)], "normals": None, "colors": None, "points": False,
           "materials": [{"name": "a", "image": 0}], "images": {0: {"kind": "pixels"}}}
    mesh_arrays.configure(True)
    seam_normals.configure(True)
    weld.configure(True)
    try:
        p = finalize_payload(pay)
    finally:
        mesh_arrays.configure(False)
        seam_normals.configure(False)
        weld.configure(False)
    a, cn = p["mesh_arrays"], p["corner_normals"]
    assert a["n_v"] == 8                                          # the two fold vertices, twice
    vn = a["vn"].reshape(-1, 3)
    assert np.array_equal(vn[a["corner_vert"]], np.asarray(cn, np.float32))
    old = mesh_arrays.POINT_NORMALS
    mesh_arrays.POINT_NORMALS = False
    try:
        mesh_arrays.configure(True)
        seam_normals.configure(True)
        weld.configure(True)
        q = finalize_payload(dict(pay, verts=V.copy(), faces=F.copy()))
    finally:
        mesh_arrays.POINT_NORMALS = old
        mesh_arrays.configure(False)
        seam_normals.configure(False)
        weld.configure(False)
    assert q["mesh_arrays"]["vn"] is None and q["mesh_arrays"]["n_v"] == 6


def test_not_for_tiles_with_normals_or_without_texture():
    mesh_arrays.configure(True)
    seam_normals.configure(True)
    try:
        p = _payload()
        p["normals"] = np.zeros((8, 3), np.float32)
        assert not mesh_arrays.eligible(p)
        p = _payload()
        p["materials"] = [{"name": "a"}]
        assert not mesh_arrays.eligible(p)
        assert mesh_arrays.eligible(_payload())
    finally:
        mesh_arrays.configure(False)
        seam_normals.configure(False)
