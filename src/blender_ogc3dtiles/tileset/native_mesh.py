"""
tileset/native_mesh.py — worker-side extraction of a cesium-native glTF Model
into plain numpy arrays, so the main thread can build Blender meshes directly
with ``foreach_set`` instead of re-serialising a GLB and running
``bpy.ops.import_scene.gltf`` (slower, and it needs a temp file; see the
architecture page for measurements).

No bpy here: this runs on cesium-native's worker threads.  The payload is
consumed by ``io.build_tile_from_payload`` on the main thread.

Payload layout
--------------
{
  "verts":  (N,3) float32  — Blender Z-up, node transforms applied
  "normals": (N,3) float32 or None
  "faces":  (F,3) int32    — triangle vertex indices (empty for point clouds)
  "uvs":    (F*3,2) float32 or None  — per-loop, v flipped for Blender
  "colors": (N,4) float32 or None   — vertex colours (point clouds)
  "face_mat": (F,) int32   — material slot per face
  "points": bool           — True when every primitive is POINTS
  "materials": [ {name, base_color, image: int|None, double_sided, unlit} ]
  "images": [ {name, kind: 'file'|'rgba', data: bytes, width, height} ]
  "instance_matrices": (I,4,4) float32 or absent — EXT_mesh_gpu_instancing: the mesh is drawn once per
                       instance, at offset + matrix · vertex (``io`` builds it with Geometry Nodes)
  "instance_part":     (I,) int32 or absent — a tile of several parts (instanced nodes beside each other or
                       beside plain ones): the part each instance draws
  "vertex_part":       (V,) int32 or absent — and the part of each vertex (``io`` splits the mesh by it)
  "instance_features": per-instance features (as "features", one row per instance) or absent
}
"""
from __future__ import annotations

import itertools
import math
import os
import sys
import tempfile
import time

import numpy as np

from . import feature_meta

_MODE_POINTS = 0
_MODE_TRIANGLES = 4
_MODE_TRIANGLE_STRIP = 5
_MODE_TRIANGLE_FAN = 6

# glTF (x, y, z) Y-up  →  Blender (x, -z, y) Z-up — same as Blender's importer
_YUP_TO_ZUP3 = np.array([[1.0, 0.0, 0.0],
                         [0.0, 0.0, -1.0],
                         [0.0, 1.0, 0.0]], dtype=np.float64)


def _val(x):
    return x() if callable(x) else x


def _as_array(view, dtype=None):
    if view is None:
        return None
    try:
        arr = np.asarray(view)
    except Exception:
        return None
    if arr.size == 0:
        return None
    return arr.astype(dtype, copy=False) if dtype is not None else arr


def _overlay_coords(cs, model, prim, n, missing=None):
    """(id, per-vertex uv) of the raster overlay coordinates cesium-native added to a
    primitive, computed from each vertex in the overlay's own projection. ``missing``
    collects the ids it couldn't read."""
    out = []
    for name, ai in prim.attributes.items():
        if not name.startswith(OVERLAY_UV_PREFIX):
            continue
        try:
            tid = int(name[len(OVERLAY_UV_PREFIX):])
        except ValueError:
            continue
        ouv = _as_array(cs.gltf.AccessorViewVec2(model, ai), np.float32)
        if ouv is not None and len(ouv) == n:
            out.append((tid, ouv))
        elif missing is not None:
            missing.add(tid)
    return out


def _strip_to_triangles(idx: np.ndarray) -> np.ndarray:
    if len(idx) < 3:
        return np.zeros((0, 3), np.int64)
    a, b, c = idx[:-2], idx[1:-1], idx[2:]
    tris = np.stack([a, b, c], axis=1)
    odd = np.arange(len(tris)) % 2 == 1
    tris[odd] = tris[odd][:, [1, 0, 2]]     # keep winding consistent
    return tris


def _fan_to_triangles(idx: np.ndarray) -> np.ndarray:
    if len(idx) < 3:
        return np.zeros((0, 3), np.int64)
    return np.stack([np.full(len(idx) - 2, idx[0]), idx[1:-1], idx[2:]], axis=1)


def _node_matrix(node) -> np.ndarray:
    """Row-major 4x4 local transform of a glTF node (matrix or TRS)."""
    m = list(node.matrix) if node.matrix is not None else []
    if len(m) == 16:
        M = np.array(m, dtype=np.float64).reshape(4, 4).T        # glTF matrix is column-major
        if not np.allclose(M, np.eye(4)):
            return M                                              # explicit matrix wins
    T = np.eye(4)
    t = list(node.translation) if node.translation is not None else []
    r = list(node.rotation) if node.rotation is not None else []
    s = list(node.scale) if node.scale is not None else []
    if len(s) == 3:
        T[0, 0], T[1, 1], T[2, 2] = s
    if len(r) == 4:
        x, y, z, w = r
        R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        T[:3, :3] = R @ T[:3, :3]
    if len(t) == 3:
        T[:3, 3] = t
    return T


def _iter_primitives(model, with_node=False):
    """Yield (primitive, world_transform_row_major) for the default scene, or (primitive, transform, node
    index) with ``with_node``. Done in Python because the binding's for_each_primitive_in_scene cannot
    hand the glm transform back to a Python callback."""
    nodes = list(model.nodes)
    meshes = list(model.meshes)
    if model.scenes and 0 <= (model.scene if model.scene is not None else 0) < len(model.scenes):
        roots = list(model.scenes[model.scene if model.scene is not None else 0].nodes)
    elif model.scenes:
        roots = list(model.scenes[0].nodes)
    else:
        # no scene: every node that is nobody's child is a root
        children = {c for n in nodes for c in (n.children or [])}
        roots = [i for i in range(len(nodes)) if i not in children]
    stack = [(i, np.eye(4)) for i in roots]
    seen = set()
    while stack:
        ni, parent_T = stack.pop()
        if ni < 0 or ni >= len(nodes) or ni in seen:
            continue
        seen.add(ni)
        node = nodes[ni]
        T = parent_T @ _node_matrix(node)
        mi = node.mesh if node.mesh is not None else -1
        if 0 <= mi < len(meshes):
            for prim in meshes[mi].primitives:
                yield (prim, T, ni) if with_node else (prim, T)
        for c in (node.children or []):
            stack.append((c, T))


# EXT_mesh_gpu_instancing (glTF 1.1 content, and what cesium-native turns an i3dm tile into): a node draws its
# mesh once per instance, at NodeGlobal · T · R · S of each instance.
INSTANCE_ATTRS = ("TRANSLATION", "ROTATION", "SCALE")
INSTANCE_FEATURE_PREFIX = "_FEATURE_ID_"


def node_instancing(node):
    """{attribute name: accessor index} of a node's EXT_mesh_gpu_instancing, or None."""
    ext = getattr(node, "ext_mesh_gpu_instancing", None)
    ext = ext() if callable(ext) else ext
    if ext is None:
        return None
    try:
        attrs = {str(k): int(v) for k, v in dict(ext.attributes).items()}
    except Exception:                               # noqa: BLE001
        return None
    return attrs if any(k in attrs for k in INSTANCE_ATTRS) else None


def instance_trs_matrices(t=None, r=None, s=None, n=None):
    """The instances' local matrices T · R · S, (N, 4, 4) float64 row-major, from their TRANSLATION (N, 3),
    ROTATION (N, 4 as x, y, z, w; renormalised: quantized ones are near unit) and SCALE (N, 3), each optional
    (identity where missing). ``n``: the count when every attribute is missing. None when the counts differ."""
    given = [a for a in (t, r, s) if a is not None]
    if given:
        counts = {len(a) for a in given}
        if len(counts) != 1:
            return None
        n = counts.pop()
    n = int(n or 0)
    M = np.zeros((n, 4, 4))
    M[:, 3, 3] = 1.0
    if r is not None:
        q = np.asarray(r, dtype=np.float64)[:, :4]
        length = np.sqrt((q * q).sum(axis=1))
        length[length == 0] = 1.0
        x, y, z, w = (q / length[:, None]).T
        M[:, 0, 0] = 1 - 2 * (y * y + z * z)
        M[:, 0, 1] = 2 * (x * y - z * w)
        M[:, 0, 2] = 2 * (x * z + y * w)
        M[:, 1, 0] = 2 * (x * y + z * w)
        M[:, 1, 1] = 1 - 2 * (x * x + z * z)
        M[:, 1, 2] = 2 * (y * z - x * w)
        M[:, 2, 0] = 2 * (x * z - y * w)
        M[:, 2, 1] = 2 * (y * z + x * w)
        M[:, 2, 2] = 1 - 2 * (x * x + y * y)
    else:
        M[:, 0, 0] = M[:, 1, 1] = M[:, 2, 2] = 1.0
    if s is not None:
        M[:, :3, :3] *= np.asarray(s, dtype=np.float64)[:, None, :3]      # R · diag(s): column j times s_j
    if t is not None:
        M[:, :3, 3] = np.asarray(t, dtype=np.float64)[:, :3]
    return M


def _instance_attribute(model, ai, ncomp):
    """An instance attribute as float32 (N, ncomp): floats as stored, normalized integers to -1..1 or 0..1."""
    arr = _raw_accessor(model, ai)
    if arr is None or arr.ndim != 2 or arr.shape[1] != ncomp:
        return None
    acc = model.accessors[ai]
    if acc.normalized and _enum_int(acc.component_type) in (5120, 5122):
        np.maximum(arr, -1.0, out=arr)
    return arr


def node_instance_matrices(model, attrs):
    """(N, 4, 4) float64 local matrices of a node's instances (``attrs`` from ``node_instancing``), or None
    when an attribute cannot be read."""
    got = {}
    for name, ncomp in (("TRANSLATION", 3), ("ROTATION", 4), ("SCALE", 3)):
        ai = attrs.get(name)
        if ai is None:
            continue
        arr = _instance_attribute(model, ai, ncomp)
        if arr is None:
            return None
        got[name] = arr
    if not got:
        return None
    return instance_trs_matrices(got.get("TRANSLATION"), got.get("ROTATION"), got.get("SCALE"))


_NO_GETTER = object()


def _instance_features(cs, model, node, attrs, n):
    """(per-instance feature ids, property table index) of an instanced node, or None. The node's
    EXT_instance_features names them: ``Node.ext_instance_features`` (binding branch ``batch/bindings``,
    December 2026), its first feature id with a property table, whose ``attribute`` is the n of the instances'
    ``_FEATURE_ID_n`` or None for the implicit ids (the instance index, what cesium-native writes for an i3dm
    batch table); a node the getter finds no extension on has none. Older wheels have no getter, so the ids
    are guessed when the model uses EXT_instance_features and has exactly one property table: the first
    ``_FEATURE_ID_n`` of the instances, or without one the instance index when the table has a row per
    instance."""
    names = sorted((k for k in attrs if k.startswith(INSTANCE_FEATURE_PREFIX)),
                   key=lambda k: int(k[len(INSTANCE_FEATURE_PREFIX):]) if k[len(INSTANCE_FEATURE_PREFIX):].isdigit()
                   else 1 << 30)
    ext = getattr(node, "ext_instance_features", _NO_GETTER)
    ext = ext() if callable(ext) else ext
    if ext is None:                                 # the binding has the getter and the node no extension
        return None
    if ext is not _NO_GETTER:
        for fid in ext.feature_ids:
            if fid.property_table is None or fid.property_table < 0:
                continue
            if fid.attribute is None or fid.attribute < 0:
                return np.arange(n, dtype=np.int64), int(fid.property_table)
            name = INSTANCE_FEATURE_PREFIX + str(int(fid.attribute))
            if name in attrs:
                names, table = [name], int(fid.property_table)
                break
        else:
            return None
    else:
        try:
            used = "EXT_instance_features" in list(model.extensions_used or [])
        except Exception:                           # noqa: BLE001
            used = False
        meta = getattr(model, "ext_structural_metadata", None)
        meta = meta() if callable(meta) else meta
        if not used or meta is None or len(meta.property_tables) != 1:
            return None
        table = 0
        if not names:
            if int(meta.property_tables[0].count) != n:
                return None
            return np.arange(n, dtype=np.int64), table
    ids = _raw_accessor(model, attrs[names[0]], keep_integers=True)
    if ids is None or len(ids) != n:
        return None
    return np.asarray(ids[:, 0]).astype(np.int64), table


_CT_DTYPE = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16,
             5125: np.uint32, 5126: np.float32}
_TYPE_N = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def _enum_int(v):
    for attr in ("value", "real"):
        try:
            return int(getattr(v, attr))
        except Exception:
            pass
    try:
        return int(v)
    except Exception:
        return None


def _raw_accessor(model, ai, keep_integers=False):
    """Accessor data straight from the buffer as float32 (N, ncomp), honouring
    the component type, byte stride and KHR normalisation.  The binding's
    typed AccessorViews are float-only, so ubyte/ushort colours (the usual
    COLOR_0 encoding of point clouds) must be decoded here.  ``keep_integers``:
    unsigned values stay as they are unless the accessor says normalized, and
    bytes keep their integer type, which is what tells a LiDAR classification
    (a class column) from a 16-bit intensity (a number column)."""
    acc = model.accessors[ai]
    ct = _enum_int(acc.component_type)
    dtype = _CT_DTYPE.get(ct)
    ncomp = _TYPE_N.get(str(acc.type).rsplit(".", 1)[-1].upper())
    if dtype is None or ncomp is None or acc.buffer_view is None or acc.buffer_view < 0:
        return None
    bv = model.buffer_views[acc.buffer_view]
    buf = np.asarray(model.buffers[bv.buffer].cesium.data, dtype=np.uint8)
    item = np.dtype(dtype).itemsize * ncomp
    stride = bv.byte_stride if bv.byte_stride and bv.byte_stride > 0 else item
    start = int(bv.byte_offset) + int(acc.byte_offset)
    n = int(acc.count)
    if start + (n - 1) * stride + item > len(buf):
        return None
    if stride == item:
        arr = buf[start:start + n * item].view(dtype).reshape(n, ncomp)
    else:
        rows = np.lib.stride_tricks.as_strided(buf[start:], shape=(n, item), strides=(stride, 1))
        arr = np.ascontiguousarray(rows).view(dtype).reshape(n, ncomp)
    if keep_integers and not acc.normalized and np.dtype(dtype).kind in "iu" and np.dtype(dtype).itemsize == 1:
        return arr.copy()
    out = arr.astype(np.float32)
    if dtype is not np.float32 and (acc.normalized or (ct in (5121, 5123) and not keep_integers)):
        out /= float(np.iinfo(dtype).max)            # in place: the cast above is this array's only copy
    return out


def unit_colors(stored):
    """Colours as glTF stores them, (N, 3 or 4) of 8-bit or 16-bit unsigned integers (normalized) or of floats,
    as the (N, 4) float32 in [0, 1] that a Blender colour attribute takes. The values are copied once into
    the result, which casts them, and divided there in place (integers, in range by construction) or clipped
    (floats). It was five passes with as many temporary arrays: a cast, a division, a concatenation for the
    alpha, a clip, a cast again. With Blender 5.3's numpy, 100,000 points of 8-bit RGB: 0.66 ms instead of
    1.78 (medians); 20,000 points: 0.14 ms instead of 0.35. Runs in the load thread. None for anything else."""
    a = np.asarray(stored)
    if a.ndim != 2 or a.shape[1] not in (3, 4) or a.dtype.kind not in "uf":
        return None
    k = a.shape[1]
    out = np.empty((len(a), 4), dtype=np.float32)
    out[:, :k] = a
    if a.dtype.kind == "u":
        top = np.float32(np.iinfo(a.dtype).max)
        if k == 3:
            out[:, 3] = top
        out /= top
    else:
        if k == 3:
            out[:, 3] = 1.0
        np.clip(out, 0.0, 1.0, out=out)
    return out


# ── a primitive's arrays as Blender takes them, in as few passes over the data as the same values allow ─────────
# What unit_colors does for colours, for the rest of a tile (round 10). Each function below gives the values the
# chain of numpy calls it replaces gave (tests/test_conversions.py holds those chains and compares): the same
# operations on every number, in the same order where the order rounds, but on one column at a time, in place,
# or once instead of twice. Times are medians with Blender 5.3's numpy (2.3.4), on the performance page.
_IDENTITY3 = np.eye(3)


def _own(parts):
    """The arrays of a tile's primitives as one. A tile mostly has one primitive: its array is the result
    (``np.concatenate`` of one array is a copy of it). Only for arrays made here, never a view of the model."""
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _kept(arr):
    """An array to keep after the model is gone: itself when it owns its memory, else a copy."""
    return arr if arr.flags.owndata and arr.flags.c_contiguous else np.array(arr)


def zup_positions(pos, T):
    """A primitive's positions (N, 3) with its node transform ``T`` (4 x 4, row-major) applied, in Blender's
    Z-up axes: ``(pos @ R.T + t) @ Y-up-to-Z-up``. The turn to Z-up is a move of columns and a change of
    sign, written straight into the result instead of a second matrix product; without a node transform
    (most tiles: theirs is the tile's own) nothing is multiplied at all, and the result is float32 like the
    stored numbers.

    With a node transform the result stays float64, and ``centred`` rounds it to float32 only once the
    tile's centroid is subtracted. Until round 10 it was rounded here: a Google Photorealistic tile, whose
    node carries a translation of 4,600 km (its place on Earth), had every vertex moved onto float32's grid
    at that distance, half a metre wide: 0.20 m off on average, up to 0.38 m (measured on 532 tiles over
    Rome), where its own numbers are good to a hundredth of a millimetre.

    Otherwise the same numbers as the two products, with two reserves. A coordinate that is exactly zero
    comes out as 0.0, where the product gave 0.0 or -0.0 after the signs of the other two (and after numpy's
    build). And a coordinate that is not a number stays in its column, where the product spread it to the
    row; the tile is flagged all the same (``sound``)."""
    pos = np.asarray(pos)
    R, t = T[:3, :3], T[:3, 3]
    if np.array_equal(R, _IDENTITY3):
        p = pos if not t.any() else np.add(pos, t, dtype=np.float64)
    else:
        p = np.asarray(pos, dtype=np.float64) @ R.T
        p += t
    out = np.empty((len(pos), 3), dtype=np.float32 if p is pos and pos.dtype == np.float32 else np.float64)
    np.add(p[:, 0], 0.0, out=out[:, 0], casting="same_kind")        # (+ 0.0: a zero of either sign as 0.0)
    np.subtract(0.0, p[:, 2], out=out[:, 1], casting="same_kind")
    np.add(p[:, 1], 0.0, out=out[:, 2], casting="same_kind")
    return out


def _norm3(x, y, z):
    """sqrt(x² + y² + z²) of three columns, summed in that order as ``np.linalg.norm(axis=1)`` does."""
    s = x * x
    tmp = y * y
    s += tmp
    np.multiply(z, z, out=tmp)
    s += tmp
    return np.sqrt(s, out=s)


def unit_zup_normals(nrm, T):
    """A primitive's normals (N, 3) through its node transform (the inverse transpose), in Z-up, as unit
    float32 vectors: what the chain ``nrm @ inv(R) @ Y-up-to-Z-up``, a division by the length in float64, a
    cast, and ``_unit_normals`` (a second division, in float32; a zero normal points up) gave, worked out a
    column at a time. A component that is exactly zero comes out as 0.0 (see zup_positions)."""
    R = T[:3, :3]
    q = np.asarray(nrm, dtype=np.float64)
    if not np.array_equal(R, _IDENTITY3):
        try:
            nmat = np.linalg.inv(R).T
        except np.linalg.LinAlgError:
            nmat = R
        q = q @ nmat.T
    x, y, z = q[:, 0] + 0.0, 0.0 - q[:, 2], q[:, 1] + 0.0      # Z-up: (x, -z, y); a zero as 0.0
    length = _norm3(x, y, z)
    length[length == 0] = 1.0
    cols = []
    for c in (x, y, z):
        np.divide(c, length, out=c)
        cols.append(c.astype(np.float32))
    length = _norm3(*cols)                                     # the second pass, in float32
    den = np.maximum(length, 1e-8)
    out = np.empty((len(q), 3), dtype=np.float32)
    for i, c in enumerate(cols):
        np.divide(c, den, out=out[:, i])
    flat = ~(length > 1e-8)
    if flat.any():
        out[flat] = (0.0, 0.0, 1.0)
    return out


def checked_triangles(tris, n):
    """Triangles (F, 3) of a primitive with ``n`` vertices, as int64, without those that use a vertex twice or
    one that is not there. ``tris`` in the type the tile stores (unsigned, 8 to 32 bits) or any integer. The
    copy that a mask makes is made only when a triangle goes: none does in most tiles."""
    tris = np.asarray(tris)
    if tris.dtype != np.int64:
        tris = tris.astype(np.int64)
    if not len(tris):
        return tris
    ok = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
    if int(tris.max()) >= n:
        ok &= (tris < n).all(axis=1)
    return tris if ok.all() else tris[ok]


def loop_uvs(uv, corners):
    """Texture coordinates per face corner, V turned over for Blender: ``uv[corners]`` then ``v = 1 - v``. The
    V is turned on the vertices, fewer than the corners, and the rows are gathered by ``np.take``, which for
    rows of two floats is 5 times faster or more than indexing with an array (numpy 2.3)."""
    uv = np.asarray(uv)
    flipped = np.empty((len(uv), 2), dtype=np.float32)
    flipped[:, 0] = uv[:, 0]
    np.subtract(1.0, uv[:, 1], out=flipped[:, 1], casting="same_kind")
    return np.take(flipped, corners, axis=0)


def centred(verts):
    """(vertices less their centroid as float32 (N, 3), the centroid as float64 (3,)): what
    ``V = float64(verts); offset = V.mean(axis=0); (V - offset).astype(float32)`` gave, a column at a time.
    numpy sums a column of an (N, 3) array one number after the other, not in pairs as it sums a contiguous
    array, and the last bits of the centroid depend on it: ``cumsum`` adds in that same order, on contiguous
    memory."""
    verts = np.asarray(verts)
    n = len(verts)
    out = np.empty((n, 3), dtype=np.float32)
    offset = np.zeros(3)
    for j in range(3):
        c = verts[:, j].astype(np.float64)
        if n:
            offset[j] = np.cumsum(c)[-1] / n
        c -= offset[j]
        out[:, j] = c
    return out, offset


def spread_5_95(verts, offset):
    """``np.percentile(float64(verts) - offset, [5, 95], axis=0)``: the 5th and 95th percentile of each
    column of a tile's centred points, (2, 3) float64, for the point spacing. numpy selects in float64 over
    the whole array with six pivots; here each column is sorted as it is stored (float32: 0.7 ms for
    100,000 numbers, the order is the same) and the two neighbours of each percentile are interpolated as
    numpy's linear method does, to the bit (tested against it)."""
    verts = np.asarray(verts)
    n, k = verts.shape
    out = np.empty((2, k))
    spots = []
    for q in (5.0, 95.0):
        v = (n - 1) * (q / 100.0)
        lo = int(math.floor(v))
        spots.append((n - 1, n - 1, v + 1.0) if v >= n - 1 else (lo, lo + 1, v - lo))   # as numpy counts
    for j in range(k):
        col = np.sort(verts[:, j])
        if math.isnan(col[-1]):                      # numpy: a column with a NaN has no percentile
            out[:, j] = np.nan
            continue
        for r, (lo, hi, g) in enumerate(spots):
            a, b = float(col[lo]) - offset[j], float(col[hi]) - offset[j]
            d = b - a
            out[r, j] = b - d * (1 - g) if g >= 0.5 else a + d * g
    return out


def _stored_accessor(model, ai):
    """An accessor's values as they are in the buffer, (N, ncomp) in their own type, without a copy when the
    buffer is not interleaved. None when it cannot be read."""
    acc = model.accessors[ai]
    dtype = _CT_DTYPE.get(_enum_int(acc.component_type))
    ncomp = _TYPE_N.get(str(acc.type).rsplit(".", 1)[-1].upper())
    if dtype is None or ncomp is None or acc.buffer_view is None or acc.buffer_view < 0:
        return None
    bv = model.buffer_views[acc.buffer_view]
    buf = np.asarray(model.buffers[bv.buffer].cesium.data, dtype=np.uint8)
    item = np.dtype(dtype).itemsize * ncomp
    stride = bv.byte_stride if bv.byte_stride and bv.byte_stride > 0 else item
    start = int(bv.byte_offset) + int(acc.byte_offset)
    n = int(acc.count)
    if start + (n - 1) * stride + item > len(buf):
        return None
    if stride == item:
        return buf[start:start + n * item].view(dtype).reshape(n, ncomp)
    rows = np.lib.stride_tricks.as_strided(buf[start:], shape=(n, item), strides=(stride, 1))
    return np.ascontiguousarray(rows).view(dtype).reshape(n, ncomp)


def _stored_attribute(model, prim, name, ncomp):
    """An attribute read from the buffer in its own type, (N, ncomp), for what the binding gives no float view
    of: integers that are not normalized stay the numbers they are (8-bit ones in their type, wider ones as
    float32, which holds 16 bits exactly), normalized ones become -1 to 1 or 0 to 1 as glTF says. None when
    the primitive has no such attribute or it cannot be read."""
    ai = prim.attributes.get(name)
    if ai is None:
        return None
    try:
        arr = _raw_accessor(model, ai, keep_integers=True)
        acc = model.accessors[ai]
        if arr is None or arr.ndim != 2 or arr.shape[1] != ncomp:
            return None
        if acc.normalized and _enum_int(acc.component_type) in (5120, 5122):
            np.maximum(arr, -1.0, out=arr)      # glTF: the lowest signed value is -1 too
        return arr
    except Exception:                               # noqa: BLE001 (the tile goes to the GLB, as before)
        return None


def _color_array(cs, model, prim):
    """COLOR_0 as (N,4) float32 in [0,1], or None."""
    ai = prim.attributes.get("COLOR_0")
    if ai is None:
        return None
    try:
        stored = _stored_accessor(model, ai)        # the usual case: 8 or 16-bit integers, or floats
        fast = unit_colors(stored) if stored is not None else None
        if fast is not None:
            return fast
    except Exception:                               # noqa: BLE001 (the slower way below)
        pass
    try:
        arr = _raw_accessor(model, ai)
        if arr is None:
            acc = model.accessors[ai]
            t = str(acc.type).rsplit(".", 1)[-1].upper()
            if t == "VEC4":
                arr = _as_array(cs.gltf.AccessorViewVec4(model, ai), np.float32)
            elif t == "VEC3":
                arr = _as_array(cs.gltf.AccessorViewVec3(model, ai), np.float32)
            if arr is None:
                return None
            if arr.max() > 1.0001:
                arr = arr / 255.0
        if arr.shape[1] == 3:
            arr = np.concatenate([arr, np.ones((len(arr), 1), np.float32)], axis=1)
        elif arr.shape[1] != 4:
            return None
        return np.clip(arr, 0.0, 1.0).astype(np.float32)
    except Exception:
        return None


def rgba_tiff(width: int, height: int, pixels) -> bytes:
    """8-bit RGBA pixels (rows from the top, alpha not premultiplied) as a TIFF file without compression: a
    header in front of the bytes, nothing to encode."""
    import struct
    data = memoryview(pixels).cast("B")
    if len(data) != width * height * 4:
        raise ValueError("rgba_tiff: %d bytes for %d x %d" % (len(data), width, height))
    tags = [(256, 4, 1, width), (257, 4, 1, height), (258, 3, 4, None), (259, 3, 1, 1), (262, 3, 1, 2),
            (273, 4, 1, None), (277, 3, 1, 4), (278, 4, 1, height), (279, 4, 1, len(data)), (284, 3, 1, 1),
            (338, 3, 1, 2)]
    bits_at = 8 + 2 + 12 * len(tags) + 4             # after the header and the directory
    data_at = bits_at + 8
    out = [b"II*\x00", struct.pack("<I", 8), struct.pack("<H", len(tags))]
    for tag, kind, n, v in tags:
        v = bits_at if tag == 258 else data_at if tag == 273 else v
        out.append(struct.pack("<HHI", tag, kind, n)
                   + (struct.pack("<HH", v, 0) if kind == 3 and n == 1 else struct.pack("<I", v)))
    out += [struct.pack("<I", 0), struct.pack("<HHHH", 8, 8, 8, 8), data]
    return b"".join(out)


def level0(asset):
    """The full-size level of a decoded image: a KTX2 texture with mipmaps comes out of cesium-native with
    every level one after the other in the same buffer (5.6 MB for a 1024 px RGBA texture, not 4)."""
    data = np.asarray(asset.pixel_data)
    mips = list(asset.mip_positions)
    if mips:
        data = data[mips[0].byte_offset:mips[0].byte_offset + mips[0].byte_size]
    return np.ascontiguousarray(data)


PREFER_DECODED = False      # textures as the pixels cesium-native decoded, never as the JPEG or PNG file
# cesium-native decodes every texture and keeps the pixels with the tile: 262 kB for a 256 px JPEG of 13 kB.
# They count in its cache (maximum_cached_bytes), which decides how many tiles that are no longer shown stay
# loaded: 590 kB per Google tile over Rome, so 512 MB is 890 tiles, about one view at 1,200 m, and a tile that
# leaves the view is unloaded at once (three builds in four are reloads while the view turns or moves round).
# A JPEG goes to Blender as its file, taken from the tile's buffer, and its pixels are never read. Dropped
# here, in the load thread, before cesium-native measures the tile, a tile counts 90 kB and none is unloaded:
# measured, and off. Blender itself then holds 3,600 tiles instead of 820, 16 GB of memory instead of 6.5,
# its update takes twice as long and a walk completes its views later (performance page, "Round 8"). Only
# ever for a JPEG: the buffer still holds the file for whatever reads the tile again (a tile upsampled for a
# raster overlay), which is not so for pixels that were the only copy (KTX2) or were handed over (PNG).
DROP_DECODED_JPEG = False


def _drop_decoded(img) -> None:
    if not DROP_DECODED_JPEG:
        return
    try:
        asset = _val(img.asset)
        if asset is not None and int(asset.compressed_pixel_format) == 0:
            asset.pixel_data = np.zeros(0, np.uint8)
    except Exception:                               # noqa: BLE001 (a binding without the setter: as before)
        pass


def _image_payload(cs, model, image_index: int):
    img = model.images[image_index]
    mime = (img.mime_type or "").lower()
    name = img.name or f"image_{image_index}"
    png_file = None
    # 1. original compressed bytes still in the buffer → pack as a file (fast)
    if not PREFER_DECODED and img.buffer_view >= 0 and ("jpeg" in mime or "jpg" in mime or "png" in mime):
        try:
            bv = model.buffer_views[img.buffer_view]
            buf = model.buffers[bv.buffer].cesium.data
            data = np.asarray(buf)[bv.byte_offset:bv.byte_offset + bv.byte_length].tobytes()
            if data[:3] == b"\xff\xd8\xff":
                _drop_decoded(img)
                return {"name": name, "kind": "file", "data": data, "ext": "jpg"}
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                # Blender reads a PNG on its main thread at the tile's first draw: 21 ms for a 1024 px texture,
                # 76 ms at 2048 px (a JPEG: 7 and 23 ms). cesium-native has decoded it already, in a load
                # thread: the same pixels in a TIFF without compression are read in 2 and 8 ms. The file is
                # kept for when the pixels are not there
                png_file = {"name": name, "kind": "file", "data": data, "ext": "png"}
        except Exception:
            pass
    # 2. decoded pixels (KTX2 transcoded, a PNG, or anything else)
    asset = _val(img.asset)
    if asset is not None and int(asset.compressed_pixel_format) == 0:
        try:
            if asset.channels != 4:
                asset.change_number_of_channels(4, 255)
            if int(asset.bytes_per_channel) == 1:
                # as they are, in a TIFF without compression: 2 ms for a 2048 px texture. save_png took 0.3 to
                # 1.5 s each and holds Python's lock all along, so the viewport waited on every texture a load
                # thread encoded: tilesets with KTX2 textures stalled Blender for as long as they streamed
                data = rgba_tiff(int(asset.width), int(asset.height), level0(asset))
                return {"name": name, "kind": "file", "data": data, "ext": "tif"}
            if png_file is not None:
                return png_file
            png = bytes(cs.gltf.content.ImageManipulation.save_png(asset))
            return {"name": name, "kind": "file", "data": png, "ext": "png"}
        except Exception:
            pass
    return png_file


OVERLAY_UV_PREFIX = "_CESIUMOVERLAY_"    # RasterOverlayUtilities default base name
# KHR_gaussian_splatting (spec names; cesium-native decodes the SPZ-compressed
# form into these attributes as well; older converters used the underscored
# names, both are accepted)
_SPLAT_ROTATION = ("KHR_gaussian_splatting:ROTATION", "_ROTATION")
_SPLAT_SCALE = ("KHR_gaussian_splatting:SCALE", "_SCALE")
_SPLAT_SH = "SH_DEGREE_"
# EXT_splat_opacity (3dgs-ply-3dtiles-converter, draft): the merged source
# opacity of each splat, which may exceed 1 where several splats were merged
# into one, and the shape ratio the converter used to grow ("coverage boost")
# the scales of those splats before writing SPZ.  Readers that ignore it draw
# the grown splats, which look like blobs from afar.
_SPLAT_OPACITY_EXT = "EXT_splat_opacity"
_UNSIGNED_SHORT = 5123
# fraction of the recorded coverage boost kept when the extension is present:
# 0 restores the converter's unboosted scales (crisp, like the source splats),
# 1 keeps the SPZ payload as written
SPLAT_COVERAGE_BOOST_KEPT = 0.0


def splat_unboost(alpha, ratio, c_file, kept=SPLAT_COVERAGE_BOOST_KEPT):
    """Factors that take the SPZ-decoded scales of boosted splats back towards
    their pre-boost size, following the ``opacity_anisotropic_v1`` model of
    EXT_splat_opacity version 2.  ``alpha``: source opacity per splat,
    ``ratio``: pre-boost mid / max scale axis, ``c_file``: boost strength the
    converter applied, ``kept``: the fraction of it to retain (0 removes it).
    Returns ``(f, g, display)``: divide the largest scale axis by ``g`` and the
    two others by ``f``; ``display`` is the opacity to draw (clamped to 1) or
    NaN where the splat keeps its SPZ values (source opacity <= 1 or invalid).
    """
    alpha = np.asarray(alpha, np.float64)
    ratio = np.clip(np.asarray(ratio, np.float64), 0.0, 1.0)
    boosted = np.isfinite(alpha) & (alpha > 1.0)
    a = np.minimum(np.where(boosted, alpha, 1.0), 1000.0)

    def F(c):
        return np.where(boosted, 1.0 + c * (np.sqrt(a) - 1.0), 1.0)

    def G(c):
        d = 1.0 - ratio + ratio * ratio
        return 1.0 + (F(c) - 1.0) * ratio / d

    c_target = float(np.clip(kept, 0.0, 1.0)) * c_file
    f = F(c_file) / F(c_target)
    g = G(c_file) / G(c_target)
    display = np.where(boosted, np.minimum(alpha / F(c_target) ** 2, 1.0), np.nan)
    ok = np.isfinite(f) & np.isfinite(g) & (f > 0) & (g > 0)
    f = np.where(ok, f, 1.0)
    g = np.where(ok, g, 1.0)
    display = np.where(ok, display, np.nan)
    return f.astype(np.float32), g.astype(np.float32), display.astype(np.float32)


def _splat_source_opacity(model, prim, n):
    """``(alpha, ratio, c_file)`` from EXT_splat_opacity version 2 on the
    primitive's KHR_gaussian_splatting extension, or None when it is absent
    or does not validate (the SPZ payload is then the intended fallback)."""
    gs = getattr(prim, "ext_khr_gaussian_splatting", None)
    if gs is None:
        return None
    try:
        ext = gs.get_generic_extension(_SPLAT_OPACITY_EXT)
    except Exception:
        return None
    if not isinstance(ext, dict) or ext.get("version") != 2:
        return None
    if (ext.get("sourceOpacityEncoding") != "float16"
            or ext.get("coverageBoostMethod") != "opacity_anisotropic_v1"):
        return None
    c = ext.get("coverageBoostScale")
    ai, ri = ext.get("sourceOpacityAccessor"), ext.get("coverageBoostRatioAccessor")
    if (not isinstance(c, (int, float)) or isinstance(c, bool) or not np.isfinite(c) or c < 0
            or not isinstance(ai, int) or not isinstance(ri, int) or ai < 0 or ri < 0):
        return None
    try:
        a_acc, r_acc = model.accessors[ai], model.accessors[ri]
        if (_enum_int(a_acc.component_type) != _UNSIGNED_SHORT
                or _enum_int(r_acc.component_type) != _UNSIGNED_SHORT or a_acc.normalized):
            return None
        bits = _raw_accessor(model, ai, keep_integers=True)
        ratio = _raw_accessor(model, ri)
    except Exception:
        return None
    if bits is None or ratio is None or len(bits) != n or len(ratio) != n:
        return None
    if bits.shape[1] != 1 or ratio.shape[1] != 1:
        return None
    alpha = bits[:, 0].astype(np.uint16).view(np.float16).astype(np.float32)
    ratio = ratio[:, 0] if r_acc.normalized else ratio[:, 0] / 65535.0
    return alpha, ratio, float(c)


def _first_attr(prim, names):
    for n in names:
        ai = prim.attributes.get(n)
        if ai is not None:
            return ai
    return None


def _quat_from_matrix(R):
    """Unit quaternion (x, y, z, w) of a 3x3 rotation matrix (Shepperd)."""
    t = np.trace(R)
    if t > 0:
        s = np.sqrt(t + 1.0) * 2.0
        return np.array([(R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s,
                         (R[1, 0] - R[0, 1]) / s, 0.25 * s])
    i = int(np.argmax(np.diag(R)))
    j, k = (i + 1) % 3, (i + 2) % 3
    s = np.sqrt(1.0 + R[i, i] - R[j, j] - R[k, k]) * 2.0
    q = np.zeros(4)
    q[i] = 0.25 * s
    q[j] = (R[j, i] + R[i, j]) / s
    q[k] = (R[k, i] + R[i, k]) / s
    q[3] = (R[k, j] - R[j, k]) / s
    return q


def _quat_mul(a, b):
    """Hamilton product of (N,4) or (4,) quaternions in (x, y, z, w) order."""
    ax, ay, az, aw = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    bx, by, bz, bw = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    return np.stack([aw * bx + ax * bw + ay * bz - az * by,
                     aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw,
                     aw * bw - ax * bx - ay * by - az * bz], axis=-1)


def _splat_attr(cs, model, ai, view, dtype):
    """A splat attribute: float in SPZ-decoded tiles, often normalised integers
    in uncompressed ones, which the binding's typed views can't read."""
    arr = _as_array(view(model, ai), dtype)
    if arr is None:
        arr = _raw_accessor(model, ai)
        arr = arr.astype(dtype) if arr is not None and dtype is not None else arr
    return arr


def splat_rotation_scale(rot, scl, factor=1.0):
    """A splat primitive's rotations (N, 4 as glTF x, y, z, w) and scales (N, 3) as Blender takes them:
    rotations as unit (w, x, y, z) in Z-up, float32, scales in Z-up times ``factor``, float32. What
    ``rot[:, [0, 2, 1, 3]] * (1, -1, 1, 1)``, a division by the length in float64, a second shuffle of the
    columns and a cast gave, and ``(scl * factor)[:, [0, 2, 1]]``: here one column at a time, written where
    it ends up (picking columns with a list is one of numpy's slow copies)."""
    rot, scl = np.asarray(rot), np.asarray(scl)
    x, y, z, w = (rot[:, i].astype(np.float64) for i in range(4))
    np.negative(z, out=z)                                       # Z-up: (x, -z, y, w)
    length = x * x                                              # summed in the order of those columns
    tmp = z * z
    length += tmp
    for c in (y, w):
        np.multiply(c, c, out=tmp)
        length += tmp
    np.sqrt(length, out=length)
    length[length == 0] = 1.0
    rot_wxyz = np.empty((len(rot), 4), dtype=np.float32)
    for i, c in enumerate((w, x, z, y)):
        np.divide(c, length, out=tmp)
        rot_wxyz[:, i] = tmp
    scale = np.empty((len(scl), 3), dtype=np.float32)
    for i, k in enumerate((0, 2, 1)):
        if factor == 1.0:
            scale[:, i] = scl[:, k]
        else:
            np.multiply(scl[:, k], factor, out=tmp, dtype=np.float64)
            scale[:, i] = tmp
    return rot_wxyz, scale


def _splat_arrays(cs, model, prim, T, n):
    """Rotation (N,4 as Blender w,x,y,z), scale (N,3 metres) and spherical
    harmonics [(N,3) per coefficient, spec order] of a splat primitive,
    expressed in Blender's Z-up tile frame, or None when the primitive is
    not a splat cloud."""
    ri, si = _first_attr(prim, _SPLAT_ROTATION), _first_attr(prim, _SPLAT_SCALE)
    if ri is None or si is None:
        return None
    # as stored (float32 in SPZ-decoded tiles): the float64 the arithmetic needs is taken a column at a time
    rot = _splat_attr(cs, model, ri, cs.gltf.AccessorViewVec4, None)
    scl = _splat_attr(cs, model, si, cs.gltf.AccessorViewVec3, None)
    if rot is None or scl is None or len(rot) != n or len(scl) != n:
        return None
    alpha = None
    src = _splat_source_opacity(model, prim, n)
    if src is not None and SPLAT_COVERAGE_BOOST_KEPT < 1.0:
        f, g, alpha = splat_unboost(*src)
        scl = scl.astype(np.float64)
        rows = np.arange(n)
        big = np.argmax(scl, axis=1)          # the grown axis stays the largest
        scl /= f[:, None]
        scl[rows, big] *= f / g
    # node transform: rotation composes, a uniform scale scales the splats
    R = T[:3, :3]
    sT = np.linalg.norm(R, axis=0)
    sT[sT == 0] = 1.0
    Rn = R / sT
    if not np.allclose(Rn, np.eye(3), atol=1e-6):
        rot = _quat_mul(_quat_from_matrix(Rn)[None, :], rot.astype(np.float64, copy=False))
    # glTF Y-up -> Blender Z-up is the rotation (x, y, z) -> (x, -z, y); the
    # ellipsoid is unchanged when the rotation is conjugated and the local
    # scale axes permuted the same way (the unit sphere is rotation invariant)
    rot_wxyz, scl = splat_rotation_scale(rot, scl, float(np.cbrt(abs(np.linalg.det(R))) or 1.0))
    sh = []
    keys = []
    for name, ai in prim.attributes.items():
        if _SPLAT_SH in name:
            try:
                parts = name.split(_SPLAT_SH)[1].split("_COEF_")
                # degree 0 is the base colour, COLOR_0 already carries it
                if int(parts[0]) > 0:
                    keys.append((int(parts[0]), int(parts[1]), ai))
            except (IndexError, ValueError):
                continue
    for _deg, _coef, ai in sorted(keys):
        arr = _splat_attr(cs, model, ai, cs.gltf.AccessorViewVec3, np.float32)
        if arr is None or len(arr) != n:
            sh = []
            break
        sh.append(arr)
    return rot_wxyz, scl, sh, alpha


_IDENTITY4 = np.eye(4)
_YUP_TO_ZUP4 = np.eye(4)
_YUP_TO_ZUP4[:3, :3] = _YUP_TO_ZUP3
# Instances a tile may draw (EXT_mesh_gpu_instancing, every part counted): beyond, the GLB path. Measured in
# Blender 5.3.0 (December 2026), linear: per million instances 0.47 s in the load thread, 52 ms of build and
# 71 ms of first evaluation on the main thread, 400 MB at the peak; 4 million: 2.2 s, 0.27 s, 0.37 s, 1.6 GB.
# The GLB path makes an object per instance (17 s for 10,000), so the cap only stops a runaway count.
INSTANCES_MAX = 4_000_000


def _instanced_tile(cs, model, prims, read_metadata):
    """What a tile with EXT_mesh_gpu_instancing adds to its payload, or None when no node of the tile is
    instanced, False when this path does not draw it (an instance count beyond ``INSTANCES_MAX``, matrices that
    cannot be read: the GLB path, Blender's importer, does).

    One instanced node and nothing else: ``instance_world``, (N, 4, 4) float64, each instance's matrix from the
    mesh's own space to the tile's, in Blender's Z-up axes (Yup→Zup · NodeGlobal · T · R · S · Zup→Yup).
    Several instanced nodes, or instanced nodes beside plain ones (a composite of an i3dm and a b3dm, of two
    i3dm, which cesium-native merges into one model): ``instance_parts``, one such array per part, and
    ``prim_part``, each primitive's part. A part is an instanced node, its mesh read in its own space, or all
    the plain nodes together, read in the tile's space as any tile's and drawn once, by an identity instance.
    With ``read_metadata``, the per-instance features (``instance_features``, as ``feature_meta.combine``
    gives them, one row per instance, in the parts' order; a plain part's instance has none)."""
    nodes = model.nodes
    inst = {}                                   # node index -> its instancing attributes
    for _p, _T, ni in prims:
        if ni not in inst:
            inst[ni] = node_instancing(nodes[ni])
    found = [ni for ni, a in inst.items() if a is not None]
    if not found:
        return None
    node_T = {ni: T for _p, T, ni in prims}
    worlds, feats_parts, total = {}, [], 0
    for ni in found:
        local = node_instance_matrices(model, inst[ni])
        if local is None or not len(local):
            return False
        total += len(local)
        if total > INSTANCES_MAX:
            return False
        world = np.matmul(_YUP_TO_ZUP4 @ node_T[ni], local)      # float64 all the way: Earth-sized translations
        worlds[ni] = np.matmul(world, _YUP_TO_ZUP4.T)
        if read_metadata:
            feats_parts.append((len(local), _instance_features(cs, model, nodes[ni], inst[ni], len(local))))
    plain = any(inst[ni] is None for _p, _T, ni in prims)
    if len(found) == 1 and not plain:
        out = {"instance_world": worlds[found[0]]}
    else:
        part_of = {ni: k for k, ni in enumerate(found)}
        parts = [worlds[ni] for ni in found]
        if plain:                                   # the plain nodes: one more part, drawn once where it is
            parts.append(np.eye(4)[None])
            feats_parts.append((1, None))
        out = {"instance_parts": parts, "plain_part": len(found) if plain else None,
               "prim_part": [part_of.get(ni, len(found)) for _p, _T, ni in prims]}
    if read_metadata:
        n = sum(c for c, _f in feats_parts)
        feats = feature_meta.combine(cs, model, feats_parts, n)
        if feats is not None:
            out["instance_features"] = feats
    return out


def instance_offsets(world, centroid):
    """(instance matrices in the tile object's space as float32 (N, 4, 4), the object's offset as float64 (3,))
    for instances ``world`` (N, 4, 4 float64, mesh space to tile space) of a mesh whose vertices were centred on
    ``centroid``: the offset is the mean of the instances' centres, so that each matrix keeps a small
    translation, worked out in float64 before the one rounding to float32. Instance i then draws the centred
    vertex v at offset + X_i · v = W_i · (v + centroid)."""
    world = np.asarray(world, dtype=np.float64)
    c = np.asarray(centroid, dtype=np.float64)
    centres = np.einsum("nij,j->ni", world[:, :3, :3], c) + world[:, :3, 3]
    offset = centres.mean(axis=0) if len(centres) else np.zeros(3)
    X = world.copy()
    X[:, :3, 3] = centres - offset
    return X.astype(np.float32), offset


def instance_parts_offsets(stored, vertex_part, parts, plain_part=None):
    """``instance_offsets`` for a tile of several parts (``_instanced_tile``'s ``instance_parts``): each part's
    vertices (``stored``, float64-able (V, 3), in its own space; ``vertex_part``, (V,) int) centred on their
    own centroid, every instance's centre worked out in float64, and the object's offset the mean of them all,
    or with a ``plain_part`` (the plain nodes, drawn once) its centre: that part is then as exact as a plain
    tile, whatever the spread of the instances (a composite whose b3dm RTC_CENTER cesium-native applied to the
    i3dm instances too put them 6,370 km away, and the mean with them: the b3dm drew 0.36 m off).
    Returns {"verts": float32 (V, 3), "matrices": float32 (I, 4, 4), "instance_part": int32 (I,), "offset":
    float64 (3,), "vertex_part": int32 (V,), "kept": bool, one per instance of ``parts``}. Parts without a
    vertex are dropped with their instances and the others numbered on (Split to Instances numbers the groups
    it finds in order, and Pick Instance takes that number)."""
    vertex_part = np.asarray(vertex_part)
    V = np.empty((len(stored), 3), np.float32)
    worlds, ids, kept, k = [], [], [], 0
    renum = np.full(len(parts), -1, np.int32)
    for p, world in enumerate(parts):
        sel = vertex_part == p
        kept.append(np.full(len(world), bool(sel.any())))
        if not kept[-1].any():
            continue
        V[sel], c = centred(np.asarray(stored)[sel])
        world = np.array(world, dtype=np.float64)
        world[:, :3, 3] += np.einsum("nij,j->ni", world[:, :3, :3], c)    # centred vertex v draws at W(v + c)
        worlds.append(world)
        ids.append(np.full(len(world), k, np.int32))
        renum[p] = k
        k += 1
    world = np.concatenate(worlds) if worlds else np.zeros((0, 4, 4))
    if plain_part is not None and renum[plain_part] >= 0:
        offset = worlds[renum[plain_part]][0, :3, 3].copy()
    else:
        offset = world[:, :3, 3].mean(axis=0) if len(world) else np.zeros(3)
    world[:, :3, 3] -= offset
    return {"verts": V, "matrices": world.astype(np.float32), "offset": offset,
            "instance_part": np.concatenate(ids) if ids else np.zeros(0, np.int32),
            "vertex_part": renum[vertex_part] if len(vertex_part) else np.zeros(0, np.int32),
            "kept": np.concatenate(kept) if kept else np.zeros(0, bool)}


def extract_mesh_payload(cs, model, read_metadata=False, topology=True, textures=True):
    """Flatten every primitive of ``model``'s default scene into one mesh.
    Returns None when something is unsupported (caller falls back to GLB).
    ``read_metadata`` adds the feature metadata, see ``feature_meta``.
    ``topology=False``: the caller works out the edges and the hand-over arrays itself (``_topology``,
    ``_hand_over``): a globe or Image Plane tile, whose grid is made coarser first.
    ``textures=False``: the caller writes the texture files itself (``_write_textures``)."""
    prims = list(_iter_primitives(model, with_node=True))
    if not prims:
        return None
    instanced = _instanced_tile(cs, model, prims, read_metadata)
    if instanced is False:
        return None                           # instancing this path does not draw: Blender's importer does
    prim_part = (instanced or {}).pop("prim_part", None)
    if prim_part is not None:                 # several parts: an instanced node's mesh in its own space, once,
        plain = instanced.get("plain_part")           # the plain nodes' in the tile's
        prims = [(prim, T if part == plain else _IDENTITY4, part) for (prim, T, _ni), part in zip(prims, prim_part)]
    elif instanced is not None:
        prims = [(prim, _IDENTITY4, 0) for prim, _T, _ni in prims]     # the mesh in its own space, once
    else:
        prims = [(prim, T, 0) for prim, T, _ni in prims]
    vertex_part = []          # (vertex count, part) per primitive read, with several parts

    verts, normals, faces, uvs, colors, face_mat = [], [], [], [], [], []
    overlay_uvs = {}          # texture coordinate id -> [per-primitive loop uv]
    overlay_missing = set()   # ids some primitive lacks: dropped at the end
    n_tri_prims = 0
    point_overlays = {}       # texture coordinate id -> [per-primitive point uv]
    n_point_prims = 0
    have_normals = True
    have_uvs = True
    have_colors = True
    all_points = True
    splat_rot, splat_scale, splat_sh = [], [], []
    all_splats = True
    mats_used = {}
    base = 0
    feature_parts = []        # (vertex count, feature ids or None) per primitive
    column_parts = []         # (vertex count, per-vertex columns) per primitive
    texels = {}               # material slot -> what the primitive's textures hold
    for prim, T, part in prims:
        mode = prim.mode if prim.mode is not None else _MODE_TRIANGLES
        pos = _as_array(cs.gltf.get_position_accessor_view(model, prim))
        stored = False
        if pos is None:
            # KHR_mesh_quantization with plain integers (3D BAG: 16-bit positions, the node's matrix scales
            # them): the binding has no float view of those, and the whole tile went to the GLB and Blender's
            # importer. They are read as they are stored instead
            pos = _stored_attribute(model, prim, "POSITION", 3)
            stored = pos is not None
        if pos is None:
            continue
        n = len(pos)
        # node transform (glTF space) then Y-up → Z-up
        verts.append(zup_positions(pos, T))
        if prim_part is not None:
            vertex_part.append(np.full(n, part, np.int32))
        if read_metadata:
            feature_parts.append((n, feature_meta.primitive_features(cs, model, prim, n)))
            column_parts.append((n, feature_meta.point_columns(model, prim, n, _raw_accessor)))

        nrm = _as_array(cs.gltf.get_normal_accessor_view(model, prim))
        if nrm is None and stored:
            nrm = _stored_attribute(model, prim, "NORMAL", 3)
        if nrm is not None and len(nrm) == n:
            normals.append(unit_zup_normals(nrm, T))
        else:
            have_normals = False

        col = _color_array(cs, model, prim)
        if col is not None and len(col) == n:
            colors.append(col)
        else:
            have_colors = False

        if mode == _MODE_POINTS:
            sp = _splat_arrays(cs, model, prim, T, n)
            if sp is not None:
                splat_rot.append(sp[0])
                splat_scale.append(sp[1])
                splat_sh.append(sp[2])
                if sp[3] is not None and col is not None and len(col) == n:
                    keep = np.isfinite(sp[3])     # source opacity over the baked SPZ one
                    colors[-1][keep, 3] = sp[3][keep]
            else:
                all_splats = False
            n_point_prims += 1
            for tid, ouv in _overlay_coords(cs, model, prim, n):
                point_overlays.setdefault(tid, []).append(ouv)
            base += n
            continue
        all_points = False
        all_splats = False

        idx_view = cs.gltf.get_index_accessor_view(model, prim)
        idx = _as_array(idx_view) if idx_view is not None else None     # as stored: unsigned, 8 to 32 bits
        if idx is None:
            idx = np.arange(n, dtype=np.int64)
        if mode == _MODE_TRIANGLES:
            tris = idx[: (len(idx) // 3) * 3].reshape(-1, 3)
        elif mode == _MODE_TRIANGLE_STRIP:
            tris = _strip_to_triangles(idx.astype(np.int64, copy=False))
        elif mode == _MODE_TRIANGLE_FAN:
            tris = _fan_to_triangles(idx.astype(np.int64, copy=False))
        else:
            return None                       # lines etc.: let the GLB path handle it
        if len(tris) == 0:
            continue
        # drop degenerate / out-of-range triangles (one cast to int64, the only copy when none goes)
        tris = checked_triangles(tris, n)
        corners = tris.reshape(-1)            # the vertex of each face corner, in the primitive: for the UVs
        faces.append(tris + base if base else tris)

        uv = _as_array(cs.gltf.get_tex_coord_accessor_view(model, prim, 0), np.float32)
        if uv is None and stored and "TEXCOORD_0" in prim.attributes:
            return None                       # integer UVs go with a texture transform: the importer applies it
        if uv is not None and len(uv) == n:
            uvs.append(loop_uvs(uv, corners))
        else:
            have_uvs = False
        # raster overlay texture coordinates cesium-native added for this tile
        n_tri_prims += 1
        seen = set()
        for tid, ouv in _overlay_coords(cs, model, prim, n, overlay_missing):
            overlay_uvs.setdefault(tid, []).append(np.take(ouv, corners, axis=0))
            seen.add(tid)
        for tid in overlay_uvs:
            if tid not in seen:
                overlay_missing.add(tid)

        mi = prim.material if prim.material is not None and prim.material >= 0 else -1
        slot = mats_used.setdefault(mi, len(mats_used))
        if read_metadata and slot not in texels:
            texel = feature_meta.texel_features(cs, model, prim)
            if texel is not None:
                texels[slot] = texel
        face_mat.append(np.full(len(tris), slot, np.int32))
        base += n

    if not verts:
        return None
    BETWEEN_STEPS()
    V = _own(verts)
    F = _own(faces).astype(np.intc) if faces else np.zeros((0, 3), np.int32)

    images = {}
    materials = []

    def _src(ti):
        """The image index of a texture info, its pixels prepared once per image; None without one."""
        if ti is None or not (0 <= ti.index < len(model.textures)):
            return None
        src = model.textures[ti.index].source
        if src is None or not (0 <= src < len(model.images)):
            return None
        if src not in images:
            images[src] = _image_payload(cs, model, src)
        return src if images[src] is not None else None

    for mi, slot in sorted(mats_used.items(), key=lambda kv: kv[1]):
        m = {"name": f"mat_{mi}", "base_color": (0.8, 0.8, 0.8, 1.0), "image": None,
             "double_sided": True, "unlit": False}
        if mi >= 0 and mi < len(model.materials):
            gm = model.materials[mi]
            m["name"] = gm.name or m["name"]
            m["double_sided"] = bool(gm.double_sided)
            try:
                m["unlit"] = gm.ext_materials_unlit() is not None
            except Exception:
                pass
            pbr = gm.pbr_metallic_roughness
            if pbr is not None:
                bc = list(pbr.base_color_factor) if pbr.base_color_factor else [1, 1, 1, 1]
                m["base_color"] = tuple(float(v) for v in (bc + [1, 1, 1, 1])[:4])
                m["image"] = _src(pbr.base_color_texture)
                mr = _src(pbr.metallic_roughness_texture)
                if mr is not None:              # roughness in G, metallic in B (glTF)
                    m["mr"] = mr
                    m["metallic"] = float(pbr.metallic_factor if pbr.metallic_factor is not None else 1.0)
                    m["roughness"] = float(pbr.roughness_factor if pbr.roughness_factor is not None else 1.0)
            # maps beyond the base colour (scans so far are albedo only; textured models are not)
            nti = gm.normal_texture
            n_src = _src(nti)
            if n_src is not None:
                m["normal"] = n_src
                m["normal_scale"] = float(nti.scale if nti.scale is not None else 1.0)
            e_src = _src(gm.emissive_texture)
            if e_src is not None:
                ef = list(gm.emissive_factor) if gm.emissive_factor else [1.0, 1.0, 1.0]
                m["emissive"] = e_src
                m["emissive_factor"] = tuple(float(v) for v in (ef + [1.0, 1.0, 1.0])[:3])
        materials.append(m)

    splats = all_points and all_splats and bool(splat_rot)
    sh_out = None
    if splats:
        counts = {len(s) for s in splat_sh}
        if len(counts) == 1 and splat_sh[0]:
            # (the binding's views come as arrays of their own, 15 of them at degree 3: one primitive's are
            # kept as they are, and copied only if they turn out to be windows on the model)
            sh_out = [_kept(splat_sh[0][i]) if len(splat_sh) == 1 else np.concatenate([s[i] for s in splat_sh])
                      for i in range(len(splat_sh[0]))]
    with_normals = bool(have_normals and normals)
    if instanced is not None and all_points:
        return None                           # instanced points: Blender's importer
    return finalize_payload(topology=topology, textures=textures, payload={
        **(instanced or {}),
        **({"vertex_part": np.concatenate(vertex_part)} if prim_part is not None else {}),
        "verts": V,
        "splats": splats,
        "splat_rotation": _own(splat_rot) if splats else None,
        "splat_scale": _own(splat_scale) if splats else None,
        "splat_sh": sh_out,
        "normals": _own(normals) if with_normals else None,
        **({"normals_unit": True} if with_normals else {}),     # unit_zup_normals: nothing left for _unit_normals
        "faces": F,
        "faces_checked": True,                 # checked_triangles: _drop_degenerate has nothing to look for
        "uvs": _own(uvs) if (have_uvs and uvs and not all_points) else None,
        # (a point tile's overlay coordinates are the model's own arrays: the concatenation is their copy)
        "overlay_uvs": ({tid: np.concatenate(parts) for tid, parts in point_overlays.items()
                         if len(parts) == n_point_prims} or None) if all_points else
                       ({tid: _own(parts) for tid, parts in overlay_uvs.items()
                         if tid not in overlay_missing and len(parts) == n_tri_prims} or None),
        "colors": _own(colors) if (have_colors and colors) else None,
        "face_mat": _own(face_mat) if face_mat else np.zeros(0, np.int32),
        "points": all_points,
        "materials": materials,
        "images": images,          # image index → payload (or None)
        "features": feature_meta.combine(cs, model, feature_parts, len(V))
        if read_metadata and not (instanced or {}).get("instance_features") else None,
        "vertex_columns": feature_meta.vertex_columns(column_parts, len(V)) if read_metadata else None,
        "texels": texels or None,
    })


def _no_pause() -> None:
    pass


BETWEEN_STEPS = _no_pause   # called between the steps of a tile's preparation (native_backend.wait_for_main)


def finalize_payload(payload, topology=True, textures=True):
    """Shared tail for both payload producers. ``topology=False`` leaves ``_topology`` and ``_hand_over`` to
    the caller, ``textures=False`` leaves ``_write_textures`` to it.

    * ``offset``: the float64 centroid of the vertices. It is subtracted here
      and re-applied on the tile's object matrix (in float64, see
      ``io.apply_payload_offset``) so vertex coordinates stay small. Blender
      meshes and GPU buffers are float32: content whose node transforms or
      positions carry ECEF / projected-CRS magnitudes (1e6 m) would otherwise
      be quantised to ~0.1 m and wobble as the view matrix changes.
    * ``point_spacing``: mean spacing of a surface-like cloud,
      sqrt(area / N) over the two largest extents (display radius of points).
    """
    stored = np.asarray(payload["verts"])
    if stored.dtype.kind != "f":
        stored = stored.astype(np.float64)
    V, offset = centred(stored)
    payload["verts"] = V
    world = payload.pop("instance_world", None)
    parts = payload.pop("instance_parts", None)
    if world is not None:                   # instanced: the object sits at the instances' centre instead
        payload["instance_matrices"], offset = instance_offsets(world, offset)
    elif parts is not None:                 # several parts: each centred on its own, the object as above
        got = instance_parts_offsets(stored, payload["vertex_part"], parts, payload.pop("plain_part", None))
        V = payload["verts"] = got["verts"]
        offset = got["offset"]
        payload["instance_matrices"] = got["matrices"]
        payload["instance_part"] = got["instance_part"]
        payload["vertex_part"] = got["vertex_part"]
        feats = payload.get("instance_features")
        if feats is not None and not got["kept"].all():
            feats["feature_id"] = np.ascontiguousarray(feats["feature_id"][got["kept"]])
    payload["offset"] = [float(v) for v in offset]
    spacing = 0.0
    # fewer than 64 points: the area / N estimate is meaningless (a 1-point
    # root tile would get a 5 m blob) → 0 = "unknown", default radius
    if payload.get("points") and len(V) >= 64:
        # 5th..95th percentile extents: a few stray points must not inflate
        # the tile's footprint (and every point's radius) tenfold
        lo, hi = spread_5_95(stored, offset)
        ext = np.sort(hi - lo)[::-1]
        spacing = float(np.sqrt(max(ext[0] * ext[1], 1e-9) / (0.9 * len(V))))
    payload["point_spacing"] = spacing
    BETWEEN_STEPS()
    _drop_degenerate(payload)
    _unit_normals(payload)
    _shading(payload)
    if topology:
        _topology(payload)
        BETWEEN_STEPS()
    _splat_ready(payload)
    if topology:
        _hand_over(payload)
    if textures:
        _write_textures(payload)
    return payload


# A tile's texture as a file, written here in the load thread: Blender's main thread loads it in 0.27 ms
# (bpy.data.images.load), where an image made from packed bytes takes 0.62 ms and more as the file fills,
# because its ``source`` write walks every material (Blender 5.3, 3,000 tile materials). But a file opened
# less than ~50 ms after it was written waits for the antivirus to scan it: 10 ms on Windows Defender. The
# build uses the file only once it has settled (io.TEXTURE_FILE_AGE); tiles mostly wait longer than that in
# the build queue. Files are removed once Blender has packed them.
_TEX_DIR = {"path": None}
_TEX_DONE: list = []                 # files Blender has packed: removed by the next load thread
_TEX_COUNT = itertools.count(1)      # next() on it is atomic: load threads share it


def texture_dir() -> str | None:
    """``ogc3dtiles_native_<pid>_textures`` in the system temporary folder: named like the streams' own
    folders, so native_backend's sweep removes it once this Blender has ended."""
    d = _TEX_DIR["path"]
    if d is None:
        d = os.path.join(tempfile.gettempdir(), f"ogc3dtiles_native_{os.getpid()}_textures")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        _TEX_DIR["path"] = d = d if os.path.isdir(d) else ""
    return d or None


def texture_done(path: str) -> None:
    _TEX_DONE.append(path)


def _write_textures(payload) -> None:
    while _TEX_DONE:
        try:
            os.remove(_TEX_DONE.pop())
        except (OSError, IndexError):
            pass
    images = payload.get("images")
    if not images or "bpy" not in sys.modules:      # outside Blender (tests) nothing would load them
        return
    d = texture_dir()
    if d is None:
        return
    for ip in images.values():
        if not isinstance(ip, dict) or ip.get("ext") not in ("jpg", "png") or not ip.get("data"):
            continue
        stem = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (ip.get("name") or "tex")[:40])
        # the image takes the file's name: renaming it costs 0.1 ms
        path = os.path.join(d, f"{stem}_{next(_TEX_COUNT):x}.{ip['ext']}")
        try:
            with open(path, "wb") as f:
                f.write(ip["data"])
        except OSError:
            continue
        ip["path"] = path
        ip["written"] = time.monotonic()


# Preparing a tile fully in the load thread (unit normals, edges, sharp edges, checks, degenerate triangles, splat
# attributes below), so that Blender's main thread only hands arrays over, is Ben Dyson's idea: his fork does it
# (https://github.com/BenDyson-Arch/blender_ogc3dtiles/tree/experimental, issue 6 on jo-chemla's repository,
# "mesh arrays, welded vertices, normals, edges, UVs, texture pixels"). The code here is written differently.
SKIRT_SHARP_DEG = 50.0      # tiles without normals: edges sharper than this split the normals (io, the skirts)


def _unit_normals(payload) -> None:
    """Vertex normals made unit length here rather than on the main thread (a zero normal points up)."""
    nrm = payload.get("normals")
    if nrm is None or payload.get("normals_unit"):
        return
    arr = np.asarray(nrm, dtype=np.float32).reshape(-1, 3)
    length = np.linalg.norm(arr, axis=1, keepdims=True)
    unit = np.where(length > 1e-8, arr / np.maximum(length, 1e-8), np.float32((0.0, 0.0, 1.0)))
    payload["normals"] = np.ascontiguousarray(unit, dtype=np.float32)
    payload["normals_unit"] = True


# How a mesh tile is shaded (site/content/docs/dev/gltf-to-blender.md, "Normals and shading"):
# * with normals: Blender shades with them, copied as they are (io._set_vertex_normals);
# * without normals and without a texture (buildings, CAD): flat, as glTF 2.0 asks of a client
#   ("When normals are not specified, client implementations MUST calculate flat normals"). No sharp edges to
#   work out here, and Blender works out a normal per face instead of one per face corner;
# * without normals, with a texture (photogrammetry): smooth, split at the edges sharper than
#   SKIRT_SHARP_DEG. Shaded flat, its many small facets would show through the photo.
FLAT_WITHOUT_NORMALS = "untextured"     # "never", "untextured" or "always"


def _face_normals(V, F):
    """Unit normals of the triangles (zero for a triangle without area), float32."""
    P = np.asarray(V, dtype=np.float32)
    # rows gathered with np.take: indexing with an array copies rows of three floats 5 times slower
    p0 = np.take(P, F[:, 0], axis=0)
    fn = np.cross(np.take(P, F[:, 1], axis=0) - p0, np.take(P, F[:, 2], axis=0) - p0)
    length = np.linalg.norm(fn, axis=1, keepdims=True)
    return np.where(length > 0, fn / np.where(length > 0, length, 1), 0)


def _shading(payload) -> None:
    """``shade_flat`` on a mesh tile without normals that Blender shades flat (see above)."""
    F = payload.get("faces")
    if F is None or payload.get("points") or not len(F) or payload.get("normals") is not None:
        return
    if FLAT_WITHOUT_NORMALS == "always" or (FLAT_WITHOUT_NORMALS == "untextured" and not _textured(payload)):
        payload["shade_flat"] = True


def _textured(payload) -> bool:
    """Whether a material of the tile has a base colour texture, or the tile has raster overlay texture
    coordinates. (Vertex colours do not count: 3dtiled's buildings carry one per building.)"""
    if payload.get("overlay_uvs"):
        return True
    return any(m.get("image") is not None for m in payload.get("materials") or ())


_EDGE_VERTEX_BITS = 20      # _topology packs an edge's two vertices and a corner's number in one 63-bit key:
_EDGE_CORNER_BITS = 23      # up to a million vertices and 2.8 million triangles a tile, else the argsort


def _topology(payload) -> None:
    """What the build would otherwise work out on Blender's main thread, here in the load thread:

    * ``sound``: every index in range, every coordinate a number (else the build runs ``validate()``);
    * ``edges`` and ``corner_edge``: the mesh's unique edges and the edge of each face corner (corner k of a
      triangle goes from its vertex k to vertex k + 1, Blender's convention). Handed over, they spare the main
      thread ``update(calc_edges=True)``: 0.16 ms instead of 0.87 for 20,000 triangles (Blender 5.3), for
      about 3 ms of numpy here;
    * ``sharp_edge``, for a mesh without normals that is not shaded flat (``_shading``): what
      ``Mesh.set_sharp_from_angle(SKIRT_SHARP_DEG)`` marks.
      An edge is sharp when its two faces meet at more than the angle or when more than two faces share it;
      the same edges as Blender's on test meshes, faces wound either way.
    """
    F = payload.get("faces")
    V = payload.get("verts")
    if F is None or V is None or not len(F) or payload.get("points"):
        return
    F = np.asarray(F)
    if F.ndim != 2 or F.shape[1] != 3:
        return
    sound = bool(np.isfinite(V).all()) and int(F.min()) >= 0 and int(F.max()) < len(V)
    payload["sound"] = sound
    if not sound:
        return
    a = F.astype(np.int64)
    b = np.roll(a, -1, axis=1)
    if len(V) <= 1 << _EDGE_VERTEX_BITS and a.size <= 1 << _EDGE_CORNER_BITS:
        # The corners of each edge next to one another, in the order of the corners. A stable argsort of the
        # edges' keys gave that order: a merge sort, 41 ms for 130,000 triangles in no order. The corner's
        # own number goes in the low bits of its key instead, and the keys are sorted as plain numbers
        # (numpy's fastest sort, and no two keys are equal): the same order, edges and corner edges, 12 ms
        shift = _EDGE_VERTEX_BITS
        key = np.minimum(a, b)
        key <<= shift
        key |= np.maximum(a, b)
        key = key.ravel()
        key <<= _EDGE_CORNER_BITS
        key |= np.arange(a.size, dtype=np.int64)
        key.sort()
        order = key & ((1 << _EDGE_CORNER_BITS) - 1)
        ks = key
        ks >>= _EDGE_CORNER_BITS
    else:
        shift = 32
        key = (np.minimum(a, b) << 32 | np.maximum(a, b)).ravel()
        order = np.argsort(key, kind="stable")
        ks = key[order]
    first = np.empty(len(ks), dtype=bool)
    first[0] = True
    np.not_equal(ks[1:], ks[:-1], out=first[1:])
    uniq = ks[first]
    corner_edge = np.empty(len(ks), dtype=np.intc)
    corner_edge[order] = np.cumsum(first) - 1
    edges = np.empty((len(uniq), 2), dtype=np.intc)
    edges[:, 0] = uniq >> shift
    edges[:, 1] = uniq & ((1 << shift) - 1)
    payload["edges"] = edges
    payload["corner_edge"] = corner_edge
    if payload.get("normals") is not None or payload.get("shade_flat"):
        return
    starts = np.flatnonzero(first)
    count = np.diff(np.append(starts, len(ks)))
    sharp = count > 2
    two = np.flatnonzero(count == 2)
    if len(two):
        c1, c2 = order[starts[two]], order[starts[two] + 1]
        fn = _face_normals(V, a)
        cos = np.einsum("ij,ij->i", np.take(fn, c1 // 3, axis=0), np.take(fn, c2 // 3, axis=0))
        sharp[two] = cos < np.cos(np.radians(SKIRT_SHARP_DEG))
    payload["sharp_edge"] = sharp


def _intc(values):
    """Contiguous, and 32-bit integers typed as C ``int``: what Blender's ``foreach_set`` copies at once
    (io.c_buf, which then finds nothing to do)."""
    a = np.ascontiguousarray(values)
    if a.dtype.kind in "iu" and a.dtype.itemsize == 4 and a.dtype.char != "i":
        a = a.astype(np.int32, copy=False).view(np.intc)
    return a


def _hand_over(payload) -> None:
    """The last numpy of a mesh tile's build, done here in the load thread. Each was a few microseconds of
    work, but a numpy call on an array of some size releases Python's lock, and Blender's main thread then
    waits for a load thread to give it back: ``face_mat.any()`` on 3,000 faces took 0.09 ms on average over
    Rome, the ``arange`` of the faces' first corners 0.07 to 0.11 ms with its ``foreach_set``, where the same
    calls take 0.003 ms alone (site/content/docs/dev/performance.md, "Round 8").

    * ``loop_start``: the first corner of each triangle, unsigned as Blender's RNA declares it;
    * ``face_mat`` typed as C ``int``, and ``face_mat_any``: whether any face uses a slot but the first;
    * ``sharp_any``: whether ``sharp_edge`` marks any edge;
    * ``sharp_face``, for a tile shaded flat: every face, as Blender's attribute takes it;
    * ``faces`` typed as C ``int``.
    """
    F = payload.get("faces")
    if F is None or payload.get("points"):
        return
    F = np.asarray(F)
    if F.ndim != 2 or F.shape[1] != 3 or not len(F):
        return
    n_f = len(F)
    payload["faces"] = _intc(F.astype(np.int32, copy=False))
    payload["loop_start"] = np.arange(0, n_f * 3, 3, dtype=np.uintc)
    fm = payload.get("face_mat")
    if fm is not None and len(fm) == n_f:
        fm = payload["face_mat"] = _intc(np.asarray(fm, dtype=np.int32))
        payload["face_mat_any"] = bool(fm.any())
    sharp = payload.get("sharp_edge")
    if sharp is not None:
        sharp = payload["sharp_edge"] = np.ascontiguousarray(sharp, dtype=bool)
        payload["sharp_any"] = bool(sharp.any())
    if payload.get("shade_flat"):
        payload["sharp_face"] = np.ones(n_f, dtype=bool)


def tile_matrices(payload, ecef) -> None:
    """A tile's own space to ECEF with the payload's offset folded in (``ecef``: its holder matrix, 4 x 4,
    float64), kept on the payload as ``tile_ecef``, and for a point tile its inverse, ``tile_ecef_inv`` (the
    tile's box in its own space, for the adaptive point size). Called in the load thread: the main thread's
    part is then one product with the scene's ENU matrix. The inverse goes through LAPACK, which releases
    Python's lock: 0.08 ms per tile on the main thread (median, measured on splat tiles, which had it worked
    out for nothing), for 0.006 ms of work."""
    M = np.asarray(ecef, dtype=np.float64).reshape(4, 4)
    off = payload.get("offset")
    if off:
        shift = np.eye(4)
        shift[:3, 3] = off
        M = M @ shift
    payload["tile_ecef"] = M
    if payload.get("points") and not payload.get("splats"):
        try:
            payload["tile_ecef_inv"] = np.linalg.inv(M)
        except np.linalg.LinAlgError:
            pass


SPLAT_SH_C0 = 0.28209479177387814          # Y00: colour = 0.5 + C0 * dc


def _splat_ready(payload) -> None:
    """A splat tile's attributes as Blender takes them, worked out here in the load thread: ``splat_base``
    (the spherical-harmonic DC term and the opacity, from the colours), and rotation, scale and harmonics as
    contiguous float32. The main thread only copies them (io._store_splat_attributes)."""
    rot, scl = payload.get("splat_rotation"), payload.get("splat_scale")
    if not payload.get("splats") or rot is None or scl is None:
        return
    n = len(payload["verts"])
    if len(rot) != n or len(scl) != n:
        return
    cols = payload.get("colors")
    if cols is not None and len(cols) == n:
        cols = np.asarray(cols, dtype=np.float32)
        # (colour - 0.5) / C0 on the whole rows, which are contiguous, then the opacity put back: three of
        # four columns at a time is a strided walk, 10 times slower
        base = np.subtract(cols, 0.5)
        base /= SPLAT_SH_C0
        base[:, 3] = cols[:, 3]
    else:
        base = np.empty((n, 4), dtype=np.float32)
        base[:, :3] = 0.0
        base[:, 3] = 1.0
    payload["splat_base"] = base
    payload["splat_rotation"] = np.ascontiguousarray(rot, dtype=np.float32)
    payload["splat_scale"] = np.ascontiguousarray(scl, dtype=np.float32)
    sh = payload.get("splat_sh")
    if sh:
        payload["splat_sh"] = [np.ascontiguousarray(c, dtype=np.float32) for c in sh]


def _drop_degenerate(payload) -> None:
    """Triangles that use a vertex twice, dropped here in the load thread with their corners' UVs and their
    material slot. Otherwise the build's checks send the whole mesh to Blender's ``validate()`` on the main
    thread (about 1 ms on an average tile). Google Photorealistic tiles have none."""
    F = payload.get("faces")
    if F is None or not len(F) or payload.get("points") or payload.get("faces_checked"):
        return
    F = np.asarray(F)
    bad = (F[:, 0] == F[:, 1]) | (F[:, 1] == F[:, 2]) | (F[:, 0] == F[:, 2])
    if not bad.any():
        return
    keep = ~bad
    n_f = len(F)
    payload["faces"] = np.ascontiguousarray(F[keep])
    fm = payload.get("face_mat")
    if fm is not None and len(fm) == n_f:
        payload["face_mat"] = np.ascontiguousarray(np.asarray(fm)[keep])
    corners = np.repeat(keep, 3)                     # per-corner arrays: three rows per triangle
    uv = payload.get("uvs")
    if uv is not None and len(uv) == n_f * 3:
        payload["uvs"] = np.ascontiguousarray(np.asarray(uv)[corners])
    ouv = payload.get("overlay_uvs")
    if ouv:
        payload["overlay_uvs"] = {tid: (np.ascontiguousarray(np.asarray(a)[corners]) if len(a) == n_f * 3 else a)
                                  for tid, a in ouv.items()}
