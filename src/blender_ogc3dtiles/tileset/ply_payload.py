"""PLY files for tiles built by Geometry Nodes (experimental, no bpy).

With "Build tiles with Geometry Nodes (PLY)" on, a plain triangle-mesh payload is written to a binary PLY file,
and the tile object gets an empty mesh plus a Geometry Nodes modifier whose Import PLY node reads that file:
the mesh is then built by Blender's C++ importer during depsgraph evaluation (on all cores) instead of by
``foreach_set`` / ``validate`` / ``set_sharp_from_angle`` on the main thread.

``prepare`` runs at the end of ``finalize_payload``, on the worker that decoded the tile (download threads for
the Python backend, cesium-native's load threads for the native one), once ``configure`` turned it on. It writes
the file and leaves ``ply_path`` in the payload; ``io.build_tile_from_payload`` then only creates the object.

What the file holds (vertex element, float32): x y z (already recentred on the float64 centroid), nx ny nz when
the tile has normals (imported as custom normals; with ``corner_normals`` from ``seam_normals`` a vertex is
written once per distinct normal among its corners, the faces pointing at the copies, and the normal is
written as ogc3d_nx ogc3d_ny ogc3d_nz, set as free normals by the node group), s t (per-vertex UV, imported as the ``UVMap`` corner
attribute), red green blue alpha (vertex colours: the importer reads them as sRGB, so they are written
sRGB-encoded and come back linear), ogc3d_mat (material slot, imported as a float point attribute that the node
group turns into Set Material selections), ogc3d_ov<id>_u ogc3d_ov<id>_v per raster overlay (the cesium-native
overlay coordinates, per vertex: the node group stores them as the ``_CESIUMOVERLAY_<id>`` UV map).
"""
from __future__ import annotations

import itertools
import os

import numpy as np

MAX_MATERIALS = 8           # node group variants: one Set Material per slot
MAT_ATTR = "ogc3d_mat"
FREE_NORMAL_ATTRS = ["ogc3d_nx", "ogc3d_ny", "ogc3d_nz"]     # seam normals, set as free normals by the node group

WELD_ATTR = "ogc3d_weld"      # 1 on the copies the node group's Merge by Distance joins (tileset.weld)


def overlay_attrs(tid) -> list:
    """The two per-vertex PLY properties of a raster overlay's texture coordinates (id ``tid``)."""
    return [f"ogc3d_ov{int(tid)}_u", f"ogc3d_ov{int(tid)}_v"]

CONFIG = {"enabled": False, "dir": None}
_counter = itertools.count(1)


def configure(enabled: bool, folder) -> None:
    """Main thread, at Start: whether workers write PLY files, and where."""
    CONFIG["dir"] = folder if enabled else None
    CONFIG["enabled"] = bool(enabled and folder)


def new_path() -> str:
    """A file name no other tile build uses (the importer is given a path; one per build, never reused)."""
    return os.path.join(CONFIG["dir"], f"t{os.getpid()}_{next(_counter)}.ply")


def ineligible(payload: dict):
    """None when the payload can be built from a PLY file, else why not (it then takes the numpy mesh path)."""
    V, F = payload.get("verts"), payload.get("faces")
    if V is None or F is None or len(F) == 0:
        return "no faces"
    for flag in ("points", "splats", "voxel", "voxel_grid"):
        if payload.get(flag) is not None and payload.get(flag) is not False:
            return flag
    for extra in ("features", "vertex_columns", "texels"):
        if payload.get(extra):
            return extra                     # read later from obj.data by other features, not carried by PLY
    ov = payload.get("overlay_uvs")
    if ov:                                   # raster overlays: carried as per-vertex properties (overlay_attrs)
        vov = payload.get("vert_overlay_uvs") or {}
        if set(vov) != set(ov) or any(len(v) != len(V) for v in vov.values()):
            return "overlay_uvs"
    n_v, n_f = len(V), len(F)
    uvs = payload.get("uvs")
    if uvs is not None and len(uvs) != n_f * 3:
        return "uv count"
    nrm = payload.get("normals")
    if nrm is not None and len(nrm) != n_v:
        nrm = None                           # the mesh path ignores them too
    cols = payload.get("colors")
    if cols is not None and len(cols) == n_v:
        c = np.asarray(cols)
        if c.ndim != 2 or c.shape[1] < 3 or not (np.isfinite(c).all() and c.min() >= 0.0 and c.max() <= 1.0):
            return "colour range"
    n_mat = len(payload.get("materials") or [])
    if n_mat > MAX_MATERIALS:
        return "materials"
    fm = payload.get("face_mat")
    if fm is not None and len(fm) == n_f and len(fm) and int(np.max(fm)) >= max(n_mat, 1):
        return "material index"
    return None


def _per_vertex(loop_values, F, n_v):
    """Per-loop values (n_f*3, k) as per-vertex ones, or None when a vertex has two different values (a seam).
    Only for payloads without ``vert_uvs`` (both producers give it): the check costs ~2 ms per 20k faces."""
    idx = F.reshape(-1)
    out = np.zeros((n_v, loop_values.shape[1]), np.float32)
    out[idx] = loop_values
    if not np.array_equal(out[idx], loop_values):
        return None
    return out


def _linear_to_srgb(c):
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(np.maximum(c, 0.0), 1.0 / 2.4) - 0.055)


def _face_block(F):
    """The face element as bytes: (uchar 3, int32 a, b, c) per face, 13 bytes, unaligned: two numpy
    assignments into one buffer (no Python loop, no structured dtype; numpy releases the GIL for them).
    No per-thread cache: cesium-native's load threads get a fresh Python thread state for each call, and
    a threading.local cleared with it crashed CPython 3.13."""
    n = len(F)
    buf = np.empty(n * 13, np.uint8)
    buf[0::13] = 3
    np.ndarray((n, 3), dtype="<i4", buffer=buf, offset=1, strides=(13, 4))[...] = F
    return buf


def write(payload: dict, path: str):
    """Write the payload's PLY file. Returns a dict for the builder (path, counts, flags, bounds) or None when
    the payload has to take the mesh path after all (UV or material seams)."""
    V = payload["verts"]
    F = np.asarray(payload["faces"])
    if F.dtype != np.int32 or F.ndim != 2:
        F = F.astype(np.int32).reshape(-1, 3)
    n_v, n_f = len(V), len(F)
    # per-vertex values first (UV, colour, material), on the payload's vertices
    uv_v = None
    if payload.get("uvs") is not None:
        uv_v = payload.get("vert_uvs")
        if uv_v is None or len(uv_v) != n_v:
            uv_v = _per_vertex(np.asarray(payload["uvs"], np.float32).reshape(-1, 2), F, n_v)
            if uv_v is None:
                return None
    rgba = None
    c = payload.get("colors")
    if c is not None and len(c) == n_v:
        C = np.asarray(c, np.float32)
        rgba = np.ones((n_v, 4), np.float32)
        rgba[:, :3] = _linear_to_srgb(C[:, :3])
        if C.shape[1] > 3:
            rgba[:, 3] = C[:, 3]
    mv = None
    n_mat = len(payload.get("materials") or [])
    fm = payload.get("face_mat")
    if n_mat > 1 and fm is not None and len(fm) == n_f:
        fm = np.asarray(fm, np.float32)
        mv = np.zeros(n_v, np.float32)
        for k in range(3):
            mv[F[:, k]] = fm
        if not (mv[F] == fm[:, None]).all():
            return None                      # a vertex shared by faces of two materials
    weld = payload.get("weld")
    wmask = None
    merge = False
    has_weld = weld is not None and len(weld["mergeable"]) == n_v
    if has_weld:
        merge = int(weld.get("merged", 1)) > 0          # copies to join at all (most terrain tiles have none)
        if merge:
            wmask = np.asarray(weld["mergeable"], np.float32)    # the copies the Merge by Distance joins
    nrm = payload.get("normals")
    has_normals = nrm is not None and len(nrm) == n_v
    cn = payload.get("corner_normals")
    if not has_normals and cn is not None and len(cn) == n_f * 3:
        # corner normals ("Smooth Normals Across Seams"): one vertex per distinct normal among its corners
        from .seam_normals import split_vertices
        src, F, nrm = split_vertices(F, cn)
        V = np.asarray(V)[src]
        uv_v = uv_v[src] if uv_v is not None else None
        rgba = rgba[src] if rgba is not None else None
        mv = mv[src] if mv is not None else None
        wmask = wmask[src] if wmask is not None else None
        n_v, has_normals = len(V), "free"
    else:
        src = None
    names = ["x", "y", "z"]
    cols = [(0, 3, V)]
    if has_normals:
        # the file's normals: nx ny nz, which Import PLY turns into custom normals (encoded per corner fan, as
        # the mesh path's normals_split_custom_set_from_vertices does). Ours: plain attributes that the node
        # group sets as free normals, exactly as the mesh path's custom_normal attribute holds them
        names += FREE_NORMAL_ATTRS if has_normals == "free" else ["nx", "ny", "nz"]
        cols.append((len(names) - 3, 3, nrm))
    if uv_v is not None:
        names += ["s", "t"]
        cols.append((len(names) - 2, 2, uv_v))
    if rgba is not None:
        names += ["red", "green", "blue", "alpha"]
        cols.append((len(names) - 4, 4, rgba))
    if mv is not None:
        names.append(MAT_ATTR)
        cols.append((len(names) - 1, 1, mv[:, None]))
    if wmask is not None:
        names.append(WELD_ATTR)
        cols.append((len(names) - 1, 1, wmask[:, None]))
    overlays = sorted((payload.get("vert_overlay_uvs") or {}).items()) if payload.get("overlay_uvs") else []
    for tid, ouv in overlays:              # raster overlay coordinates: the node group makes them UV maps
        names += overlay_attrs(tid)
        cols.append((len(names) - 2, 2, np.asarray(ouv, np.float32)[src] if src is not None else ouv))
    vert = np.empty((n_v, len(names)), np.float32)      # one contiguous block, written as is
    for at, width, values in cols:
        vert[:, at:at + width] = values
    header = ("ply\nformat binary_little_endian 1.0\n"
              f"element vertex {n_v}\n" + "".join(f"property float {name}\n" for name in names)
              + f"element face {n_f}\nproperty list uchar int vertex_indices\nend_header\n")
    with open(path, "wb") as fh:
        fh.write(header.encode("ascii"))
        vert.tofile(fh)
        _face_block(F).tofile(fh)
    if n_v:
        lo, hi = vert[:, :3].min(0).tolist(), vert[:, :3].max(0).tolist()
    else:
        lo = hi = [0.0, 0.0, 0.0]
    return {"path": path, "n_v": n_v, "n_f": n_f, "normals": has_normals if has_normals == "free" else bool(has_normals),
            "materials": max(n_mat, 0), "bounds": (lo, hi),
            "weld": float(weld["dist"]) if has_weld else None, "merge": merge,
            "overlays": tuple(int(t) for t, _ in overlays)}


def prepare(payload: dict) -> None:
    """Worker thread: write the PLY of an eligible payload (when configured). Never raises."""
    if not CONFIG["enabled"] or not isinstance(payload, dict):
        return
    try:
        if ineligible(payload) is not None:
            return
        info = write(payload, new_path())
        if info is not None:
            payload["ply"] = info
    except Exception as e:                   # noqa: BLE001 (a full /dev/shm, a folder removed by Clear)
        payload.pop("ply", None)
        print(f"[3DTiles] PLY write failed: {e}")
