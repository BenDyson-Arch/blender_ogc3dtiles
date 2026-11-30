"""native_mesh._topology: edges, corner edges and sharp edges worked out in the load thread."""
import numpy as np

from blender_ogc3dtiles.tileset import native_mesh as nm


def _payload(z):
    # two triangles sharing the edge 1-2; vertex 3 raised by z folds them
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, z]], dtype=np.float64)
    F = np.array([[0, 1, 2], [2, 1, 3]], dtype=np.int32)
    return nm.finalize_payload({"verts": V, "faces": F, "materials": []})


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
