"""Smooth normals across seams (tileset.seam_normals): corner normals of normal-less meshes, the PLY split."""
import numpy as np
import pytest

from blender_ogc3dtiles.tileset import ply_payload, seam_normals as sn
from blender_ogc3dtiles.tileset.native_mesh import finalize_payload


def _unit(v):
    v = np.asarray(v, np.float64)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _angle(a, b):
    return np.degrees(np.arccos(np.clip((_unit(a) * _unit(b)).sum(-1), -1, 1)))


def _reference(V, F, deg=sn.SHARP_DEG):
    """Brute force: every corner sums the area-weighted normals of the faces at its position within deg."""
    V = np.asarray(V, np.float64)
    fr = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    fn = _unit(np.where(np.linalg.norm(fr, axis=1, keepdims=True) > 0, fr, [0, 0, 1]))
    pos = [tuple(np.round(V[i], 6)) for i in F.reshape(-1)]
    out = np.zeros((F.size, 3))
    for c in range(F.size):
        for d in range(F.size):
            if pos[c] == pos[d] and (fn[c // 3] * fn[d // 3]).sum() > np.cos(np.radians(deg)):
                out[c] += fr[d // 3]
    return _unit(out)


def _grid(n=6, z=None, seam_col=None):
    """n x n vertex grid; with seam_col, the vertices of that column are duplicated for the faces right of it."""
    y, x = np.mgrid[0:n, 0:n].astype(np.float64)
    V = np.stack([x.ravel(), y.ravel(), (z(x, y) if z else 0 * x).ravel()], 1)
    a = (np.arange(n - 1)[:, None] * n + np.arange(n - 1)[None]).ravel()
    F = np.concatenate([np.stack([a, a + 1, a + n], 1), np.stack([a + 1, a + n + 1, a + n], 1)])
    if seam_col is not None:
        col = np.flatnonzero(V[:, 0] == seam_col)
        copy = np.arange(len(V), len(V) + len(col))
        remap = np.arange(len(V)); remap[col] = copy
        right = V[F].mean(1)[:, 0] > seam_col
        F[right] = remap[F[right]]
        V = np.concatenate([V, V[col]])
    return V.astype(np.float32), F.astype(np.int32)


def test_seam_copies_get_the_same_normal():
    bump = lambda x, y: 0.4 * np.sin(x) * np.cos(0.7 * y)
    V, F = _grid(7, bump, seam_col=3)
    Vw, Fw = _grid(7, bump)
    cn, cw = sn.corner_normals(V, F), sn.corner_normals(Vw, Fw)
    assert np.allclose(cn, cw, atol=2e-4)                      # as if the seam were not there
    assert np.allclose(cn, _reference(V, F), atol=2e-4)
    assert np.allclose(np.linalg.norm(cn, axis=1), 1.0, atol=1e-4)


def test_matches_brute_force_on_a_noisy_mesh():
    rng = np.random.default_rng(3)
    V, F = _grid(8, lambda x, y: rng.normal(0, 0.3, x.shape), seam_col=4)
    assert np.allclose(sn.corner_normals(V, F), _reference(V, F), atol=2e-4)


def test_sharp_edges_stay_sharp():
    # a flat square and a vertical skirt hanging from its edge y = 0, sharing the edge's vertices
    V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, -1], [1, 0, -1]], np.float32)
    F = np.array([[0, 1, 2], [0, 2, 3], [1, 0, 4], [1, 4, 5]], np.int32)
    cn = sn.corner_normals(V, F)
    assert np.allclose(cn[:6], [0, 0, 1], atol=1e-4)           # top corners: up, the skirt left out
    assert np.allclose(cn[6:], [0, -1, 0], atol=1e-4)          # skirt corners: out


@pytest.mark.parametrize("deg, smooth", [(30.0, True), (60.0, False)])
def test_the_angle_limit(deg, smooth):
    t = np.radians(deg)
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, -np.cos(t), np.sin(t)]], np.float32)
    F = np.array([[0, 1, 2], [1, 0, 3]], np.int32)              # hinge on the edge 0-1, folded by deg
    cn = sn.corner_normals(V, F)
    same = np.allclose(cn[0], cn[4], atol=1e-4)               # vertex 0: corner of face 0 and of face 1
    assert same == smooth


def test_slivers_do_not_dominate():
    # a flat half-disc fan around the centre, and below it one thin triangle tilted 40 degrees whose corner at
    # the centre is ~179 degrees (Blender's angle weighting would give it half the vertex normal)
    ang = np.linspace(0, np.pi, 7)
    rim = np.stack([np.cos(ang), np.sin(ang), 0 * ang], 1) * 10
    d = 0.05
    h = d * np.tan(np.radians(40))
    V = np.concatenate([[[0, 0, 0]], rim, [[10, -d, -h], [-10, -d, -h]]]).astype(np.float32)
    F = np.array([[0, i + 1, i + 2] for i in range(6)] + [[0, 9, 8]], np.int32)
    fr = np.cross(V[9] - V[0], V[8] - V[0])
    assert abs(_angle(fr, [0, 0, 1]) - 40) < 0.5                # the sliver is tilted 40 degrees
    cn = sn.corner_normals(V, F)
    assert _angle(cn[0:18:3], [0, 0, 1]).max() < 1.0            # the fan's corners at the centre stay up


def test_degenerate_faces_get_a_finite_normal():
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [2, 0, 0]], np.float32)
    F = np.array([[0, 1, 2], [0, 1, 3]], np.int32)              # face 1 is collinear: zero area
    cn = sn.corner_normals(V, F)
    assert np.isfinite(cn).all()
    assert np.allclose(np.linalg.norm(cn, axis=1), 1.0, atol=1e-4)
    assert np.allclose(cn[3:5], [0, 0, 1], atol=1e-4)          # its corners at vertices 0, 1: the neighbour's
    # every vertex at one point: one position, no area anywhere
    Z = np.zeros((4, 3), np.float32)
    cz = sn.corner_normals(Z, F)
    assert np.allclose(cz, [0, 0, 1])


def test_high_valence_fan():
    n = 400                                                    # 400 corners at the centre: the capped path
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    rim = np.stack([np.cos(ang), np.sin(ang), 0.05 * np.cos(3 * ang)], 1)
    V = np.concatenate([[[0, 0, 0.0]], rim]).astype(np.float32)
    F = np.array([[0, 1 + i, 1 + (i + 1) % n] for i in range(n)], np.int32)
    cn = sn.corner_normals(V, F)
    centre = cn[0::3]
    assert np.allclose(centre, centre[0], atol=1e-4)           # one shared normal
    assert _angle(centre[0], [0, 0, 1]) < 1.0
    assert np.allclose(np.linalg.norm(cn, axis=1), 1.0, atol=1e-4)


def test_chunks_give_the_same_result(monkeypatch):
    rng = np.random.default_rng(5)
    V, F = _grid(30, lambda x, y: rng.normal(0, 0.2, x.shape), seam_col=11)
    full = sn.corner_normals(V, F)
    monkeypatch.setattr(sn, "CHUNK_PAIRS", 64)
    assert np.array_equal(sn.corner_normals(V, F), full)


def test_merge_tolerance_follows_the_extent():
    for scale in (1.0, 1000.0):
        V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], np.float64) * scale
        eps = scale * 2.0 ** -24                                # float32 rounding of a transformed copy
        W = np.concatenate([V, V[[1]] + eps, V[[1]] + scale * 1e-3])
        ids = sn.position_ids(W)
        assert ids[4] == ids[1]                                 # a seam copy merges
        assert ids[5] != ids[1]                                 # a vertex 1/1000 of the tile away does not


def test_split_vertices_keeps_every_corner():
    V, F = _grid(5, lambda x, y: (x > 2) * (x - 2) * 2.0)      # a crease: corners at x = 2 differ
    cn = sn.corner_normals(V, F)
    src, F2, N2 = sn.split_vertices(F, cn)
    assert len(src) > len(V)                                    # the crease's vertices are copied
    assert np.array_equal(V[src][F2], V[F])                     # the same positions per corner
    assert np.array_equal(N2[F2.reshape(-1)], cn)               # the same normal per corner
    flat_src, _, _ = sn.split_vertices(*(lambda V, F: (F, sn.corner_normals(V, F)))(*_grid(5)))
    assert len(flat_src) == 25                                  # nothing to split on a plane


def test_worker_hook_and_ply_file(tmp_path):
    V, F = _grid(5, lambda x, y: (x > 2) * (x - 2) * 2.0, seam_col=1)
    uv = V[:, :2] / 4.0
    payload = {"verts": V, "faces": F, "uvs": uv[F.reshape(-1)], "vert_uvs": uv, "normals": None, "colors": None,
               "face_mat": np.zeros(len(F), np.int32), "points": False, "materials": [{"name": "m"}], "images": {}}
    sn.configure(False)
    assert "corner_normals" not in finalize_payload(dict(payload))
    sn.configure(True)
    try:
        assert not sn.wanted(dict(payload, normals=np.zeros_like(V)))     # the file's own normals
        assert not sn.wanted(dict(payload, points=True))
        p = finalize_payload(dict(payload))
        cn = p["corner_normals"]
        assert cn.shape == (F.size, 3)
        info = ply_payload.write(p, str(tmp_path / "t.ply"))
    finally:
        sn.configure(False)
    assert info["normals"] == "free" and info["n_v"] > len(V) and info["n_f"] == len(F)
    data = open(tmp_path / "t.ply", "rb").read()
    end = data.index(b"end_header\n") + len(b"end_header\n")
    header = data[:end].decode().splitlines()
    names = [ln.split()[2] for ln in header if ln.startswith("property float")]
    assert names == ["x", "y", "z", "ogc3d_nx", "ogc3d_ny", "ogc3d_nz", "s", "t"]
    vert = np.frombuffer(data, np.dtype([(n, "<f4") for n in names]), info["n_v"], end)
    face = np.frombuffer(data, np.dtype([("n", "u1"), ("i", "<i4", (3,))]), info["n_f"], end + vert.nbytes)
    idx = face["i"].reshape(-1)
    nrm = np.stack([vert["ogc3d_nx"], vert["ogc3d_ny"], vert["ogc3d_nz"]], 1)[idx]
    assert np.array_equal(nrm, cn)                              # every corner keeps its normal
    xyz = np.stack([vert["x"], vert["y"], vert["z"]], 1)[idx]
    assert np.allclose(xyz, p["verts"][F.reshape(-1)])
    st = np.stack([vert["s"], vert["t"]], 1)[idx]
    assert np.allclose(st, uv[F.reshape(-1)])                   # UVs follow the copies
