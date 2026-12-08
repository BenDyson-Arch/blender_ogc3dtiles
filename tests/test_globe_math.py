"""The Globe stays a rotation with one scale however often it is levelled (it grew three scales that doubled
their difference at every levelling, until the planet was squashed)."""
import numpy as np

from blender_ogc3dtiles.globe_math import level_matrices, similarity


def _rot(axis, deg):
    a = np.radians(deg)
    k = np.asarray(axis, dtype=np.float64); k = k / np.linalg.norm(k)
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(a) * K + (1 - np.cos(a)) * (K @ K)


def _blender_roundtrip(G):
    """What Blender keeps of a matrix: location, rotation and three scales, in single precision."""
    A = G[:3, :3]
    s = np.linalg.norm(A, axis=0).astype(np.float32)
    R = (A / np.linalg.norm(A, axis=0)).astype(np.float32)
    out = np.eye(4)
    out[:3, :3] = R.astype(np.float64) * s.astype(np.float64)
    out[:3, 3] = G[:3, 3].astype(np.float32)
    return out


def _stretch(G):
    S = np.linalg.svd(G[:3, :3], compute_uv=False)
    return float(S[0] / S[-1] - 1.0)


def test_similarity_removes_three_scales_and_keeps_the_place():
    G = np.eye(4)
    G[:3, :3] = _rot((1, 2, 3), 40) @ np.diag([0.5, 0.52, 0.49])
    G[:3, 3] = (10, 20, 30)
    S = similarity(G)
    assert _stretch(S) < 1e-12 and np.allclose(S[:3, 3], (10, 20, 30))
    assert abs(np.linalg.det(S[:3, :3]) - np.linalg.det(G[:3, :3])) < 1e-12
    assert np.allclose(similarity(S), S)


def test_levelling_gives_one_scale_and_a_rigid_turn():
    G = np.eye(4)
    G[:3, :3] = _rot((0, 1, 1), 3) * 0.01
    G[:3, 3] = (5, -7, 2)
    T, G1 = level_matrices(G)
    assert np.allclose(G1[:3, :3], np.eye(3) * 0.01, atol=1e-15) and np.allclose(G1[:3, 3], G[:3, 3])
    assert np.allclose(T[:3, :3] @ T[:3, :3].T, np.eye(3), atol=1e-12)      # the views turn, they are not stretched
    assert np.allclose(T @ G, G1, atol=1e-12)
    assert level_matrices(G1) is None


def test_fifty_moves_do_not_squash_the_globe():
    rng = np.random.default_rng(1)
    G = np.eye(4)
    worst = 0.0
    for i in range(50):                              # grab, re-anchor, level, as a walk on the globe does
        turn = np.eye(4)
        turn[:3, :3] = _rot(rng.normal(size=3), rng.uniform(0.01, 5.0))
        G = _blender_roundtrip(similarity(turn @ G))
        G[:3, :3] *= 1.0 + 1e-6 * np.array([1.0, -1.0, 0.5]) * (i == 0)     # a first difference between the scales
        lm = level_matrices(_blender_roundtrip(G))
        if lm is not None:
            G = _blender_roundtrip(lm[1])
        worst = max(worst, _stretch(G))
    assert worst < 1e-6

    # the levelling of before: the transpose divided by one column's length. The same walk squashes the globe
    G = np.eye(4)
    for i in range(50):
        turn = np.eye(4)
        turn[:3, :3] = _rot(rng.normal(size=3), rng.uniform(0.01, 5.0))
        G = _blender_roundtrip(turn @ G)
        G[:3, :3] *= 1.0 + 1e-6 * np.array([1.0, -1.0, 0.5]) * (i == 0)
        R = G[:3, :3] / np.linalg.norm(G[:3, 0])
        G[:3, :3] = R.T @ G[:3, :3]
        G = _blender_roundtrip(G)
    assert _stretch(G) > 0.5 or not np.isfinite(_stretch(G))
