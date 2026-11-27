"""PLY files for Geometry Nodes tiles (experimental): eligibility, file contents, worker hook."""
import numpy as np
import pytest

from blender_ogc3dtiles.tileset import ply_payload
from blender_ogc3dtiles.tileset.native_mesh import finalize_payload


def _payload(**kw):
    V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 1]], np.float32)
    F = np.array([[0, 1, 2], [0, 2, 3], [1, 4, 2]], np.int32)
    uv_v = V[:, :2] / 2.0
    p = {"verts": V, "faces": F, "uvs": uv_v[F.reshape(-1)], "normals": None, "colors": None,
         "face_mat": np.zeros(3, np.int32), "points": False, "materials": [{"name": "m"}], "images": {}}
    p.update(kw)
    return p


def _read(path):
    """(header lines, vertex record array, faces) of a file written by ply_payload.write."""
    data = open(path, "rb").read()
    end = data.index(b"end_header\n") + len(b"end_header\n")
    header = data[:end].decode().splitlines()
    names = [ln.split()[2] for ln in header if ln.startswith("property float")]
    n_v = int(next(ln for ln in header if ln.startswith("element vertex")).split()[2])
    n_f = int(next(ln for ln in header if ln.startswith("element face")).split()[2])
    vert = np.frombuffer(data, np.dtype([(n, "<f4") for n in names]), n_v, end)
    face = np.frombuffer(data, np.dtype([("n", "u1"), ("i", "<i4", (3,))]), n_f, end + vert.nbytes)
    return header, vert, face


def test_eligibility():
    assert ply_payload.ineligible(_payload()) is None
    assert ply_payload.ineligible(_payload(faces=np.zeros((0, 3), np.int32))) == "no faces"
    assert ply_payload.ineligible(_payload(points=True)) == "points"
    assert ply_payload.ineligible(_payload(splats=True)) == "splats"
    assert ply_payload.ineligible(_payload(voxel=True)) == "voxel"
    assert ply_payload.ineligible(_payload(features={"feature_id": [0]})) == "features"
    assert ply_payload.ineligible(_payload(vertex_columns={"a": np.zeros(5)})) == "vertex_columns"
    assert ply_payload.ineligible(_payload(texels={0: {}})) == "texels"
    assert ply_payload.ineligible(_payload(overlay_uvs={0: np.zeros((9, 2))})) == "overlay_uvs"
    assert ply_payload.ineligible(_payload(overlay_uvs={})) is None
    assert ply_payload.ineligible(_payload(colors=np.full((5, 4), 2.0, np.float32))) == "colour range"
    assert ply_payload.ineligible(_payload(materials=[{}] * 9)) == "materials"
    assert ply_payload.ineligible(_payload(face_mat=np.array([0, 0, 1], np.int32))) == "material index"


def test_write_contents(tmp_path):
    N = np.tile(np.array([[0, 0.6, 0.8]], np.float32), (5, 1))
    C = np.array([[1, 0, 0, 1], [0, 0.5, 0, 1], [0, 0, 0.002, 1], [0.214, 0.214, 0.214, 0.5], [0, 0, 0, 1]],
                 np.float32)
    info = ply_payload.write(_payload(normals=N, colors=C), str(tmp_path / "a.ply"))
    header, vert, face = _read(info["path"])
    assert header[1] == "format binary_little_endian 1.0"
    assert vert.dtype.names == ("x", "y", "z", "nx", "ny", "nz", "s", "t", "red", "green", "blue", "alpha")
    assert info["n_v"] == 5 and info["n_f"] == 3 and info["normals"] and info["materials"] == 1
    assert np.allclose(vert["s"], [0, 0.5, 0.5, 0, 1]) and np.allclose(vert["t"], [0, 0, 0.5, 0.5, 0])
    assert (face["n"] == 3).all() and (face["i"] == _payload()["faces"]).all()
    # colours are written sRGB-encoded: Blender's importer decodes them back to linear
    srgb = np.stack([vert["red"], vert["green"], vert["blue"]], 1).astype(np.float64)
    lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    assert np.allclose(lin, C[:, :3], atol=1e-6) and np.allclose(vert["alpha"], C[:, 3])
    assert info["bounds"] == ([0.0, 0.0, 0.0], [2.0, 1.0, 1.0])


def test_seams_take_the_mesh_path(tmp_path):
    p = _payload()
    uvs = p["uvs"].copy()
    uvs[3] = (0.9, 0.9)                 # vertex 0 has another UV in the second face: a seam
    assert ply_payload.write(_payload(uvs=uvs), str(tmp_path / "b.ply")) is None
    assert not (tmp_path / "b.ply").exists()
    two = [{"name": "a"}, {"name": "b"}]
    # faces of both materials share vertices 1 and 2
    assert ply_payload.write(_payload(materials=two, face_mat=np.array([0, 0, 1])), str(tmp_path / "c.ply")) is None


def test_raster_overlay_coordinates(tmp_path):
    """Overlay texture coordinates per vertex (vert_overlay_uvs) make an overlay tile eligible; each overlay id
    becomes two vertex properties, following the vertices when seam normals split them."""
    p = _payload()
    ouv = np.arange(10, dtype=np.float32).reshape(5, 2) / 10
    corner = ouv[p["faces"].reshape(-1)]
    assert ply_payload.ineligible(_payload(overlay_uvs={3: corner})) == "overlay_uvs"
    assert ply_payload.ineligible(_payload(overlay_uvs={3: corner}, vert_overlay_uvs={3: ouv[:4]})) == "overlay_uvs"
    assert ply_payload.ineligible(_payload(overlay_uvs={3: corner}, vert_overlay_uvs={2: ouv})) == "overlay_uvs"
    q = _payload(overlay_uvs={3: corner}, vert_overlay_uvs={3: ouv})
    assert ply_payload.ineligible(q) is None
    info = ply_payload.write(q, str(tmp_path / "o.ply"))
    _h, vert, _f = _read(info["path"])
    u, v = ply_payload.overlay_attrs(3)
    assert vert.dtype.names[-2:] == (u, v) and info["overlays"] == (3,)
    assert np.allclose(np.stack([vert[u], vert[v]], 1), ouv)
    # seam normals: a vertex per distinct corner normal, the overlay coordinates copied with it
    cn = np.tile(np.array([[0, 0, 1]], np.float32), (9, 1))
    cn[6:] = (0, 0.6, 0.8)                  # the third face's corners: vertices 1 and 2 get a second copy
    info = ply_payload.write(_payload(overlay_uvs={3: corner}, vert_overlay_uvs={3: ouv}, corner_normals=cn),
                             str(tmp_path / "s.ply"))
    _h, vert, face = _read(info["path"])
    assert info["n_v"] == 7 and info["normals"] == "free"
    pos = np.stack([vert["x"], vert["y"], vert["z"]], 1)
    want = {tuple(map(float, c)): tuple(map(float, o)) for c, o in zip(q["verts"], ouv)}
    got = np.stack([vert[u], vert[v]], 1)
    assert all(np.allclose(got[k], want[tuple(map(float, pos[k]))]) for k in range(7))


def test_merge_only_with_copies(tmp_path):
    """Share Vertices: the Merge by Distance runs (and the ogc3d_weld column is written) only when the tile has
    copies to join; the weld variant of the node group stays (one pool key)."""
    from blender_ogc3dtiles.tileset import weld
    weld.configure(True)
    try:
        p = _payload()
        weld.prepare(p)
        assert p["weld"]["merged"] == 0
        info = ply_payload.write(p, str(tmp_path / "n.ply"))
        _h, vert, _f = _read(info["path"])
        assert info["weld"] == 0.0 and info["merge"] is False and ply_payload.WELD_ATTR not in vert.dtype.names
        V = np.r_[_payload()["verts"], _payload()["verts"][2:3]]           # vertex 5: a copy of vertex 2
        F = np.array([[0, 1, 2], [0, 2, 3], [1, 4, 5]], np.int32)
        q = _payload(verts=V, faces=F, uvs=(V[:, :2] / 2.0)[F.reshape(-1)])
        weld.prepare(q)
        assert q["weld"]["merged"] == 1
        info = ply_payload.write(q, str(tmp_path / "m.ply"))
        _h, vert, _f = _read(info["path"])
        assert info["merge"] is True and ply_payload.WELD_ATTR in vert.dtype.names
    finally:
        weld.configure(False)


def test_material_per_vertex(tmp_path):
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 0, 0], [6, 0, 0], [5, 1, 0]], np.float32)
    F = np.array([[0, 1, 2], [3, 4, 5]], np.int32)
    p = _payload(verts=V, faces=F, uvs=None, materials=[{}, {}], face_mat=np.array([0, 1], np.int32))
    info = ply_payload.write(p, str(tmp_path / "d.ply"))
    _h, vert, _f = _read(info["path"])
    assert vert.dtype.names[-1] == ply_payload.MAT_ATTR
    assert vert[ply_payload.MAT_ATTR].tolist() == [0, 0, 0, 1, 1, 1]
    assert info["materials"] == 2


def test_prepare_from_finalize(tmp_path):
    ply_payload.configure(True, str(tmp_path))
    try:
        p = finalize_payload(_payload(verts=_payload()["verts"] + 1000.0))
        assert "ply" in p and p["ply"]["path"].startswith(str(tmp_path))
        _h, vert, _f = _read(p["ply"]["path"])
        assert np.allclose(vert["x"], p["verts"][:, 0])          # recentred, as the mesh path builds it
        pts = finalize_payload(_payload(points=True, faces=np.zeros((0, 3), np.int32), uvs=None))
        assert "ply" not in pts
    finally:
        ply_payload.configure(False, None)
    assert "ply" not in finalize_payload(_payload())


@pytest.mark.parametrize("n", [1, 7])
def test_new_paths_unique(tmp_path, n):
    ply_payload.configure(True, str(tmp_path))
    try:
        paths = {ply_payload.new_path() for _ in range(n)}
        assert len(paths) == n
    finally:
        ply_payload.configure(False, None)


def test_vert_uvs_from_the_glb_reader(tmp_path):
    """The reader's per-vertex UVs are the per-loop ones before indexing: the PLY skips the seam check."""
    from tests.test_gltf_payload import _quad_glb
    from blender_ogc3dtiles.tileset.gltf_payload import glb_to_payload
    p = glb_to_payload(_quad_glb())
    assert p["vert_uvs"] is not None and len(p["vert_uvs"]) == len(p["verts"])
    assert np.array_equal(p["vert_uvs"][p["faces"].reshape(-1)], p["uvs"])
    a = ply_payload.write(p, str(tmp_path / "fast.ply"))
    b = ply_payload.write(dict(p, vert_uvs=None), str(tmp_path / "checked.ply"))
    assert open(a["path"], "rb").read() == open(b["path"], "rb").read()


@pytest.mark.parametrize("c", [1, 2, 3, 4])
def test_stored_png_roundtrip(c):
    """Decoded pixels packed as a stored PNG: the image data comes back byte for byte."""
    import struct
    import zlib
    from blender_ogc3dtiles.tileset.native_mesh import _png_stored
    px = np.random.default_rng(c).integers(0, 256, (5, 7, c), dtype=np.uint8)
    data = _png_stored(px)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h, depth, ctype = struct.unpack(">IIBB", data[16:26])
    assert (w, h, depth, ctype) == (7, 5, 8, {1: 0, 2: 4, 3: 2, 4: 6}[c])
    i = data.index(b"IDAT")
    n = struct.unpack(">I", data[i - 4:i])[0]
    assert zlib.crc32(data[i:i + 4 + n]) & 0xFFFFFFFF == struct.unpack(">I", data[i + 4 + n:i + 8 + n])[0]
    raw = np.frombuffer(zlib.decompress(data[i + 4:i + 4 + n]), np.uint8).reshape(5, 1 + 7 * c)
    assert (raw[:, 0] == 0).all() and np.array_equal(raw[:, 1:].reshape(5, 7, c), px)
