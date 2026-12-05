"""native_mesh._topology: edges, corner edges and sharp edges worked out in the load thread."""
import numpy as np

from blender_ogc3dtiles.tileset import native_mesh as nm


def _payload(z, textured=True, **more):
    # two triangles sharing the edge 1-2; vertex 3 raised by z folds them. Textured: shaded smooth, split at
    # its sharp edges (an untextured tile without normals is shaded flat, see test_shading below)
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, z]], dtype=np.float64)
    F = np.array([[0, 1, 2], [2, 1, 3]], dtype=np.int32)
    return nm.finalize_payload({"verts": V, "faces": F, "materials": [{"image": 0}] if textured else [], **more})


def test_edges_and_corners():
    p = _payload(0.0)
    assert p["sound"] is True
    E = p["edges"]
    assert E.dtype == np.intc and len(E) == 5
    F = p["faces"].ravel()
    nxt = np.asarray(p["faces"])[:, [1, 2, 0]].ravel()
    for corner, e in enumerate(p["corner_edge"]):          # corner k: from its vertex to the next one
        assert sorted(E[e]) == sorted((F[corner], nxt[corner]))


def test_sharp_from_angle():
    assert not _payload(0.0)["sharp_edge"].any()            # flat
    assert not _payload(0.5)["sharp_edge"].any()            # folded by about 35 degrees
    sharp = _payload(3.0)["sharp_edge"]                     # about 72 degrees: the shared edge only
    p = _payload(3.0)
    assert sharp.sum() == 1 and sorted(p["edges"][sharp.argmax()]) == [1, 2]


def test_unsound_and_points():
    p = nm.finalize_payload({"verts": np.zeros((3, 3)), "faces": np.array([[0, 1, 5]], np.int32), "materials": []})
    assert p["sound"] is False and "edges" not in p
    q = nm.finalize_payload({"verts": np.random.rand(10, 3), "faces": np.zeros((0, 3), np.int32), "points": True})
    assert "edges" not in q


def test_shading():
    flat = _payload(3.0, textured=False)                     # buildings: flat faces, no sharp edges to work out
    assert flat["shade_flat"] is True and "sharp_edge" not in flat and len(flat["edges"]) == 5
    overlay = _payload(3.0, textured=False, overlay_uvs={1: np.zeros((6, 2), np.float32)})
    assert "shade_flat" not in overlay and overlay["sharp_edge"].sum() == 1
    given = _payload(3.0, textured=False, normals=np.tile(np.float32((0, 0, 1)), (4, 1)))
    assert "shade_flat" not in given and "sharp_edge" not in given      # its own normals: copied as they are


def test_shading_switch(monkeypatch):
    monkeypatch.setattr(nm, "FLAT_WITHOUT_NORMALS", "never")
    assert "shade_flat" not in _payload(3.0, textured=False)
    monkeypatch.setattr(nm, "FLAT_WITHOUT_NORMALS", "always")
    p = _payload(3.0)
    assert p["shade_flat"] is True and "sharp_edge" not in p
