"""Mesh arrays for pooled mesh tiles (no bpy; worker threads).

A photogrammetry tile (a textured triangle mesh without normals of its own: Google Photorealistic 3D Tiles and
most others) is written straight into the mesh of a pooled object on the main thread (``io``, "pooled mesh
tiles"): positions, corner vertices, edges, corner edges, UVs and corner normals go in as attribute arrays, one
memcpy each (~0.5 ms for 3,600 vertices on the main thread, where ``vertices.foreach_set("co")`` /
``loops.foreach_set`` cost ~2 ms and ``update(calc_edges=True)`` another ~1 ms). Everything that takes time is
done here, on the worker that decoded the tile:

* the shared vertices (``tileset.weld``: one vertex per position, so smooth normals and Merge by Distance are
  not needed in Blender),
* the corner normals (``tileset.seam_normals``: area-weighted across UV seams, creases above SHARP_DEG kept),
* the edges: one per distinct vertex pair, and for each corner the edge from its vertex to the next corner's,
  which is what Blender's ``.edge_verts`` and ``.corner_edge`` hold (so ``Mesh.update`` need not compute them).
* the normals per vertex (gnply.16, POINT_NORMALS): a vertex is copied only where its corners' normals differ
  (creases sharper than SHARP_DEG, the skirt), and ``custom_normal`` goes on the point domain, one normal per
  vertex instead of one per corner: the same normal at every corner (bit-identical shading), ~12 % fewer bytes
  per tile in Blender (1.83 -> 1.61 MB RSS per shown tile, measured), ~10 % more vertices. The GPU buffers are per
  corner either way, so neither the first draw nor the GPU memory changes (measured).

The tile then has no modifier: it evaluates in microseconds, costs the depsgraph about a third of what a
Geometry Nodes tile costs on every evaluation, and a parked tile comes back without re-importing anything.
"""
from __future__ import annotations

import numpy as np

CONFIG = {"enabled": False}
POINT_NORMALS = True        # custom_normal on the point domain, vertices split only where corner normals differ


def configure(enabled: bool) -> None:
    """Main thread, at Start: "Pooled mesh tiles"."""
    CONFIG["enabled"] = bool(enabled)


def eligible(payload) -> bool:
    """A textured triangle mesh with no normals of its own, one material, nothing else on it (the pooled
    objects have one textured material and no modifier)."""
    if not CONFIG["enabled"] or not isinstance(payload, dict):
        return False
    from . import seam_normals
    if not seam_normals.CONFIG["enabled"]:
        return False                         # its shading comes from the worker's corner normals
    V, F = payload.get("verts"), payload.get("faces")
    if V is None or F is None or len(F) == 0 or len(V) == 0:
        return False
    if payload.get("normals") is not None:
        return False                         # terrain and others with their own normals: not this path
    for flag in ("points", "splats", "voxel", "voxel_grid", "features", "texels"):
        if payload.get(flag):
            return False
    if payload.get("colors") is not None or payload.get("overlay_uvs") or payload.get("vertex_columns"):
        return False
    mats = payload.get("materials") or []
    if len(mats) != 1 or mats[0].get("image") is None:
        return False
    uvs = payload.get("uvs")
    return uvs is not None and len(uvs) == len(F) * 3


def edges_of(corner_vert: np.ndarray, n_f: int):
    """(edge_verts (E,2) int32, corner_edge (n_f*3,) int32) of a triangle mesh: corner c's edge joins its vertex
    and the next corner's vertex of the same face."""
    cv = corner_vert.reshape(n_f, 3).astype(np.int64)
    a = cv.ravel()
    b = np.roll(cv, -1, axis=1).ravel()
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    key = lo * (int(cv.max()) + 1 if cv.size else 1) + hi
    uniq, inv = np.unique(key, return_inverse=True)
    n = int(cv.max()) + 1 if cv.size else 1
    ev = np.column_stack([uniq // n, uniq % n]).astype(np.int32)
    return ev, inv.astype(np.int32)


def prepare(payload) -> None:
    """Worker thread: payload["mesh_arrays"] for an eligible payload (after weld and seam normals ran). Never
    raises; without it the tile takes another path."""
    try:
        if not eligible(payload):
            return
        V = np.asarray(payload["verts"], np.float32)
        F = np.asarray(payload["faces"], np.int64).reshape(-1, 3)
        weld = payload.get("weld")
        if weld is not None and len(weld["faces"]) == len(F):
            V = V[np.asarray(weld["rep"], np.int64)]
            F = np.asarray(weld["faces"], np.int64).reshape(-1, 3)
        n_f = len(F)
        cn = payload.get("corner_normals")
        vn = None
        if POINT_NORMALS and cn is not None and len(cn) == n_f * 3:
            from .seam_normals import split_vertices
            src, F, vn = split_vertices(F, cn)              # a copy per distinct normal of a vertex's corners
            V = V[src]
            cn = None
        cv = np.ascontiguousarray(np.asarray(F).ravel(), np.int32)
        ev, ce = edges_of(cv, n_f)
        arr = {"pos": np.ascontiguousarray(V, np.float32).ravel(), "n_v": len(V), "n_f": n_f,
               "corner_vert": cv, "edge_verts": np.ascontiguousarray(ev).ravel(), "n_e": len(ev),
               "corner_edge": np.ascontiguousarray(ce),
               "loop_start": np.arange(0, n_f * 3, 3, dtype=np.int32),
               "uv": np.ascontiguousarray(payload["uvs"], np.float32).ravel(),
               "cn": (np.ascontiguousarray(cn, np.float32).ravel()
                      if cn is not None and len(cn) == n_f * 3 else None),
               "vn": None if vn is None else np.ascontiguousarray(vn, np.float32).ravel()}
        payload["mesh_arrays"] = arr
    except Exception as e:                   # noqa: BLE001
        payload.pop("mesh_arrays", None)
        print(f"[3DTiles] mesh arrays: {e}")
