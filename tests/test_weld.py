"""Shared vertices within a tile (tileset.weld): one vertex per position, corner data per corner."""
import numpy as np

from blender_ogc3dtiles.tileset import ply_payload, seam_normals, weld
from blender_ogc3dtiles.tileset.native_mesh import finalize_payload


def _two_quads_split():
    """Two quads side by side sharing the edge x = 1, written as two primitives: the edge's two vertices are
    duplicated (as across a UV seam or a material seam)."""
    V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],          # left quad
                  [1, 0, 0], [2, 0, 0], [2, 1, 0], [1, 1, 0]], np.float32)  # right quad, own copies of x = 1
    F = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], np.int32)
    return V, F


def _payload(V, F, **kw):
    uv = V[:, :2] / 2.0
    uv[4:, 0] += 0.5                            # the right primitive's UVs on another part of the atlas
    p = {"verts": V, "faces": F, "uvs": uv[F.reshape(-1)], "vert_uvs": uv, "normals": None, "colors": None,
         "face_mat": np.array([0, 0, 1, 1], np.int32), "points": False,
         "materials": [{"name": "a"}, {"name": "b"}], "images": {}}
    p.update(kw)
    return p


def _prepare(p):
    weld.configure(True)
    try:
        weld.prepare(p)
    finally:
        weld.configure(False)
    return p


def test_copies_across_primitives_share_a_vertex():
    V, F = _two_quads_split()
    keep, rep, wf, mergeable = weld.plan(V, F)
    assert keep.all() and mergeable.all()
    assert len(rep) == 6                                         # 8 vertices, 2 of them copies
    assert np.array_equal(V[rep][wf], V[F])                     # every corner where it was
    assert len(set(wf[0]) & set(wf[3])) == 2                    # the edge x = 1 is shared by both sides


def test_uvs_and_materials_stay_per_corner_and_face():
    V, F = _two_quads_split()
    p = _payload(V, F)
    uvs0, fm0 = p["uvs"].copy(), p["face_mat"].copy()
    _prepare(p)
    assert p["weld"]["merged"] == 2 and p["weld"]["dropped"] == 0
    assert np.array_equal(p["uvs"], uvs0) and np.array_equal(p["face_mat"], fm0)


def test_exact_matching_only():
    V, F = _two_quads_split()
    near = V.copy()
    near[4] = np.nextafter(near[4], np.float32(9))              # one float32 step away: another position
    keep, rep, wf, mergeable = weld.plan(near, F)
    assert len(rep) == 7
    neg = V.copy()
    neg[0] = (-0.0, 0.0, -0.0)                                   # -0.0 is 0.0
    keep, rep, wf, mergeable = weld.plan(np.concatenate([neg, [[0.0, 0.0, 0.0]]]).astype(np.float32), F)
    assert len(rep) == 6


def test_colour_conflicts_stay_apart():
    V, F = _two_quads_split()
    C = np.ones((8, 4), np.float32)
    C[7] = (1, 0, 0, 1)                                          # vertex 7's copy has another colour
    keep, rep, wf, mergeable = weld.plan(V, F, C)
    assert len(rep) == 7                                         # 1/4 shared, 2/7 kept apart
    assert not mergeable[2] and not mergeable[7] and mergeable[1] and mergeable[4]


def test_the_files_normals_go_per_corner():
    V, F = _two_quads_split()
    N = np.zeros_like(V)
    N[:4] = (0, 0, 1)
    N[4:] = (0, 0.6, 0.8)                                        # a hard edge along x = 1
    p = _prepare(_payload(V, F, normals=N))
    assert p["normals"] is None and p["weld"]["merged"] == 2
    cn = p["corner_normals"]
    assert np.array_equal(cn, N[F.reshape(-1)])                  # each corner keeps its copy's normal
    seam_normals.configure(True)
    try:
        seam_normals.prepare(p)                                  # never replaces the file's normals
    finally:
        seam_normals.configure(False)
    assert p["corner_normals"] is cn


def test_degenerate_faces_are_dropped_everywhere():
    V, F = _two_quads_split()
    F = np.concatenate([F, [[1, 4, 2]]]).astype(np.int32)        # a face on vertex 1 and its copy 4: no area
    p = _payload(V, F)
    p["uvs"] = np.zeros((len(F) * 3, 2), np.float32)
    p["face_mat"] = np.zeros(len(F), np.int32)
    _prepare(p)
    assert p["weld"]["dropped"] == 1
    assert len(p["faces"]) == 4 and len(p["uvs"]) == 12 and len(p["face_mat"]) == 4
    assert len(p["weld"]["faces"]) == 4


def test_never_points_or_feature_tiles():
    V, F = _two_quads_split()
    weld.configure(True)
    try:
        assert not weld.wanted(_payload(V, F, points=True))
        assert not weld.wanted(_payload(V, F, features={"x": 1}))
        assert weld.wanted(_payload(V, F))
    finally:
        weld.configure(False)


def test_worker_order_and_ply_file(tmp_path):
    """finalize_payload shares the vertices first, the seam normals see the shared mesh, the PLY marks the
    copies its node group joins."""
    V, F = _two_quads_split()
    weld.configure(True)
    seam_normals.configure(True)
    try:
        p = finalize_payload(_payload(V, F))
        info = ply_payload.write(p, str(tmp_path / "t.ply"))
    finally:
        weld.configure(False)
        seam_normals.configure(False)
    assert "weld" in p and p["corner_normals"].shape == (12, 3)
    assert info["weld"] == 0.0
    data = open(tmp_path / "t.ply", "rb").read()
    header = data[:data.index(b"end_header\n")].decode()
    assert "property float ogc3d_weld" in header and "property float ogc3d_mat" in header
