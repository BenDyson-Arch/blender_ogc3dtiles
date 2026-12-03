"""native_mesh: what the load thread prepares so that the main thread's build makes no numpy call."""
import numpy as np

from blender_ogc3dtiles.tileset import native_mesh as nm


def _mesh(face_mat=None, z=0.0):
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, z]], dtype=np.float64)
    F = np.array([[0, 1, 2], [2, 1, 3]], dtype=np.int32)
    p = {"verts": V, "faces": F, "materials": []}
    if face_mat is not None:
        p["face_mat"] = np.asarray(face_mat, dtype=np.int32)
    return nm.finalize_payload(p)


def test_first_corner_of_each_face():
    p = _mesh()
    assert p["loop_start"].dtype == np.uintc
    assert p["loop_start"].tolist() == [0, 3]
    assert p["faces"].dtype.char == "i" and p["faces"].flags["C_CONTIGUOUS"]
    assert p["faces"].tolist() == [[0, 1, 2], [2, 1, 3]]


def test_material_slots_flag():
    assert _mesh([0, 0])["face_mat_any"] is False
    p = _mesh([0, 1])
    assert p["face_mat_any"] is True
    assert p["face_mat"].dtype.char == "i" and p["face_mat"].tolist() == [0, 1]
    assert "face_mat_any" not in _mesh()                    # no slots given: the build has nothing to write


def test_sharp_flag():
    flat, folded = _mesh(z=0.0), _mesh(z=3.0)
    assert flat["sharp_any"] is False and folded["sharp_any"] is True
    assert folded["sharp_edge"].dtype == bool and folded["sharp_edge"].flags["C_CONTIGUOUS"]


def test_degenerate_triangles_are_dropped_before():
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], dtype=np.float64)
    F = np.array([[0, 1, 2], [1, 1, 3], [2, 1, 3]], dtype=np.int32)
    p = nm.finalize_payload({"verts": V, "faces": F, "face_mat": np.array([0, 1, 0], np.int32), "materials": []})
    assert len(p["faces"]) == 2 and p["loop_start"].tolist() == [0, 3]
    assert p["face_mat_any"] is False                       # the face that used slot 1 is gone


def test_points_get_none_of_it():
    V = np.random.default_rng(1).random((100, 3))
    p = nm.finalize_payload({"verts": V, "faces": np.zeros((0, 3), np.int32), "points": True, "materials": []})
    assert "loop_start" not in p and "sharp_any" not in p


def test_tile_matrix_holds_the_offset():
    p = {"offset": [10.0, 20.0, 30.0], "points": False}
    ecef = np.eye(4)
    ecef[:3, 3] = (4.0e6, 1.0e6, 4.5e6)
    ecef[:3, :3] = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    nm.tile_matrices(p, ecef)
    shift = np.eye(4)
    shift[:3, 3] = p["offset"]
    assert np.array_equal(p["tile_ecef"], ecef @ shift)
    assert "tile_ecef_inv" not in p                          # a mesh has no use for it


def test_tile_matrix_without_offset_and_inverse_for_points():
    ecef = np.eye(4)
    ecef[:3, 3] = (1.0, 2.0, 3.0)
    p = {"offset": None, "points": True}
    nm.tile_matrices(p, ecef.tolist())
    assert np.array_equal(p["tile_ecef"], ecef)
    assert np.allclose(p["tile_ecef_inv"] @ p["tile_ecef"], np.eye(4))
    q = {"offset": None, "points": True, "splats": True}
    nm.tile_matrices(q, ecef)
    assert "tile_ecef_inv" not in q                          # splat tiles have no Points modifier
