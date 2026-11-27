"""Corner normals for triangle meshes that carry none (no bpy; worker threads).

Photogrammetry tiles (Google Photorealistic 3D Tiles and most others) have no normals, so Blender computes
them: each vertex averages its faces, weighted by corner angle, and edges sharper than ``SHARP_DEG`` split them.
On these meshes that goes wrong in two ways, seen as dark, soft-edged triangles in Solid view and with
relighting. Texture atlases split every vertex along a chart seam into copies, and each copy averages only
the faces on its side of the seam: a copy touching one or two triangles takes their normal, and the shading
jumps along the seam. Decimated meshes also have long, thin triangles whose ~180 degree corner dominates an
angle-weighted average although the triangle has almost no area.

Here every corner gets the area-weighted sum of the normals of all faces at its position (seam copies
merged), counting only the faces whose normal is within ``SHARP_DEG`` of the corner's own face, so tile
skirts and real creases stay sharp. Degenerate (zero-area) faces get the area-weighted normal of their
position.

Positions are merged on a grid of ``extent * 2**-QUANT_BITS`` (the tile's largest bounding-box side): ~16x
the float32 spacing of coordinates centred on the tile (``finalize_payload``), so seam copies of one vertex,
which are bit-identical or differ by float32 rounding of a transform, always merge, while real vertices are
far further apart (0.4 mm on a 200 m tile). Two copies that straddle a grid line stay apart (rare; they then
shade as today).

Cost: positions are batched by their number of corners k; each batch is a (k x k) "within the angle"
matrix times the k area-weighted face normals (batched matmul, at most ``CHUNK_PAIRS`` matrix entries at a
time, so memory stays bounded). Positions with more than ``GROUP_CAP`` corners (fans, degenerate tiles) use
the position's dominant direction instead (linear). Everything is a few large numpy operations (one loop
step per distinct k): cesium-native's load threads hold the GIL while they run Python.

The result is quantised to 1/32767 so that the mesh path (corner normals as is) and the PLY path (one normal
per vertex, a vertex split wherever its corners differ) get bit-identical normals.
"""
from __future__ import annotations

import numpy as np

SHARP_DEG = 50.0          # edges sharper than this keep their normals split (io.SKIRT_SHARP_DEG)
QUANT_BITS = 19           # position merge grid: extent * 2**-19 (keys fit 3 x 21 bits of an int64)
GROUP_CAP = 64            # more corners than this at one position: dominant-direction approximation
CHUNK_PAIRS = 1 << 20     # matrix entries per batch (~20 MB of temporaries)
NORMAL_QUANT = 32767.0

CONFIG = {"enabled": False, "for_ply": True}   # for_ply: PLY tiles too (gnply.13; False: Blender's Weighted
                                                # Normal on the main thread, gnply.8-12)


def configure(enabled: bool) -> None:
    """Main thread, at Start: "Smooth Normals Across Seams"."""
    CONFIG["enabled"] = bool(enabled)


def wanted(payload) -> bool:
    """A triangle mesh with no normals of its own (points, splats and voxels never)."""
    if not CONFIG["enabled"] or not isinstance(payload, dict):
        return False
    if payload.get("normals") is not None or payload.get("corner_normals") is not None:
        return False                         # the file's own (per vertex, or per corner after tileset.weld)
    for flag in ("points", "splats", "voxel", "voxel_grid"):
        if payload.get(flag) is not None and payload.get(flag) is not False:
            return False
    V, F = payload.get("verts"), payload.get("faces")
    return V is not None and F is not None and len(F) > 0 and len(V) > 0


def prepare(payload) -> None:
    """Worker thread: ``payload["corner_normals"]`` (F*3, 3) float32 when wanted. Never raises."""
    try:
        if wanted(payload):
            payload["corner_normals"] = corner_normals(payload["verts"], payload["faces"])
    except Exception as e:                   # noqa: BLE001
        payload.pop("corner_normals", None)
        print(f"[3DTiles] seam normals: {e}")


def position_ids(V) -> np.ndarray:
    """(N,) int64: the same id for vertices on the same merge-grid cell (see the module docstring)."""
    P = np.asarray(V, np.float64)
    if not len(P):
        return np.zeros(0, np.int64)
    lo = P.min(0)
    ext = float((P.max(0) - lo).max())
    q = ext * 2.0 ** -QUANT_BITS if ext > 0 else 1.0
    K = np.rint((P - lo) / q).astype(np.int64)             # 0 .. 2**19
    key = (K[:, 0] << 42) | (K[:, 1] << 21) | K[:, 2]
    _, inv = np.unique(key, return_inverse=True)
    return inv.reshape(-1)


def _bincount3(idx, W, n):
    out = np.empty((n, 3), np.float64)
    for d in range(3):
        out[:, d] = np.bincount(idx, weights=W[:, d], minlength=n)
    return out


def corner_normals(V, F, sharp_deg: float = SHARP_DEG) -> np.ndarray:
    """(F*3, 3) float32 unit normals, corner c = face c // 3, its corner c % 3. The Native Tile Helpers' C version
    when it is in use (``tile_native``: within one quantisation step), else numpy."""
    from . import tile_native
    if tile_native.on():
        return tile_native.corner_normals(V, F, sharp_deg)
    return _corner_normals_numpy(V, F, sharp_deg)


def _corner_normals_numpy(V, F, sharp_deg: float = SHARP_DEG) -> np.ndarray:
    F = np.asarray(F, np.int64).reshape(-1, 3)
    P = np.asarray(V, np.float64)
    n_c = F.size
    if not n_c:
        return np.zeros((0, 3), np.float32)
    fr64 = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])  # 2 * area * unit normal
    ln = np.sqrt(np.einsum("ij,ij->i", fr64, fr64))
    fn = (fr64 / np.where(ln > 0, ln, 1.0)[:, None]).astype(np.float32)   # zero for degenerate faces
    fr = fr64.astype(np.float32)
    cos = np.float32(np.cos(np.radians(sharp_deg)))

    pid = position_ids(P)[F.reshape(-1)]
    order = np.argsort(pid, kind="stable")
    sp = pid[order]
    starts = np.flatnonzero(np.r_[True, sp[1:] != sp[:-1]])
    sizes = np.diff(np.r_[starts, n_c])
    cf = order // 3                                         # face of each sorted corner
    fnc, frc = fn[cf], fr[cf]                               # per sorted corner
    out = np.zeros((n_c, 3), np.float32)                    # in sorted order

    # positions with up to GROUP_CAP corners, batched by corner count: for k corners, a (k x k) matrix of
    # "face j within the angle of face i", times the k area-weighted normals
    one = sizes == 1
    out[starts[one]] = frc[starts[one]]
    for size in np.unique(sizes[(sizes > 1) & (sizes <= GROUP_CAP)]):
        size = int(size)
        g = starts[sizes == size]
        step = max(1, CHUNK_PAIRS // (size * size))
        for a in range(0, len(g), step):
            idx = g[a:a + step, None] + np.arange(size)
            nrm = fnc[idx]
            near = (np.matmul(nrm, nrm.transpose(0, 2, 1)) > cos).astype(np.float32)
            out[idx] = np.matmul(near, frc[idx])

    # larger positions (fans, degenerate tiles): the faces within the angle of the position's area-weighted
    # direction share their sum, the others keep their own normal
    big_g = np.flatnonzero(sizes > GROUP_CAP)
    if len(big_g):
        gid = np.repeat(np.arange(len(starts)), sizes)
        big = (sizes > GROUP_CAP)[gid]
        gb = gid[big]
        n_g = len(starts)
        gdir = _bincount3(gb, frc[big], n_g)
        gdir /= np.maximum(np.linalg.norm(gdir, axis=1), 1e-300)[:, None]
        near = np.einsum("ij,ij->i", fnc[big], gdir[gb]) > cos
        gsum = _bincount3(gb[near], frc[big][near], n_g)
        out[big] = np.where(near[:, None], gsum[gb], frc[big])

    # degenerate faces (and anything left at zero): the position's area-weighted normal, else +Z
    ln = np.einsum("ij,ij->i", out, out)
    weak = ln <= 1e-30
    if weak.any():
        gid = np.repeat(np.arange(len(starts)), sizes)
        allsum = _bincount3(gid, frc, len(starts))
        out[weak] = allsum[gid[weak]]
        ln = np.einsum("ij,ij->i", out, out)
        still = ln <= 1e-30
        out[still] = (0.0, 0.0, 1.0)
        ln[still] = 1.0
    out /= np.sqrt(ln)[:, None]
    res = np.empty((n_c, 3), np.float32)
    res[order] = np.rint(out * NORMAL_QUANT) / NORMAL_QUANT
    return res


def split_vertices(F, corner_nrm):
    """For a file with one normal per vertex: (source vertex per new vertex, new faces (F,3) int32, normal per
    new vertex). A vertex is copied once for each distinct normal (exact float match) among its corners."""
    from .weld import _group_ids
    F = np.asarray(F).reshape(-1, 3)
    cv = F.reshape(-1).astype(np.int64)
    N = np.ascontiguousarray(np.asarray(corner_nrm, np.float32) + np.float32(0.0))
    b = N.view(np.uint32).astype(np.int64)
    ids = _group_ids((b[:, 1] << 32) | b[:, 2], (cv << 32) | b[:, 0])
    n_new = int(ids.max()) + 1 if len(ids) else 0
    rep = np.empty(n_new, np.int64)
    rep[ids[::-1]] = np.arange(len(ids))[::-1]                # the first corner of each new vertex
    return cv[rep], ids.reshape(-1, 3).astype(np.int32), np.asarray(corner_nrm, np.float32)[rep]
