"""Shared vertices within one tile: the tile's topology as Blender wants it (no bpy; worker threads).

Where the duplicate vertices come from: glTF attributes are per vertex, so a file splits a point into copies
wherever any attribute differs there: texture-atlas seams (UVs), hard edges (normals), primitive boundaries
(one primitive per material). Draco and meshopt keep the file's vertices as they are, and our extraction
(``native_mesh`` / ``gltf_payload``) concatenates the primitives and keeps their vertices, so a tile reached
Blender cut into islands: smooth shading averaged each copy's side only, and anything per vertex treated one
point as several. Blender keeps UVs per face corner and materials per face, so the copies are not needed.

``prepare`` (in ``finalize_payload``, the shared tail of both payload builders, before the seam normals and
the PLY file) builds the tile's topology: one vertex per distinct position, by exact float matching of the
transformed, centred float32 positions (seam copies are bit-identical: the same source value through the
same transform). No tolerance: on the synthetic tilesets and the CesiumGS samples, matching on a grid of
extent * 2**-19 shares exactly the same vertices. The payload's per-vertex arrays stay at full size so both
mesh paths start from the same data; ``payload["weld"]`` adds:

* ``rep`` (M,) the source vertex of each shared vertex, ``faces`` (F,3) the faces on them: the numpy mesh
  path writes these;
* ``mergeable`` (N,) bool: the PLY path writes the copies and its node group joins the mergeable ones with a
  Merge by Distance of distance 0 (exact matches only). Blender's PLY importer reads no face or per-corner
  properties (tested on 5.3: a ``texcoord`` face list, per-face u0 v0 .. v2 floats, a face float), so a PLY
  file cannot carry UVs per corner and the join has to follow the import. Same result as the mesh path.

Corner data: UVs (``uvs``, ``overlay_uvs``) and materials (``face_mat``) are per corner and per face already.
The file's own normals become corner normals (``corner_normals`` = the normal of each corner's source
vertex; custom normals in both paths), so the hard edges its copies stood for stay. Faces on one position
twice (zero area) are dropped. Copies with different vertex colours are not shared: that position keeps its
copies in both paths (documented choice: colours stay per vertex). Payloads with feature IDs, metadata
columns or texels, points, splats and voxels are never touched.

Preference "Share Vertices Within Tiles" (on by default); off is the gnply.4 behaviour.
"""
from __future__ import annotations

import numpy as np

CONFIG = {"enabled": False}


def configure(enabled: bool) -> None:
    """Main thread, at Start."""
    CONFIG["enabled"] = bool(enabled)


def wanted(payload) -> bool:
    if not CONFIG["enabled"] or not isinstance(payload, dict):
        return False
    for flag in ("points", "splats", "voxel", "voxel_grid"):
        if payload.get(flag) is not None and payload.get(flag) is not False:
            return False
    for extra in ("features", "vertex_columns", "texels"):
        if payload.get(extra):
            return False
    V, F = payload.get("verts"), payload.get("faces")
    return V is not None and F is not None and len(F) > 0 and len(V) > 1


def prepare(payload) -> None:
    """Worker thread: the shared vertices (see the module docstring). Never raises."""
    try:
        if wanted(payload):
            _apply(payload)
    except Exception as e:                   # noqa: BLE001
        payload.pop("weld", None)
        print(f"[3DTiles] shared vertices: {e}")


def _group_ids(*keys) -> np.ndarray:
    """(N,) id per distinct tuple of the int64 key columns (last key most significant): a lexsort, which
    releases the GIL, instead of np.unique on a void view, which holds it for the whole sort."""
    order = np.lexsort(keys)
    diff = np.zeros(len(order), bool)
    diff[0] = True
    for k in keys:
        sk = k[order]
        diff[1:] |= sk[1:] != sk[:-1]
    ids = np.empty(len(order), np.int64)
    ids[order] = np.cumsum(diff) - 1
    return ids


def position_keys(V) -> np.ndarray:
    """(N,) id per distinct float32 position (exact match; -0.0 and 0.0 are one)."""
    P = np.ascontiguousarray(np.asarray(V, np.float32).reshape(-1, 3) + np.float32(0.0))
    b = P.view(np.uint32).astype(np.int64)
    return _group_ids(b[:, 2], (b[:, 0] << 32) | b[:, 1])


def plan(V, F, extra=None):
    """(kept-face mask, rep, faces on the shared vertices, mergeable mask). The Native Tile Helpers' C version
    when it is in use (``tile_native``, bit-identical), else numpy."""
    if extra is None:
        from . import tile_native
        if tile_native.on():
            return tile_native.weld_plan(V, F)
    return _plan_numpy(V, F, extra)


def _plan_numpy(V, F, extra=None):
    F = np.asarray(F, np.int64).reshape(-1, 3)
    n = len(V)
    pid = position_keys(V)
    n_pos = int(pid.max()) + 1
    order = np.argsort(pid, kind="stable")
    sp = pid[order]
    starts = np.flatnonzero(np.r_[True, sp[1:] != sp[:-1]])
    first = np.empty(n_pos, np.int64)
    first[sp[starts]] = order[starts]                       # the first copy at each position
    head = first[pid]
    mergeable = np.ones(n, bool)
    if extra is not None:
        E = np.ascontiguousarray(extra)
        differ = (E != E[head]).reshape(n, -1).any(1)
        if differ.any():
            bad = np.zeros(n_pos, bool)
            bad[pid[differ]] = True
            mergeable = ~bad[pid]
    target = np.where(mergeable, head, np.arange(n))
    rep, wid = np.unique(target, return_inverse=True)
    c = pid[F]
    keep = (c[:, 0] != c[:, 1]) & (c[:, 1] != c[:, 2]) & (c[:, 0] != c[:, 2])
    wfaces = wid.reshape(-1)[F[keep]].astype(np.int32)
    return keep, rep.astype(np.int32), wfaces, mergeable


def _apply(payload) -> None:
    V, F = payload["verts"], np.asarray(payload["faces"])
    n_v, n_f = len(V), len(F)
    cols = payload.get("colors")
    extra = np.asarray(cols, np.float32).reshape(n_v, -1) if cols is not None and len(cols) == n_v else None
    keep, rep, wfaces, mergeable = plan(V, F, extra)
    nrm = payload.get("normals")
    if nrm is not None and len(nrm) == n_v:
        # the file's normals, per corner from now on (the hard edges its copies stood for stay)
        payload["corner_normals"] = np.ascontiguousarray(np.asarray(nrm, np.float32)[F[keep].reshape(-1)])
        payload["normals"] = None
    if not keep.all():
        payload["faces"] = np.ascontiguousarray(F[keep])
        fm = payload.get("face_mat")
        if fm is not None and len(fm) == n_f:
            payload["face_mat"] = np.asarray(fm)[keep]
        uvs = payload.get("uvs")
        if uvs is not None and len(uvs) == n_f * 3:
            u = np.asarray(uvs)
            payload["uvs"] = u.reshape(n_f, 3, -1)[keep].reshape(-1, u.shape[-1])
        ov = payload.get("overlay_uvs")
        if ov:
            payload["overlay_uvs"] = {k: (np.asarray(u).reshape(n_f, 3, -1)[keep].reshape(-1, np.asarray(u).shape[-1])
                                          if len(u) == n_f * 3 else u) for k, u in ov.items()}
    payload["weld"] = {"rep": rep, "faces": wfaces, "mergeable": mergeable, "dist": 0.0,
                       "merged": int(n_v - len(rep)), "dropped": int(n_f - int(keep.sum()))}
