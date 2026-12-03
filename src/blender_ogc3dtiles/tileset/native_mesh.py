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
}
"""
from __future__ import annotations

import itertools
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


def _iter_primitives(model):
    """Yield (primitive, world_transform_row_major) for the default scene.
    Done in Python because the binding's for_each_primitive_in_scene cannot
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
                yield prim, T
        for c in (node.children or []):
            stack.append((c, T))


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
        out = out / float(np.iinfo(dtype).max)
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
        arr = arr.astype(dtype) if arr is not None else None
    return arr


def _splat_arrays(cs, model, prim, T, n):
    """Rotation (N,4 as Blender w,x,y,z), scale (N,3 metres) and spherical
    harmonics [(N,3) per coefficient, spec order] of a splat primitive,
    expressed in Blender's Z-up tile frame, or None when the primitive is
    not a splat cloud."""
    ri, si = _first_attr(prim, _SPLAT_ROTATION), _first_attr(prim, _SPLAT_SCALE)
    if ri is None or si is None:
        return None
    rot = _splat_attr(cs, model, ri, cs.gltf.AccessorViewVec4, np.float64)
    scl = _splat_attr(cs, model, si, cs.gltf.AccessorViewVec3, np.float64)
    if rot is None or scl is None or len(rot) != n or len(scl) != n:
        return None
    alpha = None
    src = _splat_source_opacity(model, prim, n)
    if src is not None and SPLAT_COVERAGE_BOOST_KEPT < 1.0:
        f, g, alpha = splat_unboost(*src)
        scl = scl.copy()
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
        rot = _quat_mul(_quat_from_matrix(Rn)[None, :], rot)
    scl = scl * float(np.cbrt(abs(np.linalg.det(R))) or 1.0)
    # glTF Y-up -> Blender Z-up is the rotation (x, y, z) -> (x, -z, y); the
    # ellipsoid is unchanged when the rotation is conjugated and the local
    # scale axes permuted the same way (the unit sphere is rotation invariant)
    rot = rot[:, [0, 2, 1, 3]] * np.array([1.0, -1.0, 1.0, 1.0])
    scl = scl[:, [0, 2, 1]]
    norm = np.linalg.norm(rot, axis=1, keepdims=True)
    norm[norm == 0] = 1.0
    rot = rot / norm
    rot_wxyz = rot[:, [3, 0, 1, 2]].astype(np.float32)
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
    return rot_wxyz, scl.astype(np.float32), sh, alpha


def extract_mesh_payload(cs, model, read_metadata=False, topology=True, textures=True):
    """Flatten every primitive of ``model``'s default scene into one mesh.
    Returns None when something is unsupported (caller falls back to GLB).
    ``read_metadata`` adds the feature metadata, see ``feature_meta``.
    ``topology=False``: the caller works out the edges and the hand-over arrays itself (``_topology``,
    ``_hand_over``): a globe or Image Plane tile, whose grid is made coarser first.
    ``textures=False``: the caller writes the texture files itself (``_write_textures``)."""
    prims = []
    for prim, T in _iter_primitives(model):
        prims.append((prim, T))
    if not prims:
        return None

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
    for prim, T in prims:
        mode = prim.mode if prim.mode is not None else _MODE_TRIANGLES
        pos = _as_array(cs.gltf.get_position_accessor_view(model, prim), np.float64)
        if pos is None:
            continue
        n = len(pos)
        # node transform (glTF space) then Y-up → Z-up
        p = pos @ T[:3, :3].T + T[:3, 3]
        p = p @ _YUP_TO_ZUP3.T
        verts.append(p.astype(np.float32))
        if read_metadata:
            feature_parts.append((n, feature_meta.primitive_features(cs, model, prim, n)))
            column_parts.append((n, feature_meta.point_columns(model, prim, n, _raw_accessor)))

        nrm = _as_array(cs.gltf.get_normal_accessor_view(model, prim), np.float64)
        if nrm is not None and len(nrm) == n:
            R = T[:3, :3]
            try:
                nmat = np.linalg.inv(R).T
            except np.linalg.LinAlgError:
                nmat = R
            nn = nrm @ nmat.T @ _YUP_TO_ZUP3.T
            norms = np.linalg.norm(nn, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            normals.append((nn / norms).astype(np.float32))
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
        idx = _as_array(idx_view, np.int64) if idx_view is not None else np.arange(n, dtype=np.int64)
        if idx is None:
            idx = np.arange(n, dtype=np.int64)
        if mode == _MODE_TRIANGLES:
            tris = idx[: (len(idx) // 3) * 3].reshape(-1, 3)
        elif mode == _MODE_TRIANGLE_STRIP:
            tris = _strip_to_triangles(idx)
        elif mode == _MODE_TRIANGLE_FAN:
            tris = _fan_to_triangles(idx)
        else:
            return None                       # lines etc.: let the GLB path handle it
        if len(tris) == 0:
            continue
        # drop degenerate / out-of-range triangles
        ok = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
        ok &= (tris < n).all(axis=1)
        tris = tris[ok]
        faces.append(tris + base)

        uv = _as_array(cs.gltf.get_tex_coord_accessor_view(model, prim, 0), np.float32)
        if uv is not None and len(uv) == n:
            loop_uv = uv[tris.reshape(-1)]
            loop_uv[:, 1] = 1.0 - loop_uv[:, 1]
            uvs.append(loop_uv)
        else:
            have_uvs = False
        # raster overlay texture coordinates cesium-native added for this tile
        n_tri_prims += 1
        seen = set()
        for tid, ouv in _overlay_coords(cs, model, prim, n, overlay_missing):
            overlay_uvs.setdefault(tid, []).append(ouv[tris.reshape(-1)])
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
    V = np.concatenate(verts)
    F = np.concatenate(faces).astype(np.int32) if faces else np.zeros((0, 3), np.int32)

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
            sh_out = [np.concatenate([s[i] for s in splat_sh]) for i in range(len(splat_sh[0]))]
    return finalize_payload(topology=topology, textures=textures, payload={
        "verts": V,
        "splats": splats,
        "splat_rotation": np.concatenate(splat_rot) if splats else None,
        "splat_scale": np.concatenate(splat_scale) if splats else None,
        "splat_sh": sh_out,
        "normals": np.concatenate(normals) if (have_normals and normals) else None,
        "faces": F,
        "uvs": np.concatenate(uvs) if (have_uvs and uvs and not all_points) else None,
        "overlay_uvs": ({tid: np.concatenate(parts) for tid, parts in point_overlays.items()
                         if len(parts) == n_point_prims} or None) if all_points else
                       ({tid: np.concatenate(parts) for tid, parts in overlay_uvs.items()
                         if tid not in overlay_missing and len(parts) == n_tri_prims} or None),
        "colors": np.concatenate(colors) if (have_colors and colors) else None,
        "face_mat": np.concatenate(face_mat) if face_mat else np.zeros(0, np.int32),
        "points": all_points,
        "materials": materials,
        "images": images,          # image index → payload (or None)
        "features": feature_meta.combine(cs, model, feature_parts, len(V)) if read_metadata else None,
        "vertex_columns": feature_meta.vertex_columns(column_parts, len(V)) if read_metadata else None,
        "texels": texels or None,
    })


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
    V = np.asarray(payload["verts"], dtype=np.float64)
    offset = V.mean(axis=0) if len(V) else np.zeros(3)
    V = V - offset
    payload["verts"] = V.astype(np.float32)
    payload["offset"] = [float(v) for v in offset]
    spacing = 0.0
    # fewer than 64 points: the area / N estimate is meaningless (a 1-point
    # root tile would get a 5 m blob) → 0 = "unknown", default radius
    if payload.get("points") and len(V) >= 64:
        # 5th..95th percentile extents: a few stray points must not inflate
        # the tile's footprint (and every point's radius) tenfold
        lo, hi = np.percentile(V, [5.0, 95.0], axis=0)
        ext = np.sort(hi - lo)[::-1]
        spacing = float(np.sqrt(max(ext[0] * ext[1], 1e-9) / (0.9 * len(V))))
    payload["point_spacing"] = spacing
    _drop_degenerate(payload)
    _unit_normals(payload)
    if topology:
        _topology(payload)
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


def _topology(payload) -> None:
    """What the build would otherwise work out on Blender's main thread, here in the load thread:

    * ``sound``: every index in range, every coordinate a number (else the build runs ``validate()``);
    * ``edges`` and ``corner_edge``: the mesh's unique edges and the edge of each face corner (corner k of a
      triangle goes from its vertex k to vertex k + 1, Blender's convention). Handed over, they spare the main
      thread ``update(calc_edges=True)``: 0.16 ms instead of 0.87 for 20,000 triangles (Blender 5.3), for
      about 3 ms of numpy here;
    * ``sharp_edge``, for a mesh without normals: what ``Mesh.set_sharp_from_angle(SKIRT_SHARP_DEG)`` marks.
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
    key = (np.minimum(a, b) << 32 | np.maximum(a, b)).ravel()
    order = np.argsort(key, kind="stable")          # the corners of each edge next to one another
    ks = key[order]
    first = np.empty(len(ks), dtype=bool)
    first[0] = True
    np.not_equal(ks[1:], ks[:-1], out=first[1:])
    uniq = ks[first]
    corner_edge = np.empty(len(ks), dtype=np.intc)
    corner_edge[order] = np.cumsum(first) - 1
    edges = np.empty((len(uniq), 2), dtype=np.intc)
    edges[:, 0] = uniq >> 32
    edges[:, 1] = uniq & 0xFFFFFFFF
    payload["edges"] = edges
    payload["corner_edge"] = corner_edge
    if payload.get("normals") is not None:
        return
    starts = np.flatnonzero(first)
    count = np.diff(np.append(starts, len(ks)))
    sharp = count > 2
    two = np.flatnonzero(count == 2)
    if len(two):
        c1, c2 = order[starts[two]], order[starts[two] + 1]
        P = np.asarray(V, dtype=np.float32)
        fn = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
        length = np.linalg.norm(fn, axis=1, keepdims=True)
        fn = np.where(length > 0, fn / np.where(length > 0, length, 1), 0)
        cos = np.einsum("ij,ij->i", fn[c1 // 3], fn[c2 // 3])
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
        base = np.empty((n, 4), dtype=np.float32)
        np.subtract(cols[:, :3], 0.5, out=base[:, :3])
        base[:, :3] /= SPLAT_SH_C0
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
    if F is None or not len(F) or payload.get("points"):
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
