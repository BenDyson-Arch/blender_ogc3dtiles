"""
tileset/native_backend.py
-------------------------
Real cesium-native backend for the OGC 3D Tiles extension, written against the
API actually exposed by github.com/calebbuffa/cesium-native-python
(``cesium.tiles.selection.Tileset`` + ``IPrepareRendererResources``).

Flow
----
* cesium-native does everything up to a decoded glTF ``Model`` per tile
  (tileset.json / implicit tiling / external tilesets, b3dm / i3dm / pnts /
  cmpt / glb unwrapping, Draco / meshopt / KTX2 decoding, SSE selection,
  LRU tile cache, sqlite HTTP cache).
* ``_GlbPreparer.prepare_in_load_thread`` (worker thread, GIL held) extracts
  numpy arrays from the Model (``native_mesh.extract_mesh_payload``) and records
  the tile ECEF transform. With *Direct mesh* off, or when extraction fails, it
  serialises the Model back to a GLB with ``GltfWriter`` instead (textures
  re-encoded to PNG only when they were KTX2).
* ``prepare_in_main_thread`` builds the Blender object at once through the UI
  callback, or queues the ``ReadyTile`` for the modal operator.
* ``update_view`` returns the keys of the tiles cesium-native wants rendered,
  the modal operator toggles visibility, ``free_tile`` reports evictions.

Nothing in here imports bpy; the Blender side lives in ui/__init__.py.
"""
from __future__ import annotations

import json
import math
import os
import struct
import tempfile
import threading
from collections import deque
from typing import NamedTuple

import numpy as np

from . import asset_fixes

_YUP_TO_ZUP = np.array([[1, 0, 0, 0],
                        [0, 0, -1, 0],
                        [0, 1, 0, 0],
                        [0, 0, 0, 1]], dtype=np.float64)   # glTF (x,y,z) -> (x,-z,y)
_ZUP_TO_YUP = _YUP_TO_ZUP.T                                 # inverse (rotation)


GLOBE_URL = "globe://wgs84"      # pseudo URL of the procedural ellipsoid tileset


class ReadyTile(NamedTuple):
    key: str          # stable id (content URL or tile id)
    glb_path: str     # GLB on disk (plus side PNGs for ex-KTX2 textures)
    aux_files: list
    transform_ecef: list   # 4x4 row-major nested lists: tile frame -> ECEF
    n_primitives: int
    rtc: list = None       # CESIUM_RTC / b3dm RTC_CENTER, tile frame (metres)
    up_axis: int = 1       # glTF up axis of the content: 0=X, 1=Y (default), 2=Z
    mesh_payload: dict = None   # native_mesh payload (direct mesh path); glb_path unused then


class NativeViewResult(NamedTuple):
    to_render: list
    to_unload: list
    stats: dict


# Extensions cesium-native has already applied/decoded; Blender's importer
# refuses any GLB that *requires* an extension it does not know, so drop them.
_APPLIED_EXTENSIONS = ("CESIUM_RTC", "KHR_draco_mesh_compression",
                       "EXT_meshopt_compression", "KHR_texture_basisu",
                       "EXT_structural_metadata", "EXT_mesh_features",
                       "EXT_instance_features", "KHR_materials_variants")


_LAST_RTC = [None]   # side channel from _glb_strip_basisu (called on one thread at a time per GLB)


def _glb_strip_basisu(glb: bytes, png_files: dict) -> bytes:
    """Rewrite the JSON chunk: textures point at plain PNGs instead of
    KHR_texture_basisu sources (Blender < 5.3 cannot read KTX2) and already
    applied extensions are removed from the extension lists."""
    if len(glb) < 20 or glb[:4] != b"glTF":
        return glb
    json_len = struct.unpack_from("<I", glb, 12)[0]
    doc = json.loads(glb[20:20 + json_len].decode("utf-8"))
    rest = glb[20 + json_len:]
    changed = False
    for k in ("extensionsRequired", "extensionsUsed"):
        lst = doc.get(k)
        if lst:
            kept = [e for e in lst if e not in _APPLIED_EXTENSIONS]
            if len(kept) != len(lst):
                changed = True
                if kept:
                    doc[k] = kept
                else:
                    doc.pop(k)
    rtc = None
    if "CESIUM_RTC" in doc.get("extensions", {}):
        # cesium-native leaves the model in glTF space; RTC is applied by the
        # renderer (us) as ENU · T_tile · Translate(rtc) · Yup→Zup · v
        c = doc["extensions"].pop("CESIUM_RTC").get("center")
        if isinstance(c, list) and len(c) == 3:
            rtc = [float(v) for v in c]
        if not doc["extensions"]:
            doc.pop("extensions")
        changed = True
    _LAST_RTC[0] = rtc
    for tex in doc.get("textures", []):
        ext = tex.get("extensions", {}).pop("KHR_texture_basisu", None)
        if ext is not None:
            tex["source"] = ext.get("source", tex.get("source", 0))
            changed = True
        if not tex.get("extensions"):
            tex.pop("extensions", None)
    for idx, path in png_files.items():
        if idx < len(doc.get("images", [])):
            img = doc["images"][idx]
            img.pop("bufferView", None)
            img["uri"] = os.path.basename(path)
            img["mimeType"] = "image/png"
            changed = True
    for k in ("extensionsRequired", "extensionsUsed"):
        if "KHR_texture_basisu" in doc.get(k, []):
            doc[k].remove("KHR_texture_basisu")
            changed = True
    if not changed:
        return glb
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js + rest
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def _val(x):
    """The binding exposes some accessors as properties, others as methods."""
    return x() if callable(x) else x


# Preparers of stopped streams. cesium-native keeps calling a tileset's
# preparer for the loads still in flight after the Tileset is dropped; if the
# Python object is gone by then, pybind11 finds no override and every such load
# logs "Tried to call pure virtual function IPrepareRendererResources...".
# Keeping the last few alive (marked retired, so they return at once) covers
# the seconds those loads take.
_RETIRED = deque(maxlen=8)


_PAYLOAD_KEEP = frozenset(("ply", "points", "splats", "voxel", "voxel_grid", "offset", "point_spacing"))


def _drop_payload(payload) -> None:
    """A tile built: its arrays (vertices, faces, UVs, decoded pixels, ~1.4 MB for a Google tile) are in Blender
    now, but cesium-native keeps the ReadyTile as the tile's render resource until it unloads it. Only the
    small fields later code reads stay (and "ply", whose file free_tile deletes when the tile was not built)."""
    if isinstance(payload, dict):
        for k in [k for k in payload if k not in _PAYLOAD_KEEP]:
            del payload[k]


class _GlbPreparer:
    """IPrepareRendererResources implementation (mixed into the cesium base
    class at runtime, see CesiumNativeBackend._make_preparer)."""

    _retired = False

    def _init_owner(self, owner):
        self._owner = owner

    # worker thread -------------------------------------------------------
    def prepare_in_load_thread(self, async_system, tlr, transform):
        rt = self._prepare_timed(async_system, tlr, transform)
        if rt is not None:
            self._owner._note_worker_done()
        return rt

    def _prepare_timed(self, async_system, tlr, transform):
        from . import timeline
        if not timeline.on():
            return self._prepare_in_load_thread(async_system, tlr, transform)
        req = tlr.completed_request
        url = _val(req.url) if req is not None else ""
        timeline.set_current(url)
        try:
            with timeline.span("prepare", url):
                return self._prepare_in_load_thread(async_system, tlr, transform)
        finally:
            timeline.set_current(None)

    def _prepare_in_load_thread(self, async_system, tlr, transform):
        if self._retired:
            return None
        cs = self._owner._cs
        model = tlr.model
        if model is None:
            return None
        req = tlr.completed_request
        url = _val(req.url) if req is not None else None
        try:
            up_axis = 1
            try:
                up_axis = int(tlr.gltf_up_axis)
            except Exception:
                pass
            T = np.asarray(transform, dtype=np.float64).reshape(4, 4).T.tolist()
            base = "tile_%d" % self._owner._next_id()
            key = url or base
            from . import voxels
            if voxels.is_voxel_model(model):
                # placed in prepare_in_main_thread, where the bounding volume is known
                raw = bytes(req.response.data) if req is not None and req.response is not None else b""
                shape = self._owner.root_shape()
                if shape == "cylinder":
                    print("[3DTiles/native] cylinder voxel tiles are not supported, skipped")
                    return None
                payload = voxels.tile_payload(cs, model, raw, shape == "box", self._owner.voxel_grids)
                if payload is not None:
                    return ReadyTile(key, "", [], np.eye(4).tolist(), 0, None, up_axis, payload) if payload else None
            if self._owner.direct_mesh:
                try:
                    from . import native_mesh
                    from .timeline import span
                    with span("extract"):            # includes weld / seam / pixels / ply (load timeline)
                        payload = native_mesh.extract_mesh_payload(cs, model, self._owner.read_metadata)
                except Exception as exc:          # noqa: BLE001
                    payload = None
                    print("[3DTiles/native] direct mesh failed for %s, using GLB: %r" % (url, exc))
                if payload is not None:
                    rtc = None
                    try:
                        # a property in the binding (calling it raised and
                        # dropped every b3dm RTC_CENTER on this path)
                        ext = model.ext_cesium_rtc
                        if callable(ext):
                            ext = ext()
                        if ext is not None and len(ext.center) == 3:
                            rtc = [float(v) for v in ext.center]
                    except Exception:
                        pass
                    n_prims = int(len(payload["faces"])) if not payload["points"] else int(len(payload["verts"]))
                    return ReadyTile(key, "", [], T, n_prims, rtc, up_axis, payload)
            png_files = {}
            tmpdir = self._owner._tmpdir
            # KTX2 images were transcoded to RGBA8 by cesium-native (we set
            # no GPU targets); write them out as PNG for Blender.
            for i, img in enumerate(model.images):
                asset = img.asset
                if asset is None:
                    continue
                mime = (img.mime_type or "").lower()
                if "ktx" in mime or (img.buffer_view < 0 and not img.uri):
                    if int(asset.compressed_pixel_format) != 0:
                        continue
                    png = cs.gltf.content.ImageManipulation.save_png(asset)
                    p = os.path.join(tmpdir, "%s_img%d.png" % (base, i))
                    with open(p, "wb") as fh:
                        fh.write(bytes(png))
                    png_files[i] = p
            cs.gltf.content.GltfUtilities.collapse_to_single_buffer(model)
            if len(model.buffers) > 1:
                # EXT_meshopt_compression: cesium-native decodes into new buffers and leaves the empty
                # "fallback" buffer behind, which no buffer view uses any more (3D BAG)
                cs.gltf.content.GltfUtilities.remove_unused_buffers(model)
            buf = model.buffers[0].cesium.data if model.buffers else np.zeros(0, np.uint8)
            res = cs.gltf.writer.GltfWriter().write_glb(model, bytes(buf))
            glb = bytes(res.gltf_bytes)
            _LAST_RTC[0] = None
            glb = _glb_strip_basisu(glb, png_files)   # always: drops applied extensions
            rtc = _LAST_RTC[0]
            try:
                up_axis = int(tlr.gltf_up_axis)
            except Exception:
                up_axis = 1
            path = os.path.join(tmpdir, base + ".glb")
            with open(path, "wb") as fh:
                fh.write(glb)
            n_prims = sum(len(m.primitives) for m in model.meshes)
            # binding hands glm matrices over column-major (arr[col, row]):
            # transposed above into row-major with translation in column 3
            return ReadyTile(key, path, list(png_files.values()), T, n_prims, rtc, up_axis)
        except Exception as exc:  # never let an exception cross into C++
            print("[3DTiles/native] prepare failed for %s: %r" % (url, exc))
            return None

    # main thread ---------------------------------------------------------
    def prepare_in_main_thread(self, tile, load_result):
        """Runs on Blender's main thread (inside our tick). If the UI installed
        ``on_main_thread_ready`` we build the Blender object right here, so
        cesium-native only considers the tile renderable once it really is on
        screen (no holes while our import queue catches up). Otherwise queue."""
        if load_result is None or self._retired:
            return None
        from . import timeline
        if timeline.on():
            try:
                lv, up = 0, tile.parent
                while up is not None and lv < 64:
                    lv, up = lv + 1, up.parent
                timeline.add("ready", load_result.key, (lv, float(tile.geometric_error)))
            except Exception:                 # noqa: BLE001
                timeline.add("ready", load_result.key, None)
        payload = load_result.mesh_payload
        if payload is not None and "unit_verts" in payload:
            self._owner.place_voxels(tile, payload)
        try:                                  # for Show tile bounds: 3D Tiles volumes
            self._owner.tile_volumes[load_result.key] = volume_shape(tile.bounding_volume)
        except Exception:                     # noqa: BLE001
            pass
        try:                                  # the dataset of an aggregate tileset this tile belongs to
            ds = _dataset_of(tile, self._owner._dataset_cache)
            if ds is not None:
                self._owner.tile_dataset[load_result.key] = ds
        except Exception as exc:              # noqa: BLE001
            if not self._owner._dataset_warned:
                self._owner._dataset_warned = True
                print("[3DTiles/native] dataset of %s: %r" % (load_result.key, exc))
        try:                                  # adaptive point size: its box, and its ADD-refined parent
            self._note_links(tile, load_result.key)
        except Exception as exc:              # noqa: BLE001
            if not self._owner._links_warned:
                self._owner._links_warned = True
                print("[3DTiles/native] parent of %s: %r" % (load_result.key, exc))
        try:                                  # its ancestors, by tile id (the UI shows families together)
            tid = tile.tile_id_string
            if tid:
                self._owner.key_of_tid[tid] = load_result.key
            chain, up, hops = [], tile.parent, 0
            while up is not None and hops < 64:
                t = up.tile_id_string
                if t:
                    chain.append(t)
                up, hops = up.parent, hops + 1
            self._owner.tile_ancestors[load_result.key] = tuple(chain)
        except Exception:                     # noqa: BLE001
            pass
        try:                                  # where the tile sits in the hierarchy
            level, up = 0, tile.parent
            while up is not None and level < 64:
                level, up = level + 1, up.parent
            from .feature_meta import tile_values
            self._owner.tile_info[load_result.key] = tile_values(level, tile.geometric_error)
        except Exception as exc:              # noqa: BLE001
            print("[3DTiles/native] tile level of %s: %r" % (load_result.key, exc))
        from . import tex_lod
        if tex_lod.CONFIG["enabled"] and isinstance(payload, dict) and any(
                isinstance(ip, dict) and ip.get("mips") for ip in (payload.get("images") or {}).values()):
            try:                              # texture detail by screen size: what this tile needs now
                leaf = tex_lod.LEAF_FULL and (int(tile.child_count) == 0 or float(tile.geometric_error) <= 0.0)
                sph = tex_lod.shape_sphere(self._owner.tile_volumes.get(load_result.key))
                payload["tex_need"] = math.inf if leaf else tex_lod.need_px(sph, self._owner._lod_views)
                self._owner._tile_ref[load_result.key] = tile     # until free_tile: for more texels later
            except Exception as exc:          # noqa: BLE001
                payload.pop("tex_need", None)
                print(f"[3DTiles/native] texture detail of {load_result.key}: {exc!r}")
        cb = self._owner.on_main_thread_ready
        if cb is not None:
            try:
                if cb(load_result):
                    _drop_payload(load_result.mesh_payload)
                    return load_result
            except Exception as exc:          # noqa: BLE001
                print("[3DTiles/native] main-thread build failed for %s: %r" % (load_result.key, exc))
        with self._owner._lock:
            self._owner._ready.append(load_result)
        return load_result

    def free_tile(self, tile, load_result, main_result):
        rt = main_result or load_result
        if rt is not None:
            from . import timeline
            timeline.add("free", rt.key)
            self._owner.tile_info.pop(rt.key, None)     # (tile_ancestors stays: the hierarchy does not change)
            self._owner.tile_volumes.pop(rt.key, None)
            self._owner.tile_dataset.pop(rt.key, None)
            self._owner.tile_boxes.pop(rt.key, None)
            self._owner.tex_lod.pop(rt.key, None)
            self._owner._tile_ref.pop(rt.key, None)
            with self._owner._lock:
                self._owner._freed.append(rt.key)
            files = [rt.glb_path] + list(rt.aux_files)
            ply = (rt.mesh_payload or {}).get("ply") if main_result is None else None
            if ply:                           # written on the worker, never built: no object reads it
                files.append(ply.get("path"))
            for p in files:
                if not p:
                    continue
                try:
                    os.unlink(p)
                except OSError:
                    pass

    # raster overlays ------------------------------------------------------
    # cesium-native drapes an overlay by adding _CESIUMOVERLAY_<id> texture
    # coordinates to each tile's glTF (carried by native_mesh) and calling
    # these hooks with the raster tile that covers it; the Blender side (ui /
    # overlays.py) consumes the events queued here.
    def prepare_raster_in_load_thread(self, image):
        """Worker thread: decoded raster → float RGBA rows bottom-up (Blender
        image layout), no bpy here."""
        if self._retired:
            return None
        try:
            w, h, c = int(image.width), int(image.height), int(image.channels)
            if w <= 0 or h <= 0 or int(image.bytes_per_channel) != 1 or c not in (1, 2, 3, 4):
                return None
            px = np.asarray(image.pixel_data, dtype=np.uint8)
            if px.size < w * h * c:
                return None
            px = px[: w * h * c].reshape(h, w, c)
            if c == 1:
                px = np.repeat(px, 3, axis=2)
                c = 3
            elif c == 2:
                px = np.concatenate([np.repeat(px[:, :, :1], 3, axis=2), px[:, :, 1:2]], axis=2)
                c = 4
            if c == 3:
                px = np.concatenate([px, np.full((h, w, 1), 255, np.uint8)], axis=2)
            f = (px[::-1].astype(np.float32) / 255.0).ravel()
            return {"w": w, "h": h, "pixels": f}
        except Exception as exc:          # noqa: BLE001
            print("[3DTiles/native] raster prepare failed: %r" % (exc,))
            return None

    def prepare_raster_in_main_thread(self, raster_tile, load_result):
        """Main thread (inside tick): the raster becomes a bpy Image."""
        if not load_result or self._retired:
            return None
        try:
            uid = raster_tile.overlay.name
        except Exception:                     # noqa: BLE001
            uid = ""
        from ..overlays import is_clip_uid
        if not is_clip_uid(uid):
            # decoded pixels as they are: written into each tile material's own image at attach (overlays.
            # attach_pixels), so no image is made or packed here and none is assigned per tile
            return {"pixels": load_result["pixels"], "w": load_result["w"], "h": load_result["h"]}
        try:
            import bpy  # noqa: PLC0415
            name = "OGC3D Overlay %s" % self._owner._next_id()
            img = bpy.data.images.new(name, load_result["w"], load_result["h"], alpha=True)
            img.colorspace_settings.name = "sRGB"
            img.pixels.foreach_set(load_result["pixels"])
            try:
                img.pack()                # survives save / reload of the .blend
            except Exception:
                pass
            return {"image": img.name}
        except Exception as exc:          # noqa: BLE001
            print("[3DTiles/native] raster image failed: %r" % (exc,))
            return None

    def _note_links(self, tile, key) -> None:
        """Point tiles only. The tile's box, and who is whose parent among the tiles that have content: looked
        up from the child and from the parent, since either may be ready first."""
        if not (key and self._owner.direct_mesh):
            return
        owner = self._owner
        obb = tile.bounding_volume.as_oriented_bounding_box()
        # glm hands matrices over column-major: half_axes[i] is the i-th half axis
        owner.tile_boxes[key] = (np.asarray(obb.center, np.float64), np.asarray(obb.half_axes, np.float64))

        def adds(t) -> bool:
            return "ADD" in str(getattr(t, "refine", "")).upper()

        up, hops = tile.parent, 0
        while up is not None and hops < 4:           # past tiles without content
            pk = self._tile_key(up)
            if pk is not None:
                if adds(up) and pk != key:
                    owner._links.append((key, pk))
                break
            up, hops = up.parent, hops + 1
        if adds(tile):
            stack = [(c, 0) for c in tile.children]
            while stack:
                c, depth = stack.pop()
                ck = self._tile_key(c)
                if ck is not None:
                    if ck != key:
                        owner._links.append((ck, key))
                elif depth < 2:
                    stack.extend((g, depth + 1) for g in c.children)

    @staticmethod
    def _tile_key(tile):
        try:
            rr = tile.content.render_content.render_resources
        except Exception:
            return None
        return rr.key if isinstance(rr, ReadyTile) else None

    def attach_raster_in_main_thread(self, tile, tex_id, raster_tile, main_res, translation, scale):
        key = self._tile_key(tile)
        if key is None or not main_res:
            return
        try:
            uid = raster_tile.overlay.name
        except Exception:
            uid = ""
        with self._owner._lock:
            self._owner._overlay_events.append(
                ("attach", key, int(tex_id), uid, main_res["image"] if "image" in main_res else main_res,
                 (float(translation[0]), float(translation[1])),
                 (float(scale[0]), float(scale[1]))))

    def detach_raster_in_main_thread(self, tile, tex_id, raster_tile, main_res):
        key = self._tile_key(tile)
        if key is None:
            return
        try:
            uid = raster_tile.overlay.name
        except Exception:
            uid = ""
        with self._owner._lock:
            self._owner._overlay_events.append(("detach", key, int(tex_id), uid))

    def free_raster(self, raster_tile, load_result, main_result):
        if main_result and "image" in main_result:
            with self._owner._lock:
                self._owner._overlay_events.append(("free", main_result["image"]))


def decode_braces(url: str) -> str:
    """Templates copied from a browser's address bar have their braces percent-encoded."""
    for coded, brace in (("%7B", "{"), ("%7b", "{"), ("%7D", "}"), ("%7d", "}")):
        url = url.replace(coded, brace)
    return url


def xyz_template(url: str) -> str:
    """XYZ convention ({y} = 0 at the north, as OSM / Esri / MapLibre templates
    use it) to cesium-native's placeholders, whose {y} is TMS order (0 at the
    south); the user writes {-y} for a TMS-ordered server. cesium-native knows
    neither a Bing quadkey ({q}) nor a subdomain range ({0-3}): they become
    tokens that asset_fixes.expand_tile_tokens fills in on each request."""
    from .asset_fixes import tile_tokens  # noqa: PLC0415
    return tile_tokens(decode_braces(url)).replace("{y}", "{reverseY}").replace("{-y}", "{y}")


def _volume_excluder(base, boxes, mode, joined):
    """ITileExcluder for what cesium-native can't test: boxes, and polygons
    that must agree with them (``joined``, native excluders). Python, called on
    the main thread for each tile visited."""
    from .. import clipping
    _want, every = clipping.box_rule(mode)

    class VolumeExcluder(base):
        def __init__(self):
            super().__init__()
            self.joined = joined                # kept alive with this excluder

        def start_new_frame(self):
            for j in joined:
                j.start_new_frame()

        def should_exclude(self, tile):
            if boxes:
                obb = tile.bounding_volume.as_oriented_bounding_box()
                cut = clipping.boxes_cut(obb.center.tolist(), obb.half_axes.tolist(), boxes, mode)
                if not (every and cut):         # settled by the boxes alone
                    return cut
            return all(j.should_exclude(tile) for j in joined)

    return VolumeExcluder()


def _flag(v) -> bool:
    return bool(v() if callable(v) else v)


def _tile_url(tile) -> str:
    u = tile.tile_id_string
    return str(u() if callable(u) else u)


def _dataset_excluder(base):
    """ITileExcluder that leaves hidden datasets out, and gives each moved dataset a selection of its own
    (dataset_empties). cesium-native selects once per view group; before each pass the backend says whose pass
    it is:

      only = None       the main pass, for the real camera: the moved datasets are left out
      only = {URLs}     the pass of a camera moved the other way: nothing but these datasets

    A dataset is cut at its external tile, so what is left out is never visited, let alone loaded."""

    class DatasetExcluder(base):
        def __init__(self):
            super().__init__()
            self.moved = frozenset()            # URLs of every moved dataset
            self.hidden = frozenset()           # URLs of the datasets hidden in Blender: in no pass
            self.known = {}                     # the backend's dataset cache: URL -> (URL, centre) or False
            self.only = None

        def start_new_frame(self):
            pass

        def should_exclude(self, tile):
            url = _tile_url(tile)
            if url in self.hidden:
                return True
            only = self.only
            if only is None:
                return url in self.moved
            if url in only:
                return False
            if self.known.get(url):
                return True                     # another dataset
            if _flag(tile.is_empty_content) or _flag(tile.is_render_content):
                return False                    # a grouping tile, or a loaded tile: reached through its dataset
            up, n = tile.parent, 0              # not loaded yet: inside one of these datasets, or another one?
            while up is not None and n < 256:
                if _tile_url(up) in only:
                    return False
                up, n = up.parent, n + 1
            return True

    return DatasetExcluder()


def _dataset_of(tile, cache):
    """(URL, ECEF centre) of the dataset a tile belongs to, or None. A dataset is the topmost external tileset
    above the tile, and only when everything above it is a grouping tile without content: an aggregate
    tileset.json, a tree of cells whose leaves are other tilesets. A tileset that pages its own hierarchy
    through external files (Google Photorealistic 3D Tiles) has content above them and gets no dataset."""
    top, up, n = None, tile.parent, 0
    chain = []
    while up is not None and n < 256:
        chain.append(up)
        up, n = up.parent, n + 1
    # the last of the chain is cesium-native's own root, an external tile standing for the tileset.json itself
    for i, t in enumerate(chain[:-1]):
        if _flag(t.is_external_content):
            top = i
    if top is None:
        return None
    ext = chain[top]
    url = ext.tile_id_string
    url = str(url() if callable(url) else url)
    if not url:
        return None
    hit = cache.get(url)
    if hit is None:
        ok = all(not _flag(t.is_render_content) for t in chain[top + 1:])
        from ..dataset_empties import volume_centre
        hit = cache[url] = (url, volume_centre(volume_shape(ext.bounding_volume))) if ok else False
    return hit or None


def volume_shape(bv):
    """A tile's 3D Tiles bounding volume as plain data, in ECEF:
    ("region", (west, south, east, north, min h, max h)) in radians and metres,
    ("sphere", centre, radius) or ("box", centre, three half axes). Other
    volumes (S2 cells, cylinders) come as cesium-native's enclosing box."""
    import re
    region = bv.bounding_region
    if region is not None:
        r = region.rectangle
        return ("region", (float(r.west), float(r.south), float(r.east), float(r.north),
                           float(region.minimum_height), float(region.maximum_height)))
    m = re.search(r"BoundingSphere\(radius=([-+0-9.eE]+)", repr(bv))
    if m:
        c = bv.center() if callable(bv.center) else bv.center
        return ("sphere", tuple(float(v) for v in c), float(m.group(1)))
    obb = bv.as_oriented_bounding_box()
    # glm hands matrices over column-major: half_axes[i] is the i-th half axis
    return ("box", tuple(float(v) for v in obb.center),
            tuple(tuple(float(v) for v in ax) for ax in np.asarray(obb.half_axes, np.float64)))


def _make_overlay(cs, spec):
    """cesium-native RasterOverlay for an overlay list entry (see props.OVERLAY_KINDS)."""
    ro = cs.raster_overlays
    uid = spec["uid"]
    kind = spec.get("kind", "URL")
    url = (spec.get("url") or "").strip()
    key = (spec.get("key") or "").strip()
    layer = (spec.get("layer") or "").strip()
    lo, hi = int(spec.get("min_level", 0)), int(spec.get("max_level", 19))
    headers = [("User-Agent", "blender_ogc3dtiles (cesium-native)")]
    oo = ro.RasterOverlayOptions()
    oo.maximum_screen_space_error = float(spec.get("detail_px", 4.0))
    if kind == "DEBUG":
        return ro.DebugColorizeTilesRasterOverlay(uid, oo)
    if kind == "CLIP":
        # clipping mask: polygons rasterised to one channel, 255 inside (or
        # outside with "invert"); the tile material turns it into transparency
        geo = cs.geospatial
        polys = [geo.CartographicPolygon(np.asarray(p, np.float64)) for p in spec["polygons"]]
        oo.maximum_screen_space_error = float(spec.get("detail_px", 2.0))
        return ro.RasterizedPolygonsOverlay(uid, polys, bool(spec.get("invert")),
                                            geo.Ellipsoid.WGS84, geo.GeographicProjection(), oo)
    if kind == "URL":
        o = ro.UrlTemplateRasterOverlayOptions()
        o.minimum_level, o.maximum_level = lo, hi
        return ro.UrlTemplateRasterOverlay(uid, xyz_template(url), headers, o, oo)
    if kind == "TMS":
        o = ro.TileMapServiceRasterOverlayOptions()
        o.minimum_level, o.maximum_level = lo, hi
        return ro.TileMapServiceRasterOverlay(uid, url, headers, o, oo)
    if kind == "WMTS":
        o = ro.WebMapTileServiceRasterOverlayOptions()
        o.layer = layer
        o.style = spec.get("style") or "default"
        o.tile_matrix_set_id = spec.get("matrix_set") or "GoogleMapsCompatible"
        o.format = spec.get("image_format") or "image/png"
        o.minimum_level, o.maximum_level = lo, hi
        return ro.WebMapTileServiceRasterOverlay(uid, url, headers, o, oo)
    if kind == "WMS":
        o = ro.WebMapServiceRasterOverlayOptions()
        o.layers = layer
        o.format = spec.get("image_format") or "image/png"
        o.minimum_level, o.maximum_level = lo, hi
        return ro.WebMapServiceRasterOverlay(uid, url, headers, o, oo)
    if kind == "ION":
        return ro.IonRasterOverlay(uid, int(url), key, oo)
    if kind == "BING":
        return ro.BingMapsRasterOverlay(uid, url or "https://dev.virtualearth.net", key,
                                        layer or "Aerial", "", oo)
    if kind == "GOOGLE":
        p = ro.GoogleMapTilesNewSessionParameters()
        p.key = key
        p.map_type = layer or "satellite"
        p.language = "en-US"
        p.region = "US"
        return ro.GoogleMapTilesRasterOverlay(uid, p, oo)
    return None


_SHARED = {}          # cache_dir → (task_processor, async_system, accessor)
_NET = {}             # cache_dir → the network-threads accessor below it (asset_fixes, resize())
_NET_DEMAND = {}      # cache_dir → {backend id: requests it may have in flight}
OVERLAY_LOADS = 20    # raster overlay tiles in flight per overlay (cesium-native's own default)


def _net_demand(key, owner, n):
    """A tileset's requests in flight (``n``; 0 when it stops): the shared network pool follows the sum."""
    d = _NET_DEMAND.setdefault(key, {})
    if n > 0:
        d[owner] = int(n)
    else:
        d.pop(owner, None)
    net = _NET.get(key)
    if net is not None:
        try:
            net.resize(sum(d.values()))
        except Exception as exc:      # noqa: BLE001
            print(f"[3DTiles/native] network threads: {exc!r}")
_LOCK_HANDLE = []     # keeps the cache lock file open for the process lifetime


def _cache_db_path(cache_dir):
    """One sqlite file per *process*: cesium-native's SqliteCache has no busy
    timeout, so a second Blender on the same file logs 'database is locked'
    for every request. Hold a lock file; if another process already holds it,
    use a pid-suffixed database instead."""
    os.makedirs(cache_dir, exist_ok=True)
    lock_path = os.path.join(cache_dir, "http-cache.lock")
    try:
        fh = open(lock_path, "a+")
        if os.name == "nt":
            import msvcrt  # noqa: PLC0415
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # noqa: PLC0415
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _LOCK_HANDLE.append(fh)
        return os.path.join(cache_dir, "http-cache.sqlite")
    except OSError:
        print("[3DTiles/native] HTTP cache in use by another process, using a private one")
        return os.path.join(cache_dir, "http-cache-%d.sqlite" % os.getpid())


def _shared_externals(cs, cache_dir, max_loads):
    """Task processor, AsyncSystem and (caching) accessor shared by every
    tileset of this process: several CachingAssetAccessors on one sqlite file
    lock each other out ('database is locked' on every request)."""
    key = cache_dir or ""
    ent = _SHARED.get(key)
    if ent is not None:
        return ent
    tp = cs.async_.NativeTaskProcessor()
    asys = cs.async_.AsyncSystem(tp)
    copts = cs.curl.CurlAssetAccessorOptions()
    copts.user_agent = "blender-ogc3dtiles/0.6.10-preview.21 cesium-native-python"   # manifest version
    try:
        # the manylinux curl only knows Red Hat's CA bundle path; on other Linux
        # distributions every HTTPS request fails without a CA file (issue 9)
        import certifi
        copts.certificate_file = certifi.where()
    except Exception as e:                  # noqa: BLE001
        print(f"[3DTiles] no certifi CA bundle: {e}")
    inner = cs.curl.CurlAssetAccessor(copts)
    inner = asset_fixes.make_network_threads_accessor(cs, inner, max_loads)   # requests off the decoding threads
    _NET[key] = inner
    from . import timeline
    inner = timeline.make_net_accessor(cs, inner)      # load timeline: requests that went to the network
    if cache_dir:
        # tilesets on a NAS: served with an ETag so the cache below keeps them
        inner = asset_fixes.make_network_file_accessor(cs, inner)
    # some hosts serve pre-gzipped .json/.b3dm without Content-Encoding
    inner = cs.async_.GunzipAssetAccessor(inner)
    if cache_dir:
        accessor = cs.async_.CachingAssetAccessor(inner, _cache_db_path(cache_dir))
    else:
        accessor = inner
    accessor = asset_fixes.make_accessor(cs, accessor)
    ent = (tp, asys, accessor)
    _SHARED[key] = ent
    return ent


class CesiumNativeBackend:
    name = "cesium-native-python"

    def __init__(self, max_sse=16.0, cache_dir=None,
                 max_cached_mb=512, max_simultaneous_loads=20,
                 max_dist=float("inf"), detail_falloff=600.0, direct_mesh=True, read_metadata=False,
                 cache_network_files=False,
                 voxel_grids=False, voxel_exaggeration=1.0, **_ignored):
        self._max_sse = max_sse
        self.read_metadata = bool(read_metadata)
        self.tile_info = {}                     # tile key -> {column: value} (feature_meta.TILE_COLUMNS)
        # the hierarchy, for the UI (ancestor_keys): tile key -> its ancestors' tile ids, nearest first, and
        # tile id -> key; kept after a free (a tile's place never changes, a chain through unloaded tiles
        # stays whole)
        self.tile_ancestors = {}
        self.key_of_tid = {}
        self.tile_volumes = {}                  # tile key -> volume_shape(), in ECEF
        self.tile_dataset = {}                  # tile key -> (external tileset URL, its centre in ECEF)
        self.tile_boxes = {}                    # tile key -> (centre, half axes as rows), in ECEF
        self._links = []                        # (tile key, key of its ADD-refined parent): see octree_mask
        self._links_warned = False
        self._dataset_cache = {}
        self._dataset_warned = False
        self.voxel_grids = bool(voxel_grids)    # keep the whole grid of voxel tiles (Volume, lookup)
        self.voxel_exaggeration = float(voxel_exaggeration)
        self.direct_mesh = bool(direct_mesh)   # numpy -> bpy mesh instead of GLB re-import
        asset_fixes.NETWORK_FILE_CACHE[0] = bool(cache_network_files)
        self.on_main_thread_ready = None        # UI callback: ReadyTile -> bool (built now?)
        # tiles waiting for the main thread, between updates (the UI batches them, see ready_estimate)
        self._worker_done = 0
        self._ready_at_update = 0
        self._done_lock = threading.Lock()
        self.main_thread_ms = 12.0              # cesium-native main-thread load budget per tick
        self._max_dist = max_dist              # cesium-native culls by fog/frustum; kept for parity
        self._detail_falloff = detail_falloff
        self._cache_dir = cache_dir
        self._max_cached_bytes = int(max_cached_mb) * 1024 * 1024
        self._max_loads = max_simultaneous_loads
        self._cs = None
        self._tileset = None
        self._asys = None
        self._tp = None
        self._accessor = None
        self._prr = None
        self._lock = threading.Lock()
        self._ready = []
        self._freed = []
        self._overlay_events = []
        self._overlays = {}                     # uid -> RasterOverlay
        self._excluders = {}                    # uid -> RasterizedPolygonsTileExcluder
        self._ds_excluder = None                # _dataset_excluder, while a dataset is moved
        self._ds_groups = {}                    # frozenset of dataset URLs -> TilesetViewGroup
        self._globe = False                     # procedural ellipsoid tileset
        self._rendered = set()
        # texture detail by screen size (tex_lod): key -> [width written, full width, image index] of the tiles
        # written below full resolution; their cesium-native tile until free_tile; the views of the last update
        self.tex_lod = {}
        self._tile_ref = {}
        self._lod_views = []
        self._tex_up = []
        self._tex_check_t = 0.0
        self._counter = 0
        self._tmpdir = tempfile.mkdtemp(prefix="ogc3dtiles_native_")
        self.last_error = None

    def _next_id(self):
        with self._lock:
            self._counter += 1
            return self._counter

    # ---------------------------------------------------------------- setup
    def _import_cesium(self):
        if self._cs is None:
            import cesium  # noqa: PLC0415
            import cesium.tiles.selection  # noqa: F401
            import cesium.gltf.content  # noqa: F401
            import cesium.gltf.writer  # noqa: F401
            import cesium.curl  # noqa: F401
            import cesium.tiles.content  # noqa: F401
            # without this every tile is "unknown content" and fails to load
            cesium.tiles.content.register_all_tile_content_types()
            self._cs = cesium
        return self._cs

    def _make_preparer(self):
        cs = self._cs
        Base = cs.tiles.selection.IPrepareRendererResources

        class _Preparer(Base, _GlbPreparer):
            pass

        p = _Preparer()
        p._init_owner(self)
        return p

    def load_tileset(self, url, ion_token, options):
        cs = self._import_cesium()
        sel = cs.tiles.selection
        self._tp, self._asys, self._accessor = _shared_externals(cs, self._cache_dir, self._max_loads)
        self._prr = self._make_preparer()
        # terrain loaders add a credit: without a system they crash on the main thread
        self._credits = cs.utility.CreditSystem()
        ext = sel.TilesetExternals(self._accessor, self._prr, self._asys, self._credits)

        opts = sel.TilesetOptions()
        opts.maximum_screen_space_error = float(self._max_sse)
        opts.maximum_cached_bytes = self._max_cached_bytes
        opts.maximum_simultaneous_tile_loads = self._max_loads
        opts.enable_occlusion_culling = False
        opts.enable_fog_culling = False    # fog would cull the far side of wide orthographic frames
        opts.preload_siblings = False      # fewer speculative imports on the main thread
        # cesium-native's default (CesiumJS and Cesium for Unreal too): with it on, a parent kept its children
        # back until the off-screen siblings were in as well, and those siblings loaded at the on-screen tiles'
        # priority (load-order audit: fill t90 -15..25 %, a third fewer tiles built and never shown, off);
        # the price is a brief hole where a refining tile's child is not loaded yet when the view turns
        opts.forbid_holes = False
        # budget for prepare_in_main_thread work per update (ms); our mesh
        # build runs inside it, so this replaces the UI's imports_per_tick
        opts.main_thread_loading_time_limit = float(self.main_thread_ms)
        opts.enable_lod_transition_period = False
        # No GPU formats -> KTX2 is transcoded to plain RGBA8 we can PNG-encode
        opts.content_options.ktx2_transcode_targets = cs.gltf.Ktx2TranscodeTargets()
        if options.get("request_headers"):
            opts.request_headers = list(options["request_headers"].items())

        def _on_error(details):
            self.last_error = "%s: %s" % (details.status_code, details.message)
            print("[3DTiles/native] load error " + self.last_error)
        opts.load_error_callback = _on_error

        u = url.strip()
        if u == GLOBE_URL:
            # procedural WGS84 ellipsoid (quadtree of ellipsoid patches), the
            # surface raster overlays are draped on when there is no tileset
            self._tileset = sel.EllipsoidTilesetLoader.create_tileset(ext, opts)
            self._globe = True
        elif u.startswith("ion://"):
            self._tileset = sel.Tileset(ext, int(u[6:]), ion_token or "", opts)
        elif u.isdigit() and ion_token:
            self._tileset = sel.Tileset(ext, int(u), ion_token, opts)
        else:
            self._tileset = sel.Tileset(ext, u, opts)
        self._update_net_demand()
        for spec in options.get("overlays") or []:
            self.add_overlay(spec)

    # ------------------------------------------------------- raster overlays
    def add_overlay(self, spec):
        """spec: dict(uid, kind, url, key, layer, style, matrix_set,
        image_format, min_level, max_level). The overlay is named by its uid
        so raster tiles can be traced back to the list entry."""
        if self._tileset is None:
            return False
        try:
            ov = _make_overlay(self._cs, spec)
        except Exception as exc:          # noqa: BLE001
            self.last_error = "overlay %s: %r" % (spec.get("uid"), exc)
            print("[3DTiles/native] " + self.last_error)
            return False
        if ov is None:
            return False
        self._tileset.overlays.add(ov)
        self._overlays[spec["uid"]] = ov
        self._update_net_demand()
        return True

    def remove_overlay(self, uid):
        ov = self._overlays.pop(uid, None)
        self._update_net_demand()
        if ov is not None and self._tileset is not None:
            try:
                self._tileset.overlays.remove(ov)
            except Exception as exc:      # noqa: BLE001
                print("[3DTiles/native] overlay remove failed: %r" % (exc,))

    def set_excluders(self, specs, boxes=(), mode="CUT_ANY"):
        """Tiles entirely on the clipped side of these polygons and boxes
        (clipping.ecef_to_unit_box) are never loaded. The overlays only carry
        the polygons, they aren't added to the tileset, so changing them
        re-rasterises nothing."""
        if self._tileset is None:
            return
        try:
            sel = self._cs.tiles.selection
            exc = sel.RasterizedPolygonsTileExcluder
            made = {s["uid"]: exc(_make_overlay(self._cs, s)) for s in specs}
            joined = [made.pop(s["uid"]) for s in specs if s.get("and")]
            if boxes or joined:
                made["boxes"] = _volume_excluder(sel.ITileExcluder, boxes, mode, joined)
            self._excluders = made
            self._apply_excluders()
        except Exception as exc:          # noqa: BLE001
            print("[3DTiles/native] excluders update failed: %r" % (exc,))

    def _apply_excluders(self):
        extra = [self._ds_excluder] if self._ds_excluder is not None else []
        self._tileset.options.excluders = list(self._excluders.values()) + extra

    def pop_overlay_events(self):
        with self._lock:
            out, self._overlay_events = self._overlay_events, []
        return out

    # ------------------------------------------------------------- per tick
    def tick(self):
        if self._asys is not None:
            self._asys.dispatch_main_thread_tasks()
        if self._accessor is not None:
            try:
                self._accessor.tick()
            except Exception:
                pass

    def update_view(self, position_ecef, direction_ecef, up_ecef,
                    viewport_w, viewport_h, hfov, vfov, dt=0.0, ortho=None, faces=None, offsets=None,
                    extra=None, hidden=()):
        """``ortho`` = (half_width, half_height) of an orthographic frame in
        metres, centred on ``position_ecef``: the binding's orthographic
        ViewState then culls with the four side planes and uses
        SSE = error * viewport_h / frame_height, independent of distance.
        ``faces`` = [(direction, up)] of a panoramic camera's cube faces: one
        90 degree ViewState each, viewport_w x viewport_h px, and cesium-native
        selects for their union.
        ``offsets`` = [(4x4 ECEF matrix, dataset URLs)] for datasets shown away from where they are
        (dataset_empties.view_offsets): each gets a selection of its own, for the camera moved by its matrix,
        and the main selection leaves those datasets out.
        ``extra`` = more camera.ViewState to select for at the same time (a collection of cameras): cesium-native
        selects for the union of all the views."""
        if self._tileset is None:
            return NativeViewResult([], [], {})
        sel = self._cs.tiles.selection
        specs = [(position_ecef, direction_ecef, up_ecef, viewport_w, viewport_h, hfov, vfov, ortho, faces)]
        for v in extra or ():
            specs.append((v.position, v.direction, v.up, v.viewport_width, v.viewport_height, v.fov_x, v.fov_y,
                          v.ortho_extents, v.faces))

        def spec_views(spec, M=None):
            pos, d0, u0, w, h, hf, vf, orth, fcs = spec
            pos = np.asarray(pos, np.float64)
            vp = np.asarray([w, h], np.float64)
            R = M[:3, :3] if M is not None else None
            if R is not None:
                pos = R @ pos + M[:3, 3]
            out = []
            for d, u in (fcs or [(d0, u0)]):
                d, u = np.asarray(d, np.float64), np.asarray(u, np.float64)
                if R is not None:
                    d, u = R @ d, R @ u
                    d, u = d / np.linalg.norm(d), u / np.linalg.norm(u)
                if fcs:
                    out.append(sel.ViewState(pos, d, u, vp, math.pi / 2.0, math.pi / 2.0))
                elif orth is not None:
                    hw, hh = float(orth[0]), float(orth[1])
                    out.append(sel.ViewState(pos, d, u, vp, -hw, hw, -hh, hh))
                else:
                    out.append(sel.ViewState(pos, d, u, vp, float(hf), float(vf)))
            return out

        views = [v for s in specs for v in spec_views(s)]
        lv = []
        for pos, _d0, _u0, _w, h, _hf, vf, orth, _fcs in specs:
            if orth is not None:
                lv.append((np.asarray(pos, np.float64), float(h), None, float(orth[1])))
            else:
                lv.append((np.asarray(pos, np.float64), float(h), math.tan(float(vf) / 2.0), None))
        self._lod_views = lv

        def moved_views(M):
            return [v for s in specs for v in spec_views(s, M)]

        passes = [(self._tileset.default_view_group, views, None)]
        offsets = list(offsets or ())
        hidden = frozenset(hidden or ())
        try:
            if (offsets or hidden) and self._ds_excluder is None:
                self._ds_excluder = _dataset_excluder(sel.ITileExcluder)
                self._ds_excluder.known = self._dataset_cache
                self._apply_excluders()
            elif not (offsets or hidden) and self._ds_excluder is not None:
                self._ds_excluder = None
                self._ds_groups = {}
                self._apply_excluders()
            if self._ds_excluder is not None:
                self._ds_excluder.hidden = hidden
                if not offsets:
                    self._ds_groups = {}
                    self._ds_excluder.moved = frozenset()
            if offsets:
                groups = {}
                for M, urls in offsets:
                    urls = frozenset(urls)
                    groups[urls] = self._ds_groups.get(urls) or sel.TilesetViewGroup()
                    passes.append((groups[urls], moved_views(np.asarray(M, np.float64)), urls))
                self._ds_groups = groups        # the groups of offsets that are gone are dropped
                self._ds_excluder.moved = frozenset().union(*groups)
        except Exception as exc:                # noqa: BLE001
            print("[3DTiles/native] moved datasets: %r" % (exc,))
            passes = passes[:1]
        keys = []
        lod_seen = []
        tot = {"tiles_visited": 0, "tiles_culled": 0, "to_render": 0, "worker_queue": 0, "main_queue": 0}
        for n, (vg, vs, only) in enumerate(passes):
            if self._ds_excluder is not None:
                self._ds_excluder.only = only
            res = self._tileset.update_view_group(vg, vs, float(dt) if n == 0 else 0.0)
            for t in res.tiles_to_render:
                rc = t.content.render_content
                if rc is None:
                    continue
                rr = rc.render_resources
                if isinstance(rr, ReadyTile):
                    keys.append(rr.key)
                    if rr.key in self.tex_lod:
                        lod_seen.append((rr.key, t))
            tot["tiles_visited"] += res.tiles_visited
            tot["tiles_culled"] += res.tiles_culled
            tot["to_render"] += len(res.tiles_to_render)
            tot["worker_queue"] += res.worker_thread_tile_load_queue_length
            tot["main_queue"] += res.main_thread_tile_load_queue_length
        if self._ds_excluder is not None:
            self._ds_excluder.only = None
        self._tileset.load_tiles()
        if lod_seen:
            self._tex_grow(lod_seen)
        now = set(keys)
        to_unload = sorted(self._rendered - now)
        self._rendered = now
        stats = dict(tot)
        stats.update({
            "loaded": self._tileset.number_of_tiles_loaded,
            "bytes": self._tileset.total_data_bytes,
            "progress": self._tileset.compute_load_progress(),
            "passes": len(passes),
        })
        self._note_update(tot["main_queue"])
        return NativeViewResult(keys, to_unload, stats)

    # ---------------------------------------------------- texture detail by screen size (tex_lod)
    TEX_CHECK_S = 0.2           # reduced tiles on screen checked at most this often
    TEX_UP_MS = 3.0             # ... and at most this much main-thread time spent giving them more texels

    def _tile_pixels(self, tile, index):
        """(h, w, c) uint8 decoded pixels of image ``index`` of a tile's glTF, still held by cesium-native."""
        from .native_mesh import _asset_pixels
        rc = tile.content.render_content
        model = rc.model if rc is not None else None
        if model is None or not (0 <= index < len(model.images)):
            return None
        return _asset_pixels(_val(model.images[index].asset))

    def _ip_for(self, key, tile, need):
        """The pixel payload for a reduced tile that now needs ``need`` px (inf: full resolution): only the halving
        picked is filtered and converted."""
        from . import tex_lod
        from .native_mesh import pixels_rgba
        ent = self.tex_lod.get(key)
        px = self._tile_pixels(tile, ent[2]) if ent is not None else None
        if px is None:
            return None
        want = max(tex_lod.TEX_MIN, tex_lod.TEX_FACTOR * need)
        a = px
        while (need < math.inf and a.shape[0] % 2 == 0 and a.shape[1] % 2 == 0
               and a.shape[1] // 2 >= want and a.shape[1] // 2 >= tex_lod.TEX_MIN):
            a = tex_lod.halve(a)
        return {"kind": "pixels", "w": int(a.shape[1]), "h": int(a.shape[0]), "px": pixels_rgba(a)}

    def _tex_grow(self, seen) -> None:
        """Main thread, in update_view: reduced tiles on screen that now need more texels (moved closer before
        being replaced) get them at the next pop_tex_up, at most TEX_UP_MS of work per check."""
        import time as _time

        from . import tex_lod
        now = _time.monotonic()
        if now - self._tex_check_t < self.TEX_CHECK_S or not self._lod_views:
            return
        self._tex_check_t = now
        rows = [(k, t, self.tex_lod[k]) for k, t in seen if len(self.tex_lod.get(k, ())) >= 5]
        if not rows:
            return
        C = np.array([r[2][3] for r in rows], np.float64)
        R = np.array([r[2][4] for r in rows], np.float64)
        W = np.array([r[2][0] for r in rows], np.float64)
        need = np.zeros(len(rows))
        for eye, h, tan_half, ortho_hh in self._lod_views:
            if ortho_hh:
                need = np.maximum(need, 2.0 * R * h / (2.0 * ortho_hh))
            else:
                d = np.maximum(np.linalg.norm(C - eye, axis=1) - R, np.maximum(0.05 * R, 1e-3))
                need = np.maximum(need, 2.0 * R * h / (2.0 * d * tan_half))
        want = np.maximum(tex_lod.TEX_MIN, tex_lod.TEX_FACTOR * need)
        grow = np.flatnonzero(want > W * tex_lod.GROW)
        t_end = _time.perf_counter() + self.TEX_UP_MS / 1000.0
        for i in grow[np.argsort(-(want[grow] / W[grow]))]:      # the most under-resolved first
            if _time.perf_counter() > t_end:
                self._tex_check_t = 0.0                           # more next update
                break
            key, tile, _ent = rows[i]
            try:
                ip = self._ip_for(key, tile, float(need[i]))
            except Exception as exc:          # noqa: BLE001
                print(f"[3DTiles/native] texture detail of {key}: {exc!r}")
                ip = None
            if ip is not None:
                self._tex_up.append((key, ip))

    def pop_tex_up(self):
        out, self._tex_up = self._tex_up, []
        return out

    def tex_full_res(self):
        """[(key, full-resolution pixel payload)] of every tile written below full resolution (renders, Freeze,
        saving, Stop), from cesium-native's decoded pixels."""
        out = []
        for key in list(self.tex_lod):
            tile = self._tile_ref.get(key)
            if tile is None:
                continue
            try:
                ip = self._ip_for(key, tile, math.inf)
            except Exception as exc:          # noqa: BLE001
                print(f"[3DTiles/native] texture of {key}: {exc!r}")
                ip = None
            if ip is not None:
                out.append((key, ip))
        return out

    def pop_ready(self):
        with self._lock:
            out, self._ready = self._ready, []
        return out

    def push_back_ready(self, rt):
        """Re-queue a ReadyTile the caller could not import this tick."""
        with self._lock:
            self._ready.insert(0, rt)

    def last_selection(self):
        return None

    def pop_links(self):
        """(tile key, parent key) pairs found since the last call."""
        out, self._links = self._links, []
        return out

    def pop_freed(self):
        with self._lock:
            out, self._freed = self._freed, []
        return out

    def set_main_thread_budget(self, ms):
        """Live: cesium-native's per-update budget for main-thread tile work
        (our mesh builds run inside it)."""
        ms = float(ms)
        if ms != self.main_thread_ms:
            self.main_thread_ms = ms
            if self._tileset is not None:
                self._tileset.options.main_thread_loading_time_limit = ms

    def ancestor_keys(self, key):
        """Keys of the loaded-at-some-point ancestors of a tile, nearest first."""
        kt = self.key_of_tid
        return [kt[t] for t in self.tile_ancestors.get(key, ()) if t in kt]

    def _note_worker_done(self):
        with self._done_lock:                   # worker threads
            self._worker_done += 1

    def ready_estimate(self) -> int:
        """Tiles cesium-native has finished on its workers and that wait for the main thread: the main-thread
        queue at the last update plus those finished since (an estimate: a tile can be unloaded meanwhile)."""
        with self._done_lock:
            return self._ready_at_update + self._worker_done

    def _note_update(self, main_queue):
        with self._done_lock:
            self._ready_at_update, self._worker_done = int(main_queue), 0

    def set_max_loads(self, n):
        """Tile loads in flight at once (requests and decoding); read by cesium-native on every update. The
        network threads follow (asset_fixes, "requests on their own threads")."""
        self._max_loads = int(n)
        if self._tileset is not None:
            self._tileset.options.maximum_simultaneous_tile_loads = self._max_loads
            self._loads_now = self._max_loads
            self._update_net_demand()

    def throttle_loads(self, n):
        """Backpressure (ui._loads_allowed): loads in flight allowed now, at most the max loads; the network threads
        keep their size (they follow the max loads)."""
        n = max(1, min(int(n), self._max_loads))
        if self._tileset is not None and n != getattr(self, "_loads_now", None):
            self._loads_now = n
            self._tileset.options.maximum_simultaneous_tile_loads = n

    def _update_net_demand(self):
        n = (self._max_loads + OVERLAY_LOADS * len(self._overlays)) if self._tileset is not None else 0
        _net_demand(self._cache_dir or "", id(self), n)

    def set_max_sse(self, v):
        self._max_sse = v
        if self._tileset is not None:
            self._tileset.options.maximum_screen_space_error = float(v)

    def root_radius_m(self):
        """Bounding-sphere radius (m) of the root volume, None when unknown."""
        if self._tileset is None or self._tileset.root_tile is None:
            return None
        if self._globe:                 # the root region spans the whole ellipsoid
            return 6378137.0
        root = self._tileset.root_tile
        if root.child_count == 1 and root.geometric_error == float("inf"):
            root = root.children[0]
        bv = root.bounding_volume
        try:
            return float(self._cs.tiles.content.TileBoundingVolumes.bounding_sphere(bv).radius)
        except Exception:
            pass
        try:
            h = np.asarray(bv.as_oriented_bounding_box().half_axes, np.float64)
            return float(np.sqrt((h * h).sum()))
        except Exception:
            return None

    def root_volume(self):
        """The root bounding volume for the GeoScene fit (``georef.footprint``): {"box": (centre, half axes as
        columns)} in ECEF, {"sphere": ...} when it has no box, {"global": True} for the bare globe. None while
        tileset.json is not in."""
        if self._tileset is None or self._tileset.root_tile is None:
            return None
        if self._globe:
            return {"global": True}
        root = self._tileset.root_tile
        if root.child_count == 1 and root.geometric_error == float("inf"):
            root = root.children[0]
        bv = root.bounding_volume
        try:
            obb = bv.as_oriented_bounding_box()
            # the binding hands glm's column-major half axes over as numpy rows
            return {"box": (np.asarray(obb.center, np.float64), np.asarray(obb.half_axes, np.float64).T)}
        except Exception:
            pass
        c, r = self.root_center_ecef(), self.root_radius_m()
        return {"sphere": (np.asarray(c, np.float64), float(r))} if c is not None and r is not None else None

    def place_voxels(self, tile, payload):
        """Fit a voxel tile into its bounding volume, in ECEF."""
        from . import voxels
        center = self.root_center_ecef()
        stretch = voxels.exaggeration_matrix(center, self.voxel_exaggeration) if center is not None else None
        bv = tile.bounding_volume
        region = bv.bounding_region
        if region is not None:
            r = region.rectangle
            voxels.place(payload, region=(r.west, r.south, r.east, r.north,
                                          region.minimum_height, region.maximum_height), stretch=stretch)
            return True
        obb = bv.as_oriented_bounding_box()
        root = self._tileset.root_tile
        if root.child_count == 1 and root.geometric_error == float("inf"):
            root = root.children[0]
        whole = root.bounding_volume.as_oriented_bounding_box()
        payload["voxel_root"] = voxels.box_matrix(whole.center, whole.half_axes)
        voxels.place(payload, box=voxels.box_matrix(obb.center, obb.half_axes), stretch=stretch)
        return True

    def root_shape(self):
        """"box", "region" or "cylinder": the root's bounding volume, which also
        decides the cell order of voxel tiles. Fixed once the tiles load."""
        root = self._tileset.root_tile
        if root.child_count == 1 and root.geometric_error == float("inf"):
            root = root.children[0]
        bv = root.bounding_volume
        if bv.bounding_region is not None:
            return "region"
        return "cylinder" if "cylinder" in repr(bv).lower() else "box"

    def root_center_ecef(self):
        """ECEF centre of the root bounding volume once tileset.json is in."""
        if self._tileset is None or self._tileset.root_tile is None:
            return None
        if self._globe:
            return (0.0, 0.0, 0.0)      # a global tileset: the origin policy keeps the user's origin
        root = self._tileset.root_tile
        # cesium-native wraps tileset.json in an extra root (ge=inf); use the
        # real root's volume when there is exactly one child
        if root.child_count == 1 and root.geometric_error == float("inf"):
            root = root.children[0]
        bv = root.bounding_volume
        try:
            c = bv.center            # ndarray property in the binding
            if callable(c):
                c = c()
        except Exception:
            return None
        return (float(c[0]), float(c[1]), float(c[2]))

    # ── coordinate helpers (cesium.geospatial) ───────────────────────────
    def cartographic_to_ecef(self, lat_deg, lon_deg, height_m):
        cs = self._import_cesium()
        wgs = cs.geospatial.Ellipsoid.WGS84
        cart = cs.geospatial.Cartographic(math.radians(lon_deg), math.radians(lat_deg), height_m)
        v = wgs.cartographic_to_cartesian(cart)
        if hasattr(v, "longitude"):          # binding quirk: xyz wrapped in a Cartographic
            return (float(_val(v.longitude)), float(_val(v.latitude)), float(_val(v.height)))
        return (float(v[0]), float(v[1]), float(v[2]))

    def ecef_to_cartographic(self, x, y, z):
        cs = self._import_cesium()
        wgs = cs.geospatial.Ellipsoid.WGS84
        c = wgs.cartesian_to_cartographic(np.array([x, y, z], dtype=np.float64))
        if hasattr(c, "longitude"):
            lon, lat, h = _val(c.longitude), _val(c.latitude), _val(c.height)
        else:                                 # ndarray [lon_rad, lat_rad, height]
            lon, lat, h = float(c[0]), float(c[1]), float(c[2])
        return (math.degrees(lat), math.degrees(lon), float(h))

    def teardown(self):
        self._tileset = None
        self._update_net_demand()        # 0: this tileset's share of the network threads goes
        for _ in range(3):
            self.tick()
        # task processor / async system / accessor are shared (see
        # _shared_externals) and stay alive for the next stream
        self._asys = None
        self._tp = None
        self._accessor = None
        if self._prr is not None:
            # loads in flight still call it, see _RETIRED
            self._prr._retired = True
            _RETIRED.append(self._prr)
        self._prr = None


def enu_from_ecef_matrix(lat_deg, lon_deg, h):
    """4x4 matrix taking ECEF (m) to local ENU at the given WGS84 origin."""
    a, e2 = 6_378_137.0, 6.69437999014e-3
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl, so, co = math.sin(lat), math.cos(lat), math.sin(lon), math.cos(lon)
    N = a / math.sqrt(1 - e2 * sl * sl)
    ox, oy, oz = (N + h) * cl * co, (N + h) * cl * so, (N * (1 - e2) + h) * sl
    R = np.array([[-so,      co,     0],
                  [-sl * co, -sl * so, cl],
                  [cl * co,  cl * so, sl]], dtype=np.float64)
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = -R @ np.array([ox, oy, oz])
    return M


def blender_matrix_for_tile(transform_ecef, origin_lat, origin_lon, origin_h,
                            rtc=None, up_axis=1):
    """World matrix for the parent Empty of a tile imported with
    bpy.ops.import_scene.gltf.

    cesium-native hands us the model untouched (glTF Y-up, CESIUM_RTC still a
    plain extension), the renderer composes  ECEF = T_tile · Translate(rtc) ·
    Yup→Zup · v.  Blender's importer already bakes Yup→Zup into the geometry,
    so the Empty gets  ENU_from_ECEF · T_tile · Translate(rtc)  (and an extra
    Zup→Yup only for legacy Z-up content, to undo the importer's conversion)."""
    T = np.asarray(transform_ecef, dtype=np.float64).reshape(4, 4)
    M = enu_from_ecef_matrix(origin_lat, origin_lon, origin_h) @ T
    if rtc:
        R = np.eye(4)
        R[:3, 3] = rtc
        M = M @ R
    if up_axis == 2:
        M = M @ _ZUP_TO_YUP
    return M
