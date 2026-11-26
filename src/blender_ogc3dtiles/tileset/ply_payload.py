"""PLY files for tiles built by Geometry Nodes (experimental, no bpy).

With "Build tiles with Geometry Nodes (PLY)" on, a plain triangle-mesh payload is written to a binary PLY file,
and the tile object gets an empty mesh plus a Geometry Nodes modifier whose Import PLY node reads that file:
the mesh is then built by Blender's C++ importer during depsgraph evaluation (on all cores) instead of by
``foreach_set`` / ``validate`` / ``set_sharp_from_angle`` on the main thread.

``prepare`` runs at the end of ``finalize_payload``, on the worker that decoded the tile (download threads for
the Python backend, cesium-native's load threads for the native one), once ``configure`` turned it on. It writes
the file and leaves ``ply_path`` in the payload; ``io.build_tile_from_payload`` then only creates the object.

What the file holds (vertex element, float32): x y z (already recentred on the float64 centroid), nx ny nz when
the tile has normals (imported as custom normals), s t (per-vertex UV, imported as the ``UVMap`` corner
attribute), red green blue alpha (vertex colours: the importer reads them as sRGB, so they are written
sRGB-encoded and come back linear), ogc3d_mat (material slot, imported as a float point attribute that the node
group turns into Set Material selections).
"""
from __future__ import annotations

import itertools
import os

import numpy as np

MAX_MATERIALS = 8           # node group variants: one Set Material per slot
MAT_ATTR = "ogc3d_mat"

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
    for extra in ("features", "vertex_columns", "texels", "overlay_uvs"):
        if payload.get(extra):
            return extra                     # read later from obj.data by other features, not carried by PLY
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
    """Per-loop values (n_f*3, k) as per-vertex ones, or None when a vertex has two different values (a seam)."""
    idx = F.reshape(-1)
    out = np.zeros((n_v, loop_values.shape[1]), np.float32)
    out[idx] = loop_values
    if not np.array_equal(out[idx], loop_values):
        return None
    return out


def _linear_to_srgb(c):
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(np.maximum(c, 0.0), 1.0 / 2.4) - 0.055)


def write(payload: dict, path: str):
    """Write the payload's PLY file. Returns a dict for the builder (path, counts, flags, bounds) or None when
    the payload has to take the mesh path after all (UV or material seams)."""
    V = np.ascontiguousarray(payload["verts"], dtype=np.float32)
    F = np.ascontiguousarray(payload["faces"], dtype=np.int32).reshape(-1, 3)
    n_v, n_f = len(V), len(F)
    props = [("x", V[:, 0]), ("y", V[:, 1]), ("z", V[:, 2])]
    nrm = payload.get("normals")
    has_normals = nrm is not None and len(nrm) == n_v
    if has_normals:
        N = np.asarray(nrm, np.float32)
        props += [("nx", N[:, 0]), ("ny", N[:, 1]), ("nz", N[:, 2])]
    uvs = payload.get("uvs")
    if uvs is not None:
        uv_v = _per_vertex(np.asarray(uvs, np.float32).reshape(-1, 2), F, n_v)
        if uv_v is None:
            return None
        props += [("s", uv_v[:, 0]), ("t", uv_v[:, 1])]
    cols = payload.get("colors")
    if cols is not None and len(cols) == n_v:
        C = np.asarray(cols, np.float32)
        rgb = _linear_to_srgb(C[:, :3]).astype(np.float32)
        a = C[:, 3] if C.shape[1] > 3 else np.ones(n_v, np.float32)
        props += [("red", rgb[:, 0]), ("green", rgb[:, 1]), ("blue", rgb[:, 2]), ("alpha", a)]
    n_mat = len(payload.get("materials") or [])
    fm = payload.get("face_mat")
    if n_mat > 1 and fm is not None and len(fm) == n_f:
        mv = _per_vertex(np.asarray(fm, np.float32).reshape(-1, 1).repeat(3, 0), F, n_v)
        if mv is None:
            return None                      # a vertex shared by faces of two materials
        props.append((MAT_ATTR, mv[:, 0]))
    vert = np.empty(n_v, dtype=[(name, "<f4") for name, _ in props])
    for name, values in props:
        vert[name] = values
    face = np.empty(n_f, dtype=[("n", "u1"), ("i", "<i4", (3,))])
    face["n"] = 3
    face["i"] = F
    header = ("ply\nformat binary_little_endian 1.0\n"
              f"element vertex {n_v}\n" + "".join(f"property float {name}\n" for name, _ in props)
              + f"element face {n_f}\nproperty list uchar int vertex_indices\nend_header\n")
    with open(path, "wb") as fh:
        fh.write(header.encode("ascii"))
        fh.write(vert.tobytes())
        fh.write(face.tobytes())
    lo, hi = (V.min(0), V.max(0)) if n_v else (np.zeros(3, np.float32), np.zeros(3, np.float32))
    return {"path": path, "n_v": n_v, "n_f": n_f, "normals": bool(has_normals),
            "materials": max(n_mat, 0), "bounds": (lo.tolist(), hi.tolist())}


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
