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
import time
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


# A root node translation larger than this is moved out of the GLB into the tile's holder matrix (fold_root_translation)
FOLD_MIN_M = 1000.0


def fold_root_translation(doc: dict):
    """Take the first root node's translation off every root node of the glTF ``doc`` (in place) and return it, (3,)
    in glTF space, or None when it is under ``FOLD_MIN_M``.

    Google Photorealistic tiles place each tile with a root node translation of 4,600 km. On the GLB path Blender's
    importer turns that node into an object matrix, which is float32: the translation is kept to half a metre
    (float32's spacing between 4.2 and 8.4 million), and the product with the holder (whose own translation, the
    scene's ENU frame, is 6,370 km) is worked out in float32 too. Every tile then lands up to a few tenths of a metre
    off, each by its own amount. Moved into the holder (``with_root_shift``), the translation is applied in float64
    with the rest of the tile's place, and the objects the importer makes have small numbers. A node ``matrix`` and a
    TRS node both carry it in their translation; rotation and scale stay on the node."""
    nodes = doc.get("nodes") or []
    scenes = doc.get("scenes") or []
    si = doc.get("scene", 0)
    if scenes and isinstance(si, int) and 0 <= si < len(scenes):
        roots = list(scenes[si].get("nodes") or [])
    else:
        children = {c for n in nodes for c in (n.get("children") or [])}
        roots = [i for i in range(len(nodes)) if i not in children]
    roots = [i for i in roots if isinstance(i, int) and 0 <= i < len(nodes)]

    def _t(node):
        m = node.get("matrix")
        if isinstance(m, list) and len(m) == 16:
            return [float(v) for v in m[12:15]]
        t = node.get("translation")
        return [float(v) for v in t] if isinstance(t, list) and len(t) == 3 else [0.0, 0.0, 0.0]

    if not roots:
        return None
    shift = _t(nodes[roots[0]])
    if sum(v * v for v in shift) < FOLD_MIN_M * FOLD_MIN_M:
        return None
    for i in roots:
        node = nodes[i]
        t = [a - b for a, b in zip(_t(node), shift)]
        m = node.get("matrix")
        if isinstance(m, list) and len(m) == 16:
            node["matrix"] = list(m[:12]) + t + [m[15]]
        else:
            node["translation"] = t
    return shift


def with_root_shift(rtc, shift, up_axis=1):
    """The holder's RTC once a root translation ``shift`` (glTF space) is taken out of the GLB: the holder is
    T_tile · Translate(rtc) · [Zup→Yup for Z-up content], and the importer turns the content Y-up → Z-up, so the
    shift moves into the RTC as Yup→Zup · shift (or the shift itself for Z-up content). Float64."""
    if shift is None:
        return rtc
    s = np.asarray(shift, dtype=np.float64)
    if up_axis != 2:
        s = _YUP_TO_ZUP[:3, :3] @ s
    base = np.asarray(rtc, dtype=np.float64) if rtc else np.zeros(3)
    return [float(v) for v in base + s]


def _glb_strip_basisu(glb: bytes, png_files: dict):
    """Rewrite the JSON chunk: textures point at plain PNGs instead of
    KHR_texture_basisu sources (Blender < 5.3 cannot read KTX2) and already
    applied extensions are removed from the extension lists. A large root node
    translation is taken out (fold_root_translation).
    Returns (glb, CESIUM_RTC centre or None, root shift or None)."""
    if len(glb) < 20 or glb[:4] != b"glTF":
        return glb, None, None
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
    shift = fold_root_translation(doc)
    if shift is not None:
        changed = True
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
        return glb, rtc, shift
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js + rest
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body, rtc, shift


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

TMP_PREFIX = "ogc3dtiles_native_"
_swept = False


def _pid_alive(pid: int) -> bool:
    """Whether a process runs with this id (never signals it: os.kill(pid, 0) terminates it on Windows)."""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.GetLastError() == 5           # access denied: it exists
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return not ok or code.value == 259              # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _sweep_stale_tmpdirs() -> None:
    """Once per Blender session: remove the texture folders of Blender sessions that have ended (a crash or a
    forced quit leaves them behind). A folder is named after its process id; folders of older versions, without
    one, go when untouched for a day."""
    global _swept
    if _swept:
        return
    _swept = True
    import shutil, time
    root = tempfile.gettempdir()
    try:
        names = [n for n in os.listdir(root) if n.startswith(TMP_PREFIX)]
    except OSError:
        return
    for n in names:
        path = os.path.join(root, n)
        head = n[len(TMP_PREFIX):].split("_", 1)[0]
        try:
            if head.isdigit() and "_" in n[len(TMP_PREFIX):]:
                if int(head) == os.getpid() or _pid_alive(int(head)):
                    continue
            elif time.time() - os.path.getmtime(path) < 86400:
                continue
            shutil.rmtree(path, ignore_errors=True)
        except Exception:                                # noqa: BLE001 - a folder in use stays
            pass


# ── the main thread's turn ───────────────────────────────────────────────────────────────────────────────────
# cesium-native hands a finished tile over by calling prepare_in_main_thread, once per tile, from inside
# Tileset.load_tiles. The binding lets go of Python's lock for that call and takes it back for each tile
# (py::gil_scoped_release on load_tiles, py::gil_scoped_acquire in the trampoline): each time, the main thread
# queues for the lock behind the load threads that are in Python preparing other tiles, 1 to 2 ms per tile
# over Rome (performance page, rounds 8 and 9). The binding cannot hand over several tiles in one call, but
# the add-on can keep the lock free while the hand-overs last: the main thread takes a turn (``main_turn``)
# around load_tiles and around the builds of gathered tiles, and a load thread that is about to do Python
# work waits for the turn to end (``wait_for_main``, on a threading.Event: waiting lets go of the lock).
# So the wait is paid once per step, by the load threads, which were waiting for the lock anyway.
#   Measured over Rome without a window (ui.stream_tick driven 20 times a second for the scene camera, three
# views, seven runs with and seven without, alternated): the wait per tile handed over goes from 2.8 ms to
# 1.9 ms (medians of the runs' medians; 2.1 to 3.5 and 1.5 to 2.3), the three views are complete after 53 s
# and 50 s in all (36 to 60 and 44 to 76: no difference that these runs can tell). It is not gone: a load
# thread in the middle of a tile only stands aside between two steps of its preparation. Performance page,
# "Round 10".
MAIN_TURN = True            # the main thread takes its turn (see above); False: as before
HAND_OVER_PROFILE = None    # a list: each load_tiles call appends its times (measurements, update_view)
MAIN_TURN_MAX_S = 0.25      # a load thread never waits longer for the turn to end (a long idle build step)
_LOADS_GO = threading.Event()
_LOADS_GO.set()
_turn_depth = [0]           # main thread only


class main_turn:
    """``with main_turn():`` on Blender's main thread, around tile hand-overs and builds."""
    __slots__ = ("on",)

    def __enter__(self):
        self.on = bool(MAIN_TURN)
        if self.on:
            _turn_depth[0] += 1
            _LOADS_GO.clear()
        return self

    def __exit__(self, *_exc):
        if self.on:
            _turn_depth[0] -= 1
            if _turn_depth[0] <= 0:
                _turn_depth[0] = 0
                _LOADS_GO.set()
        return False


def wait_for_main() -> None:
    """In a load thread, before Python work of some length: stand aside while the main thread has its turn."""
    if not _LOADS_GO.is_set() and threading.current_thread() is not threading.main_thread():
        _LOADS_GO.wait(MAIN_TURN_MAX_S)


class _GlbPreparer:
    """IPrepareRendererResources implementation (mixed into the cesium base
    class at runtime, see CesiumNativeBackend._make_preparer)."""

    _retired = False

    def _init_owner(self, owner):
        self._owner = owner

    # worker thread -------------------------------------------------------
    def prepare_in_load_thread(self, async_system, tlr, transform):
        if self._retired:
            return None
        wait_for_main()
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
                from . import native_mesh
                ready = self._direct_mesh(cs, model, url, key, T, up_axis)
                if ready is not None:
                    native_mesh._write_textures(ready.mesh_payload)
                    return ready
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
            # always: drops applied extensions. (The RTC came back through a module-level list until the
            # coordinate precision audit, which a dozen load threads shared.)
            glb, rtc, shift = _glb_strip_basisu(glb, png_files)
            try:
                up_axis = int(tlr.gltf_up_axis)
            except Exception:
                up_axis = 1
            rtc = with_root_shift(rtc, shift, up_axis)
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

    def _direct_mesh(self, cs, model, url, key, T, up_axis):
        """The tile as a payload of arrays for Blender (native_mesh), or None. Python and numpy only, no file
        is written here. (A lock around it, so that one load thread at a time ran its Python, was tried in
        round 9: views complete as soon, the main thread waits as long. Not kept.)"""
        from . import native_mesh
        try:
            # a globe or Image Plane tile has its grid made coarser below: its edges are worked out
            # once, after that, and not for the 24 x 24 grid first (a dozen numpy calls on arrays of
            # 3,000 numbers, each of which lets go of Python's lock, for a mesh that is thrown away)
            globe = bool(self._owner._globe)
            payload = native_mesh.extract_mesh_payload(cs, model, self._owner.read_metadata,
                                                       topology=not globe, textures=False)
        except Exception as exc:          # noqa: BLE001
            payload = None
            print("[3DTiles/native] direct mesh failed for %s, using GLB: %r" % (url, exc))
        if payload is None:
            return None
        wait_for_main()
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
        plane = self._owner.plane
        if globe and payload["points"]:
            native_mesh._hand_over(payload)
        if globe and not payload["points"]:
            # a globe or Image Plane tile: a coarser grid where it keeps the imagery in place
            # (image_plane.coarsen_payload), then, for a plane, the vertices onto the plane, here
            # off the main thread. The overlay texture coordinates are already computed
            from .. import image_plane
            H = tile_ecef_matrix(T, rtc, up_axis)
            t0 = time.perf_counter()
            n0 = len(payload["verts"])
            if COARSE_GRID:
                image_plane.coarsen_payload(payload, H, plane)
            payload.pop("shade_flat", None)     # terrain shades smooth (split at its sharp edges), never flat
            native_mesh._topology(payload)      # of the grid that is kept, coarser or not
            native_mesh._hand_over(payload)     # loop_start, face_mat, sharp flags of its faces
            t1 = time.perf_counter()
            if image_plane.COARSEN_PROFILE is not None:
                image_plane.COARSEN_PROFILE.append((n0, len(payload["verts"]), t1 - t0))
            if plane is not None:
                image_plane.press_payload(payload, H, plane)
                if image_plane.PRESS_PROFILE is not None:
                    image_plane.PRESS_PROFILE.append((len(payload["verts"]), time.perf_counter() - t1))
        # the tile's matrix in ECEF with the payload's offset, here rather than on the main thread
        # (after the Image Plane press, which moves the offset)
        native_mesh.tile_matrices(payload, tile_ecef_matrix(T, rtc, up_axis))
        n_prims = int(len(payload["faces"])) if not payload["points"] else int(len(payload["verts"]))
        return ReadyTile(key, "", [], T, n_prims, rtc, up_axis, payload)

    # main thread ---------------------------------------------------------
    def prepare_in_main_thread(self, tile, load_result):
        if HAND_OVER_PROFILE is None:
            return self._prepare_main(tile, load_result)
        t = time.perf_counter()                 # (measurements: the time of each hand-over's Python)
        try:
            return self._prepare_main(tile, load_result)
        finally:
            inside = self._owner._hand_over
            inside[0] += time.perf_counter() - t
            inside[1] += 1

    def _prepare_main(self, tile, load_result):
        """Runs on Blender's main thread (inside our tick). If the UI installed
        ``on_main_thread_ready`` we build the Blender object right here, so
        cesium-native only considers the tile renderable once it really is on
        screen (no holes while our import queue catches up). Otherwise queue."""
        if load_result is None or self._retired:
            return None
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
        try:                                  # where the tile sits in the hierarchy
            level, up = 0, tile.parent
            while up is not None and level < 64:
                level, up = level + 1, up.parent
            from .feature_meta import tile_values
            self._owner.tile_info[load_result.key] = tile_values(level, tile.geometric_error)
        except Exception as exc:              # noqa: BLE001
            print("[3DTiles/native] tile level of %s: %r" % (load_result.key, exc))
        cb = self._owner.on_main_thread_ready
        if cb is not None:
            try:
                if cb(load_result):
                    return load_result
            except Exception as exc:          # noqa: BLE001
                print("[3DTiles/native] main-thread build failed for %s: %r" % (load_result.key, exc))
        with self._owner._lock:
            self._owner._ready.append(load_result)
        return load_result

    def free_tile(self, tile, load_result, main_result):
        rt = main_result or load_result
        if rt is not None:
            self._owner.tile_info.pop(rt.key, None)
            self._owner.tile_volumes.pop(rt.key, None)
            self._owner.tile_dataset.pop(rt.key, None)
            self._owner.tile_boxes.pop(rt.key, None)
            with self._owner._lock:
                self._owner._freed.append(rt.key)
            for p in [rt.glb_path] + list(rt.aux_files):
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
        """Worker thread: decoded raster → 8-bit RGBA in a TIFF without compression, no bpy here. The main
        thread only packs it: 0.06 ms for a 256 px tile, where float pixels, ``foreach_set`` and ``pack()``
        (a PNG encode) took 7.5 ms, and 31 ms at 512 px."""
        if self._retired:
            return None
        wait_for_main()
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
            from .native_mesh import rgba_tiff
            out = {"w": w, "h": h, "tiff": rgba_tiff(w, h, np.ascontiguousarray(px))}
            # a stream with a GeoJSON overlay: cesium-native draws vector data with premultiplied alpha. Which
            # overlay a raster is of is only known on the main thread, so a raster with some transparency
            # gets its straight-alpha twin here, and the main thread picks (prepare_raster_in_main_thread)
            if self._owner._vector_uids and c == 4 and int(px[:, :, 3].min()) < 255:
                out["tiff_straight"] = rgba_tiff(w, h, np.ascontiguousarray(straight_alpha(px)))
            return out
        except Exception as exc:          # noqa: BLE001
            print("[3DTiles/native] raster prepare failed: %r" % (exc,))
            return None

    def prepare_raster_in_main_thread(self, raster_tile, load_result):
        """Main thread (inside tick): the raster gets a name, and its bytes are kept under it (RASTER_BYTES).
        It used to become a bpy Image here (1 ms each: an image made from bytes needs its ``source`` written,
        which walks every material of the file). Most rasters never need one: a tile with overlay slots packs
        the bytes into its own image (overlays). ``raster_image`` makes the Image for the uses that do (a clip
        mask, a tile built the long way)."""
        if not load_result or self._retired:
            return None
        name = "OGC3D Overlay %s" % self._owner._next_id()
        data = load_result["tiff"]
        straight = load_result.get("tiff_straight")
        if straight is not None:                     # of a GeoJSON overlay: its alpha is premultiplied
            try:
                uid = raster_tile.overlay.name
                uid = uid() if callable(uid) else uid
            except Exception:                        # noqa: BLE001
                uid = None
            if uid in self._owner._vector_uids:
                data = straight
        RASTER_BYTES[name] = data
        return {"image": name}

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
                ("attach", key, int(tex_id), uid, main_res["image"],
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
        if main_result:
            RASTER_BYTES.pop(main_result["image"], None)
            with self._owner._lock:
                self._owner._overlay_events.append(("free", main_result["image"]))


GEOJSON_BBOX = {}     # GeoJSON source -> (w, s, e, n) degrees of its features, read when its overlay was made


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
    want, every = clipping.box_rule(mode)
    rows = [tuple(tuple(float(v) for v in r) for r in b) for b in boxes]
    cut_fast = clipping.boxes_cut_fast

    class VolumeExcluder(base):
        def __init__(self):
            super().__init__()
            self.joined = joined                # kept alive with this excluder

        def start_new_frame(self):
            for j in joined:
                j.start_new_frame()

        def should_exclude(self, tile):
            if rows:
                obb = tile.bounding_volume.as_oriented_bounding_box()
                # the binding's array holds the glm matrix column by column: row i is the i-th half axis, and
                # obb_vs_box wants them as columns (read as they came, 8 to 37 of 4,300 tiles visited over Rome
                # got another answer than cesium-native's own test of the same box, BoxTileExcluder)
                cut = cut_fast(obb.center.tolist(), obb.half_axes.T.tolist, rows, want, every)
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
        shape = volume_shape(ext.bounding_volume) if ok else None
        centre = volume_centre(shape) if ok else None
        if ok:
            # Google's root holds no content either, and its first external files then pass for datasets.
            # They are boxes hundreds of kilometres wide, whose centre lies deep under the surface: a
            # dataset has a place on the surface (blend.DATASET_CENTRE_M: under 70 km deep). A region's centre
            # is on the surface however wide it is, so its width is asked (3dtiled's buildings of the whole
            # Earth: each quarter of the globe got an Empty 3,900 km from its tiles)
            try:
                ok = sum(float(c) ** 2 for c in list(centre)[:3]) ** 0.5 > 6.3e6
                if ok and shape[0] == "region":
                    from .feature_meta import region_too_wide
                    ok = not region_too_wide(shape[1])
            except Exception:                    # noqa: BLE001
                ok = False
        hit = cache[url] = (url, centre) if ok else False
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


def _geojson_bytes(src: str) -> bytes:
    """A GeoJSON file's bytes, from a local path or an http(s) URL (read once, when the overlay is made)."""
    if src.lower().startswith(("http://", "https://")):
        import urllib.request
        from ..online import check
        check(src)
        req = urllib.request.Request(src, headers={"User-Agent": "blender_ogc3dtiles (cesium-native)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    with open(os.path.expanduser(src), "rb") as fh:
        return fh.read()


def geojson_style(spec) -> dict:
    """How a GeoJSON overlay draws its features: ``color`` fills the polygons, ``stroke`` draws the lines and
    the polygons' outlines (8-bit RGBA, as the user picked them), ``line_m`` is the width of both in metres on
    the ground. White and 4 m unless the spec says otherwise; a spec without ``stroke`` strokes in its fill
    colour."""
    def rgba(v):
        v = tuple(v) if v is not None else (1.0, 1.0, 1.0, 1.0)
        v = (tuple(v) + (1.0,))[:4] if len(v) == 3 else v[:4]
        return tuple(int(round(min(max(float(c), 0.0), 1.0) * 255)) for c in v)
    fill = rgba(spec.get("color"))
    return {"color": fill, "stroke": rgba(spec["stroke"]) if spec.get("stroke") is not None else fill,
            "line_m": max(float(spec.get("line_m", 4.0)), 0.0)}


def _vector_style(cs, spec):
    """cesium-native's VectorStyle of a GeoJSON overlay (geojson_style). Each part is read, changed and set
    back: the binding's members may be copies.

    A polygon's outline is a style of its own, ``PolygonStyle.outline``, and it is empty by default: with the
    line style alone a GeoJSON of polygons showed no line at any width. It gets the stroke here, the same as
    LineStrings. A width of 0 draws neither."""
    vd = cs.vector_data
    st = geojson_style(spec)
    style = vd.VectorStyle(cs.utility.Color(*st["color"]))

    def stroke(line):
        line.color = cs.utility.Color(*st["stroke"])
        line.width = st["line_m"]
        line.width_mode = vd.LineWidthMode.METERS
        return line

    style.line = stroke(style.line)
    poly = style.polygon
    fill = poly.fill if poly.fill is not None else vd.ColorStyle()
    fill.color = cs.utility.Color(*st["color"])
    poly.fill = fill
    poly.outline = stroke(poly.outline if poly.outline is not None else vd.LineStyle()) if st["line_m"] > 0 else None
    style.polygon = poly
    return style


_STRAIGHT = []        # [a][c] -> min(255, round(c * 255 / a)): 64 kB, made at the first GeoJSON raster


def straight_alpha(px):
    """8-bit RGBA with premultiplied alpha (h, w, 4) as straight alpha, which is what Blender reads. cesium-native
    draws vector data with its colours multiplied by their alpha: white at 0.5 came out as grey (128, 128, 128,
    128), and the tile showed that grey at half strength where it should have shown white at half strength.
    A clear pixel takes the colour of a neighbour that has one (the largest of the 3 x 3 around it), so that the
    edge of a shape fades to its own colour and not to black when the image is filtered.

    Only the pixels that are neither clear nor opaque need the division, a table lookup by (alpha, colour):
    the edges of opaque shapes, or the whole of a see-through fill. In a load thread, for the rasters of a
    GeoJSON overlay that have some transparency: 3.5 ms for a 256 px raster a third of which is partly
    transparent (median, Blender 5.3's numpy)."""
    px = np.asarray(px, dtype=np.uint8)
    if not _STRAIGHT:
        a = np.arange(256, dtype=np.uint32)[:, None]
        c = np.arange(256, dtype=np.uint32)[None, :]
        table = np.minimum((c * 255 + a // 2) // np.maximum(a, 1), 255).astype(np.uint8)
        table[0] = 0
        _STRAIGHT.append(table)
    out = px.copy()
    flat = out.reshape(-1, 4)
    alpha = flat[:, 3]
    part = np.flatnonzero((alpha - np.uint8(1)) < 254)           # 0 < alpha < 255 (the subtraction wraps)
    if len(part):
        flat[part, :3] = _STRAIGHT[0][alpha[part, None], flat[part, :3]]
    clear = out[:, :, 3] == 0
    if clear.any():
        rgb = out[:, :, :3]
        rgb[clear] = 0
        wide = rgb.copy()
        np.maximum(wide[:, 1:], rgb[:, :-1], out=wide[:, 1:])
        np.maximum(wide[:, :-1], rgb[:, 1:], out=wide[:, :-1])
        tall = wide.copy()
        np.maximum(tall[1:], wide[:-1], out=tall[1:])
        np.maximum(tall[:-1], wide[1:], out=tall[:-1])
        np.copyto(rgb, tall, where=clear[:, :, None])
    return out


def _make_overlay(cs, spec, asys=None):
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
    if kind == "GEOJSON":
        # vector data drawn into imagery by cesium-native (GeoJsonDocumentRasterOverlay, v0.50): polygons
        # filled, lines a few metres wide, white and opaque, transparent elsewhere. The overlay's alpha is then a
        # clean mask: water polygons for a water shader, building footprints, a scatter class
        vd = cs.vector_data
        raw = _geojson_bytes(url)
        if spec.get("plane"):                   # an Image Plane's footprint: the extent of the features
            from .. import image_plane
            GEOJSON_BBOX[url] = image_plane.geojson_bbox(raw)
        doc = vd.GeoJsonDocument.from_geojson(raw)
        if hasattr(doc, "value"):               # a Result: the document, or the parse errors
            if doc.value is None:
                raise ValueError("GeoJSON: %s" % (getattr(doc, "errors", "") or "could not be read"))
            doc = doc.value
        style = _vector_style(cs, spec)
        vo = ro.GeoJsonDocumentRasterOverlayOptions()
        vo.default_style = style
        if asys is None:
            asys = _SHARED and next(iter(_SHARED.values()))[1]
        return ro.GeoJsonDocumentRasterOverlay(asys, uid, doc, vo, oo)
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
        # An Image Plane's area is not given as the overlay's coverage_rectangle: with one, cesium-native asked for
        # nothing finer than level 2 of the template (cesium-native-python 0.1.0, Blender 5.3), every raster a
        # crop of it. The plane's excluder keeps its tiles, and so the requests, inside the area instead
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
RASTER_BYTES = {}     # name of a raster overlay tile -> its TIFF bytes, while cesium-native holds it
RASTER_IMAGES = set() # names of the rasters raster_image() made an Image of


def raster_image(name: str):
    """The bpy Image of a raster overlay tile, made from its bytes the first time it is asked for."""
    import bpy  # noqa: PLC0415
    img = bpy.data.images.get(name)
    data = RASTER_BYTES.get(name)
    if img is not None or data is None:
        return img
    img = bpy.data.images.new(name, 8, 8)
    img.pack(data=data, data_len=len(data))         # packed: survives save / reload of the .blend
    img.source = "FILE"
    if img.colorspace_settings.name != "sRGB":      # an 8-bit TIFF is read as sRGB already; each write
        img.colorspace_settings.name = "sRGB"       # walks every material of the file
    if img.name != name:                            # the name was taken: the events know the raster by it
        RASTER_BYTES[img.name] = data
    RASTER_IMAGES.add(name)
    RASTER_IMAGES.add(img.name)
    return img
COARSE_GRID = True    # globe and Image Plane tiles on a coarser grid when it keeps the imagery (image_plane.coarsen_payload)
TASK_THREADS = 0      # worker threads of cesium-native's task processor (requests and decoding); 0: its default
BOX_EXCLUDER = True   # clip boxes tested by the binding's BoxTileExcluder when it has one (false: the Python excluder)
NETWORK_THREADS = True  # requests on threads of their own, as many as the tilesets' loads
#                         (asset_fixes.make_network_threads_accessor, Ben Dyson's); False: on the
#                         task processor's threads, as cesium-native does
OVERLAY_LOADS = 20    # raster overlay tiles in flight per overlay (cesium-native's own default)
_NET = {}             # cache_dir -> the network-threads accessor, resized by _net_demand
_NET_DEMAND = {}      # cache_dir -> {backend id: requests it may have in flight}


def _net_demand(key, owner, n):
    """A tileset's requests in flight (``n``, 0 when it stops): the shared network threads follow
    the sum over the tilesets of this process."""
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


SHIFT_NEAR = 100.0      # the near plane cesium-native's own perspective ViewState uses


def shift_extents(hfov, vfov, sx, sy, near=1.0):
    """(left, right, bottom, top) at ``near`` of a perspective frame of ``hfov`` x ``vfov`` radians moved by
    (``sx``, ``sy``) half frames off the optical axis (Blender's window_matrix[0][2], [1][2])."""
    tx, ty = math.tan(float(hfov) / 2.0) * near, math.tan(float(vfov) / 2.0) * near
    return ((sx - 1.0) * tx, (sx + 1.0) * tx, (sy - 1.0) * ty, (sy + 1.0) * ty)


def shifted_projection(cs, hfov, vfov, sx, sy):
    """cesium-native's projection matrix of that off-centre frame (the extents are those at the near plane;
    the far plane is at infinity, as in its symmetric ViewState, so the screen-space error is the same)."""
    return cs.geometry.Transforms.create_perspective_matrix_from_extents(
        *shift_extents(hfov, vfov, sx, sy, SHIFT_NEAR), SHIFT_NEAR, float("inf"))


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
    tp = cs.async_.NativeTaskProcessor(int(TASK_THREADS)) if TASK_THREADS else cs.async_.NativeTaskProcessor()
    asys = cs.async_.AsyncSystem(tp)
    copts = cs.curl.CurlAssetAccessorOptions()
    copts.user_agent = "blender-ogc3dtiles/0.6.11 cesium-native-python"   # manifest version
    try:
        # the manylinux curl only knows Red Hat's CA bundle path; on other Linux
        # distributions every HTTPS request fails without a CA file (issue 9)
        import certifi
        copts.certificate_file = certifi.where()
    except Exception as e:                  # noqa: BLE001
        print(f"[3DTiles] no certifi CA bundle: {e}")
    inner = cs.curl.CurlAssetAccessor(copts)
    if NETWORK_THREADS:
        inner = asset_fixes.make_network_threads_accessor(cs, inner, max_loads)
        _NET[key] = inner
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
        self._vector_uids = set()               # uids of the GeoJSON overlays: their rasters are premultiplied
        self._excluders = {}                    # uid -> RasterizedPolygonsTileExcluder
        self._ds_excluder = None                # _dataset_excluder, while a dataset is moved
        self._fog = False                       # fog culling as last set (update_view)
        self._ds_groups = {}                    # frozenset of dataset URLs -> TilesetViewGroup
        self._globe = False                     # procedural ellipsoid tileset
        self.plane = None                       # Image Plane: image_plane.parse_plane_url, read by the load threads
        self._rendered = set()
        self._counter = 0
        self._hand_over = [0.0, 0]              # HAND_OVER_PROFILE: seconds and tiles of the current load_tiles
        from . import native_mesh
        native_mesh.BETWEEN_STEPS = wait_for_main
        _sweep_stale_tmpdirs()
        self._tmpdir = tempfile.mkdtemp(prefix=f"{TMP_PREFIX}{os.getpid()}_")
        self.last_error = None
        self.root_error = None      # the tileset's own first request failed: nothing will ever load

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
        opts.enable_fog_culling = False    # set per view in update_view: on for perspective, off for orthographic
        opts.preload_siblings = False      # fewer speculative imports on the main thread
        opts.forbid_holes = True           # keep parents until children are in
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
            ts = self._tileset
            if ts is None or ts.root_tile is None:
                self.root_error = self.last_error
        opts.load_error_callback = _on_error

        u = url.strip()
        from .. import image_plane
        plane = image_plane.parse_plane_url(u)
        if plane is not None:
            # an Image Plane: the ellipsoid's quadtree, pressed by the load threads (prepare_in_load_thread)
            self.plane = plane
            self._tileset = sel.EllipsoidTilesetLoader.create_tileset(ext, opts)
            self._globe = True
        elif u == GLOBE_URL:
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
            ov = _make_overlay(self._cs, spec, self._asys)
        except Exception as exc:          # noqa: BLE001
            self.last_error = "overlay %s: %r" % (spec.get("uid"), exc)
            print("[3DTiles/native] " + self.last_error)
            return False
        if ov is None:
            return False
        if spec.get("kind") == "GEOJSON":
            self._vector_uids.add(spec["uid"])
        self._tileset.overlays.add(ov)
        self._overlays[spec["uid"]] = ov
        self._update_net_demand()
        return True

    def remove_overlay(self, uid):
        ov = self._overlays.pop(uid, None)
        self._vector_uids.discard(uid)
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
            made = {s["uid"]: exc(_make_overlay(self._cs, s, self._asys)) for s in specs}
            joined = [made.pop(s["uid"]) for s in specs if s.get("and")]
            if boxes and not joined and self.has_box_excluder():
                # tested in cesium-native, without a call into Python per tile visited
                from .. import clipping
                want, every = clipping.box_rule(mode)
                made["boxes"] = sel.BoxTileExcluder(np.asarray(boxes, dtype=np.float64).reshape(-1, 3, 4),
                                                    inside=want == 1, all=bool(every))
            elif boxes or joined:
                made["boxes"] = _volume_excluder(sel.ITileExcluder, boxes, mode, joined)
            self._excluders = made
            self._apply_excluders()
        except Exception as exc:          # noqa: BLE001
            print("[3DTiles/native] excluders update failed: %r" % (exc,))

    def has_box_excluder(self) -> bool:
        """The binding has the C++ box excluder (cesium-native-python with BoxTileExcluder); BOX_EXCLUDER false
        keeps the Python one (measurements)."""
        try:
            return bool(BOX_EXCLUDER) and hasattr(self._cs.tiles.selection, "BoxTileExcluder")
        except AttributeError:
            return False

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
                    extra=None, hidden=(), shift=None):
        """``shift`` = (x, y), the frame moved off the optical axis in half frames (a lens shift; ViewState.shift):
        the view is then an off-centre frustum, so the tiles selected are those of the shifted frame.
        ``ortho`` = (half_width, half_height) of an orthographic frame in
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
        # cesium-native has no horizon culling: an infinite frustum looks through the Earth, and tiles thousands
        # of km away on the other side were selected (New York from Paris, in a tileset of tilesets). Its fog
        # culling drops what is beyond about 135 km near the ground, farther higher up: on for perspective views.
        # Wide orthographic frames keep it off (it cut their far side).
        fog = ortho is None and not any(getattr(v, "ortho_extents", None) for v in (extra or ()))
        if fog != self._fog:
            self._tileset.options.enable_fog_culling = fog
            self._fog = fog
        specs = [(position_ecef, direction_ecef, up_ecef, viewport_w, viewport_h, hfov, vfov, ortho, faces, shift)]
        for v in extra or ():
            specs.append((v.position, v.direction, v.up, v.viewport_width, v.viewport_height, v.fov_x, v.fov_y,
                          v.ortho_extents, v.faces, getattr(v, "shift", None)))

        def spec_views(spec, M=None):
            pos, d0, u0, w, h, hf, vf, orth, fcs, shf = spec
            sx, sy = (float(shf[0]), float(shf[1])) if shf else (0.0, 0.0)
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
                    out.append(sel.ViewState(pos, d, u, vp, (-1.0 - sx) * hw, (1.0 - sx) * hw,
                                             (-1.0 - sy) * hh, (1.0 - sy) * hh))
                else:
                    v = sel.ViewState(pos, d, u, vp, float(hf), float(vf))
                    if sx or sy:
                        v = sel.ViewState(v.view_matrix, shifted_projection(self._cs, hf, vf, sx, sy), vp)
                    out.append(v)
            return out

        views = [v for s in specs for v in spec_views(s)]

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
            tot["tiles_visited"] += res.tiles_visited
            tot["tiles_culled"] += res.tiles_culled
            tot["to_render"] += len(res.tiles_to_render)
            tot["worker_queue"] += res.worker_thread_tile_load_queue_length
            tot["main_queue"] += res.main_thread_tile_load_queue_length
        if self._ds_excluder is not None:
            self._ds_excluder.only = None
        profile = HAND_OVER_PROFILE
        if profile is not None:
            self._hand_over[:] = (0.0, 0)
            t_load = time.perf_counter()
        with main_turn():                       # prepare_in_main_thread, once per finished tile, in here
            self._tileset.load_tiles()
        if profile is not None:                 # (seconds in load_tiles, of which in Python, tiles handed over)
            profile.append((time.perf_counter() - t_load, self._hand_over[0], self._hand_over[1]))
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
        return NativeViewResult(keys, to_unload, stats)

    def pop_ready(self):
        with self._lock:
            out, self._ready = self._ready, []
        return out

    def push_back_ready(self, rt):
        """Re-queue a ReadyTile the caller could not import this tick."""
        with self._lock:
            self._ready.insert(0, rt)

    def push_back_all(self, rts):
        """Re-queue, in their order, the ReadyTiles the caller could not build this step."""
        if rts:
            with self._lock:
                self._ready[:0] = rts

    def ready_count(self):
        """Tiles cesium-native has finished and the caller has not built yet."""
        return len(self._ready)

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

    def set_max_loads(self, n):
        """Tile loads in flight at once (requests and decoding); read by cesium-native on every
        update. The network threads follow (asset_fixes, "requests on threads of their own")."""
        self._max_loads = int(n)
        if self._tileset is not None:
            self._tileset.options.maximum_simultaneous_tile_loads = self._max_loads
            self._update_net_demand()

    def _update_net_demand(self):
        n = 0
        if self._tileset is not None:       # vector overlays are drawn here, they request nothing
            rasters = len(self._overlays) - len(self._vector_uids & self._overlays.keys())
            n = self._max_loads + OVERLAY_LOADS * rasters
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
        self._update_net_demand()           # 0: this tileset's share of the network threads goes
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


_ENU = {}


def enu_matrix(frame):
    """``enu_from_ecef_matrix`` of an origin (lat, lon, height), kept: every tile of a stream asks for the same."""
    frame = tuple(frame)
    M = _ENU.get(frame)
    if M is None:
        if len(_ENU) > 64:
            _ENU.clear()
        M = _ENU[frame] = enu_from_ecef_matrix(*frame)
    return M


def tile_ecef_matrix(transform_ecef, rtc=None, up_axis=1):
    """A tile's holder matrix in ECEF: T_tile · Translate(rtc), and Zup→Yup for legacy Z-up content (see
    blender_matrix_for_tile, which is the scene's ENU_from_ECEF times this)."""
    M = np.asarray(transform_ecef, dtype=np.float64).reshape(4, 4)
    if rtc:
        R = np.eye(4)
        R[:3, 3] = rtc
        M = M @ R
    if up_axis == 2:
        M = M @ _ZUP_TO_YUP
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
