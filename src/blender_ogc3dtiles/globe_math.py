"""globe_math.py — the Globe's matrix kept a similarity (rotation, one scale, translation)  (no bpy).

Blender stores an object's matrix as location, rotation and three scale factors in single precision, so a
matrix read back from the Globe is a rotation times three scales that differ in their seventh digit. Levelling
used to undo the "rotation" with the transpose of that matrix divided by one column's length: for a matrix
Q·diag(s) this gives diag(s²)/s_x, which squares the ratios between the three scales. Each levelling doubled
the error, so after about twenty moves the planet was visibly squashed, and then worse at every step.
"""
from __future__ import annotations

import numpy as np


def similarity(G) -> np.ndarray:
    """``G`` (4x4) with its 3x3 part replaced by the nearest rotation times one scale (the geometric mean of
    its three stretches). The translation is kept."""
    G = np.array(G, dtype=np.float64)
    U, S, Vt = np.linalg.svd(G[:3, :3])
    if np.linalg.det(U @ Vt) < 0.0:                  # never a mirror
        U[:, -1] *= -1.0
    s = float(np.cbrt(np.prod(np.maximum(S, 1e-300))))
    out = G.copy()
    out[:3, :3] = (U @ Vt) * s
    return out


def level_matrices(G):
    """(T, G1) for a Globe matrix ``G``: ``T`` is the rigid turn about the Globe's origin that undoes its rotation
    (to apply to the views), ``G1`` the levelled Globe, exactly one scale times the identity at the same origin.
    None when ``G`` is level already."""
    G = similarity(G)
    s = float(np.linalg.norm(G[:3, 0]))
    R = G[:3, :3] / max(s, 1e-300)
    raw = np.array(G, dtype=np.float64)
    if np.allclose(R, np.eye(3), rtol=0.0, atol=1e-12):
        return None
    p = raw[:3, 3]
    T = np.eye(4)
    T[:3, :3] = R.T
    T[:3, 3] = p - R.T @ p
    G1 = np.eye(4)
    G1[:3, :3] *= s
    G1[:3, 3] = p
    return T, G1
