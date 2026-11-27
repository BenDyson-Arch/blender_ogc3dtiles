"""
ui/__init__.py — Sidebar panel + modal streaming operator

Several tilesets stream at once (scene.ogc3dtiles.tilesets).  Each one is a
"stream": its own backend (pure Python or cesium-native), download manager,
root Empty and sub-collection ``3D Tiles / <name>``.  All streams share the
scene origin (ENU anchor) and the viewport camera.

Per tick (50 ms), per stream:
  1. drain worker results (graft external tilesets, queue ready tiles),
  2. build at most ``imports_per_tick`` tiles (numpy payloads, or GLBs
     through Blender's importer as the fallback),
  3. re-run the selection only if the view (incl. the root Empty) changed,
     something arrived, or 0.5 s passed,
  4. submit loads in priority order,
  5. evict least-recently-wanted hidden tiles above ``max_loaded_tiles``.
"""
from __future__ import annotations

import json
import math
import os
import time
import uuid

import bpy
from bpy.types import Operator, Panel, UIList

from .. import phases
from ..hints import hint
from ..camera import CesiumCameraAdapter
from ..io import (
    addon_pref,
    DiskCache,
    TileDownloadManager,
    default_cache_dir,
    ensure_collection,
    ensure_root_empty,
    http_get,
    build_tile_from_payload,
    build_voxel_lookup,
    build_voxel_volume,
    import_glb_file,
    remove_tiles,
    set_tile_visible,
    tile_world_matrix,
)
from ..tileset.backend import PythonBackend, make_backend, probe_cesium
from ..tileset.budget import cap_factor
from ..tileset.native_backend import GLOBE_URL
from .. import origin_change
from ..tileset.origin import origin_lla, set_origin
from ..tileset.traversal import (
    Tile,
    TileState,
    build_ecef_to_enu_matrix,
    ecef_to_geodetic,
    geodetic_to_ecef,
    graft_external,
    parse_tileset,
)

SELECTION_MAX_AGE_S = 0.5
EVICT_PERIOD_S = 2.0
EVICT_GRACE_S = 10.0       # never evict something the traversal wanted recently
RETRY_AFTER_S = 5.0
START_RETRY_S = 15.0       # re-try a tileset whose start failed (bad URL, offline …)
PYTHON_MAX_CONCURRENT = 64  # Python backend: parallel downloads at most (Concurrent Requests goes to 256)

# ── Cached backend probe ──────────────────────────────────────────────────────
_cesium_status: tuple = (False, "Not checked yet")


def _refresh_cesium_status():
    global _cesium_status
    _cesium_status = probe_cesium()


# ── Stream state ──────────────────────────────────────────────────────────────
class _Rec:
    __slots__ = ("holder", "data", "last_wanted", "visible", "tile", "count", "ecef", "hidden_t", "parked")

    def __init__(self, holder, data, tile=None):
        self.count = -1         # points + vertices, counted when the cap first needs it
        self.ecef = None        # holder matrix in ECEF, float64: globe navigation places the tile again from it
        self.holder = holder
        self.data = data
        self.last_wanted = time.monotonic()
        self.visible = False
        self.tile = tile
        self.hidden_t = self.last_wanted     # since when hidden (built hidden)
        self.parked = False     # out of the depsgraph (io.park_tile)


def _new_stream(key, name, url, token, max_sse) -> dict:
    return {
        "key": key, "name": name, "url": url, "token": token, "max_sse": max_sse,
        "backend": None, "mode": "python", "download_mgr": None,
        "root_tile": None, "root_obj": None, "coll": None,
        "tiles": {}, "ready": [], "failed_at": {},
        "last_sig": None, "last_sel_t": 0.0, "last_evict_t": 0.0,
        "render_keys": set(), "stats": {}, "error": None, "pending": 0,
    }


def _fresh_state() -> dict:
    return {"streams": {}, "camera_adapter": None, "origin_set": False,
            "choice": "AUTO", "cache": None, "start_failed": {}}


_state: dict = _fresh_state()


class _FallbackPrefs:
    photon_url = "https://photon.komoot.io/api/"
    terrain_tiles_url = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
    geoid_url = "https://raw.githubusercontent.com/CesiumGS/cesium-native/v0.59.0/data/WW15MGH.DAC"
    traversal_backend = "AUTO"
    cesium_install_path = ""


def _get_prefs(context):
    for key in (__package__.rpartition(".")[0],      # the extension's own id
                "blender_ogc3dtiles",
                "bl_ext.user_default.blender_ogc3dtiles",
                "user_default.blender_ogc3dtiles"):
        try:
            return context.preferences.addons[key].preferences
        except (KeyError, AttributeError):
            pass
    return _FallbackPrefs()


def _tile_key(tile: Tile) -> str:
    return tile.content_uri or f"tile@{id(tile)}"


def _frame(props, st=None):
    """(lat, lon, h) the stream's tiles and camera are expressed in: the scene
    origin, or the stream's own frame (a non-georeferenced tileset streamed
    once the origin was fixed sits at the Blender origin in its own axes)."""
    own = st.get("frame") if st else None
    return own or origin_lla(props)


def _enu_from_ecef(props, st=None):
    return build_ecef_to_enu_matrix(*_frame(props, st))


def _enabled_items(props):
    """Tileset list entries to stream; falls back to the single URL field."""
    items = [(i, it) for i, it in enumerate(props.tilesets) if it.enabled and item_url(it)]
    if not items and props.tileset_url.strip():
        empty = next((x for x in props.tilesets if not item_url(x)), None)
        it = empty if empty is not None else props.tilesets.add()
        it.name = _short_label(props.tileset_url)
        it.url = props.tileset_url.strip()
        it.ion_token = props.cesium_ion_token
        it.max_sse = props.max_screen_space_error
        it.enabled = True
        idx = next(i for i, x in enumerate(props.tilesets) if x == it)
        props.active_tileset = idx
        items = [(idx, it)]
    return items


def _item_key(item) -> str:
    """Stable per-entry id (survives list reordering / removal)."""
    if not item.uid:
        item.uid = uuid.uuid4().hex[:12]
    return item.uid


def _stream_key(index, item) -> str:      # kept for callers using the old signature
    return _item_key(item)


def effective_sse(props, item) -> float:
    """Global Max SSE is the live renderer setting; a tileset can override it."""
    return float(item.max_sse) if item.use_own_sse else float(props.max_screen_space_error)


def _push_sse(st, value):
    if st is None or st.get("backend") is None:
        return
    st["max_sse"] = value
    try:
        st["backend"].set_max_sse(float(value) * _state.get("cap_factor", 1.0))
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] set_max_sse failed: {e}")
    st["last_sig"] = None                 # force a re-selection on the next tick


def apply_item_sse(item):
    """Live per-tileset SSE edit → its running backend."""
    props = bpy.context.scene.ogc3dtiles
    st = _state["streams"].get(item.uid) if item.uid else None
    _push_sse(st, effective_sse(props, item))


def apply_global_sse(props):
    """Live global SSE edit → every stream that does not override it."""
    for item in props.tilesets:
        if not item.use_own_sse and item.uid:
            _push_sse(_state["streams"].get(item.uid), float(props.max_screen_space_error))


# ── Operators ─────────────────────────────────────────────────────────────────

class OGC3D_OT_TilesetAdd(Operator):
    """Add a tileset entry (prefilled from the URL field)"""
    bl_idname = "ogc3dtiles.tileset_add"
    bl_label = "Add Tileset"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        url = props.tileset_url.strip()
        if any(x.url.strip() == url for x in props.tilesets):
            url = ""                    # already in the list: new, empty entry
        it = props.tilesets.add()
        it.url = url
        it.ion_token = props.cesium_ion_token
        it.max_sse = props.max_screen_space_error
        it.name = _short_label(it.url) if it.url else f"tileset {len(props.tilesets)}"
        props.active_tileset = len(props.tilesets) - 1
        props.tileset_url = ""
        return {"FINISHED"}


def item_url(item, post: bool = False) -> str:
    """What the backend loads for a list entry: a URL, ``ion://<id>`` or the globe. ``post``: on Start, the
    manifest file of a 3dtiled aggregate is sent to its server (ValueError says why it could not)."""
    kind = getattr(item, "kind", "TILESET")
    if kind == "GLOBE":
        return GLOBE_URL
    if kind == "AGGREGATE":
        from .. import aggregate
        from ..io import addon_pref
        value = item.url.strip()
        if value.startswith("//") and not value.startswith("///"):
            value = bpy.path.abspath(value)
        server = addon_pref("aggregate_server", aggregate.DEFAULT_SERVER)
        u = aggregate.tileset_url(server, value, item.agg_params, post=post)
        return u or (f"aggregate:{value}" if value else "")   # not sent yet: Start sends it
    if kind == "ION":
        return f"ion://{item.ion_asset_id}" if item.ion_asset_id > 0 else ""
    return with_google_key(resolve_url(item.url))


GOOGLE_TILES_HOST = "tile.googleapis.com"


def is_google_url(url: str) -> bool:
    from urllib.parse import urlsplit
    try:
        return urlsplit(url.strip()).hostname == GOOGLE_TILES_HOST
    except ValueError:
        return False


def has_url_key(url: str) -> bool:
    from urllib.parse import parse_qs, urlsplit
    return bool(parse_qs(urlsplit(url).query).get("key"))


def with_google_key(url: str) -> str:
    """Google Photorealistic 3D Tiles take their API key as the URL's ``key=``: a URL without one gets the
    preferences' Google Maps API key (only that host ever gets it)."""
    if not is_google_url(url) or has_url_key(url):
        return url
    key = (addon_pref("google_maps_key", "") or "").strip()
    if not key:
        return url
    from urllib.parse import quote
    return url + ("&" if "?" in url else "?") + "key=" + quote(key, safe="")


def resolve_url(url: str) -> str:
    """Entry URL → what the backend loads: blend-relative ``//...`` and plain
    local / UNC paths become ``file:`` URLs (curl rejects bare paths)."""
    from .. import paths
    u = url.strip()
    if u.startswith("//") and not u.startswith("///"):
        u = bpy.path.abspath(u)
    return paths.path_to_url(u) if paths.is_local_path(u) else u


def _is_ion_url(url: str) -> bool:
    return url.startswith("ion://") or url.isdigit()


def item_token(item, props) -> str:
    """The ion token, for ion entries only (older files kept ion ids in the
    URL field): never sent as a header to other servers."""
    url = item_url(item)
    if not _is_ion_url(url):
        return ""
    return item.ion_token.strip() or props.cesium_ion_token.strip() or _default_ion_token()


def _default_ion_token() -> str:
    """Preferences > Tokens and Services: the token of ion entries that have none (the scene's own field,
    from older versions, still comes first)."""
    return (addon_pref("default_ion_token", "") or "").strip()


def overlays_live_toggle(scene, item) -> None:
    """TilesetItem.use_overlays changed: add / remove its overlays live."""
    st = _state["streams"].get(item.uid) if item.uid else None
    backend = st.get("backend") if st else None
    if backend is None or not hasattr(backend, "add_overlay"):
        return
    for ov in item.overlays:
        if not ov.enabled:
            continue
        if item.use_overlays:
            spec = _overlay_specs(item, only=ov)
            if spec:
                backend.add_overlay(spec[0])
        else:
            backend.remove_overlay(ov.uid)
    st["overlays"] = _overlay_specs(item)


def overlay_live_refresh(scene, ov) -> None:
    """An enabled overlay's settings changed while streaming: remove it and
    add it again with the new settings."""
    for it in scene.ogc3dtiles.tilesets:
        if any(o == ov for o in it.overlays):
            break
    else:
        return
    st = _state["streams"].get(it.uid) if it.uid else None
    backend = st.get("backend") if st else None
    if backend is None or not hasattr(backend, "add_overlay") or not it.use_overlays or not ov.enabled:
        return
    backend.remove_overlay(ov.uid)
    spec = _overlay_specs(it, only=ov)
    if spec:
        backend.add_overlay(spec[0])
    st["overlays"] = _overlay_specs(it)


def overlay_live_toggle(scene, ov) -> None:
    """OverlayItem.enabled changed: mirror it on the running backend."""
    props = scene.ogc3dtiles
    for it in props.tilesets:
        if any(o == ov for o in it.overlays):
            break
    else:
        return
    st = _state["streams"].get(it.uid) if it.uid else None
    backend = st.get("backend") if st else None
    if backend is None or not hasattr(backend, "add_overlay") or not it.use_overlays:
        return
    if not ov.uid:
        ov.uid = f"ov_{uuid.uuid4().hex[:8]}"
    if ov.enabled:
        spec = _overlay_specs(it, only=ov)
        if spec:
            backend.add_overlay(spec[0])
    else:
        backend.remove_overlay(ov.uid)
    st["overlays"] = _overlay_specs(it)


def _overlay_specs(item, only=None) -> list:
    """Backend specs for the enabled overlays of a tileset list entry."""
    specs = []
    if not getattr(item, "use_overlays", True):
        return specs
    for ov in item.overlays:
        if not ov.enabled or (only is not None and ov != only):
            continue
        if not ov.uid:
            ov.uid = f"ov_{uuid.uuid4().hex[:8]}"
        specs.append({"uid": ov.uid, "kind": ov.kind, "url": ov.url, "key": overlay_key(ov),
                      "layer": ov.layer, "style": ov.style, "matrix_set": ov.matrix_set,
                      "image_format": ov.image_format, "min_level": ov.min_level,
                      "max_level": ov.max_level, "detail_px": ov.detail_px})
    return specs


OVERLAY_KEY_PREFS = {"ION": "default_ion_token", "BING": "bing_maps_key", "GOOGLE": "google_maps_key"}


def overlay_key(ov) -> str:
    """The overlay's own key, else the preferences' key of its service."""
    own = (ov.key or "").strip()
    if own or ov.kind not in OVERLAY_KEY_PREFS:
        return own
    return (addon_pref(OVERLAY_KEY_PREFS[ov.kind], "") or "").strip()


def _overlay_alpha_lookup(props):
    table = {}
    for it in props.tilesets:
        for ov in it.overlays:
            if ov.uid:
                table[ov.uid] = float(ov.alpha)
    return lambda uid: table.get(uid, 1.0)


def _overlay_order_lookup(props):
    """Layer position of an overlay in its entry's list."""
    table = {}
    for it in props.tilesets:
        for i, ov in enumerate(it.overlays):
            if ov.uid:
                table[ov.uid] = i
    return lambda uid: table.get(uid, 0)


def _process_overlay_events(scene, props, st) -> bool:
    """Apply the native backend's raster attach / detach / free events to the
    tile objects; events for tiles not built yet wait in st['pending_overlays']."""
    from .. import overlays as ovl
    backend, tiles = st["backend"], st["tiles"]
    events = backend.pop_overlay_events() if hasattr(backend, "pop_overlay_events") else []
    if not events:
        return False
    pending = st.setdefault("pending_overlays", {})
    alpha_for = _overlay_alpha_lookup(props)
    order_for = _overlay_order_lookup(props)
    for ev in events:
        if ev[0] == "free":
            img = bpy.data.images.get(ev[1])
            if img is not None and img.users == 0:
                bpy.data.images.remove(img)
            continue
        key, uid = ev[1], ev[3]
        rec = tiles.get(key)
        obj = bpy.data.objects.get(rec.holder) if rec is not None else None
        if obj is None or obj.type != "MESH":
            if ev[0] == "attach":
                pending.setdefault(key, {})[uid] = ev
            else:
                pending.get(key, {}).pop(uid, None)
            continue
        try:
            ovl.apply_event(obj, ev, alpha_for, order_for)
            if ev[0] == "attach":                    # the overlay is this tile's color: corrected at once
                from .. import color_correct
                color_correct.new_tile(props, st, obj)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] overlay {ev[0]} failed on {key}: {e}")
    return True


class OGC3D_OT_OverlayAdd(Operator):
    """Add a raster overlay to the selected tileset (applied on the next Start)"""
    bl_idname = "ogc3dtiles.overlay_add"
    bl_label = "Add Overlay"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        if not (0 <= props.active_tileset < len(props.tilesets)):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        ov = it.overlays.add()
        ov.uid = f"ov_{uuid.uuid4().hex[:8]}"
        ov.name = f"overlay {len(it.overlays)}"
        it.active_overlay = len(it.overlays) - 1
        return {"FINISHED"}


class OGC3D_OT_OverlayRemove(Operator):
    """Remove the selected overlay (its rasters are dropped from loaded tiles)"""
    bl_idname = "ogc3dtiles.overlay_remove"
    bl_label = "Remove Overlay"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        if not (0 <= props.active_tileset < len(props.tilesets)):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        i = it.active_overlay
        if not (0 <= i < len(it.overlays)):
            return {"CANCELLED"}
        uid = it.overlays[i].uid
        st = _state["streams"].get(it.uid) if it.uid else None
        if st is not None and st.get("backend") is not None and hasattr(st["backend"], "remove_overlay"):
            st["backend"].remove_overlay(uid)
        it.overlays.remove(i)
        it.active_overlay = min(i, len(it.overlays) - 1)
        return {"FINISHED"}


class OGC3D_UL_Overlays(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.prop(item, "name", text="", emboss=False)
        row.label(text=item.kind)


# ── Clipping polygons ─────────────────────────────────────────────────────────
CLIP_SETTLE_S = 0.35        # rebuild the masks this long after the last edit


def clip_mark_dirty(scene, item) -> None:
    """Clipping settings of an entry changed: rebuild its masks soon."""
    st = _state["streams"].get(item.uid) if getattr(item, "uid", "") else None
    if st is not None:
        st["clip_dirty_t"] = time.monotonic()


def _clip_volumes(scene, props, item, st, dg=None):
    """(polygon loops in the tileset frame, [(box object name, centre, half size)])
    of an entry's enabled clipping objects."""
    from .. import clipping
    if not item.use_clipping:
        return [], []
    dg = dg or bpy.context.evaluated_depsgraph_get()
    root = bpy.data.objects.get(st.get("root_obj") or "")
    to_tileset = root.evaluated_get(dg).matrix_world.inverted() if root is not None else None
    loops, boxes = [], []
    for cp in item.clip_polygons:
        if not cp.enabled or cp.obj is None:
            continue
        if cp.shape == "BOX":
            c, h = clipping.box_extent(cp.obj.evaluated_get(dg).bound_box)
            boxes.append((cp.obj.name, c, h))
        else:
            loops.extend(clipping.object_loops(cp.obj, dg, to_tileset))
    return loops, boxes


def _clip_box_units(props, item, st) -> list:
    """The enabled boxes for the tile excluder (clipping.ecef_to_unit_box)."""
    import mathutils
    from .. import clipping
    from ..tileset.traversal import build_enu_to_ecef_matrix
    if not item.use_clipping:
        return []
    root = bpy.data.objects.get(st.get("root_obj") or "")
    to_tileset = root.matrix_world.inverted() if root is not None else mathutils.Matrix.Identity(4)
    enu = build_enu_to_ecef_matrix(*_frame(props, st))
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for cp in item.clip_polygons:
        if cp.enabled and cp.obj is not None and cp.shape == "BOX":
            c, h = clipping.box_extent(cp.obj.evaluated_get(dg).bound_box)
            m = to_tileset @ cp.obj.matrix_world
            out.append(clipping.ecef_to_unit_box(enu, [list(r) for r in m], c, h))
    return out


def _apply_excluders(props, st, item) -> None:
    """Hand the backend its excluders when they changed (a box move lands here)."""
    backend = st.get("backend")
    if backend is None or not hasattr(backend, "set_excluders"):
        return
    excluders = st.get("clip_ex_specs") or []
    # polygons have no place on the globe for a local tileset, so no tile test
    boxes = [] if st.get("clip_no_excluders") else _clip_box_units(props, item, st)
    sig = repr((excluders, boxes, item.clip_mode))
    if sig != st.get("clip_ex_sig"):
        backend.set_excluders(excluders, boxes, item.clip_mode)
        st["clip_ex_sig"] = sig
        st["last_sig"] = None


def _clip_frame_change(scene, depsgraph):
    """Keyframed volumes, in the viewport and in renders. Blender evaluates the
    scene again after this handler, so the frame gets these values."""
    props = getattr(scene, "ogc3dtiles", None)
    if props is None or not _state["streams"]:
        return
    for it in props.tilesets:
        st = _state["streams"].get(it.uid)
        animated = [cp for cp in it.clip_polygons if cp.enabled and cp.obj and _is_animated(cp.obj)]
        if st is None or not it.use_clipping or not animated:
            continue
        _clip_live(scene, st, it, depsgraph)
        # outlines are also baked for points, splats and masks, once the frame settles:
        # Render Converged waits for that, F12 and Ctrl+F12 can't
        if depsgraph.mode == "VIEWPORT" and any(cp.shape != "BOX" for cp in animated):
            st["clip_dirty_t"] = time.monotonic()


_clip_frame_change._bpy_persistent = True          # = @bpy.app.handlers.persistent


def _render_converged(props, t0, min_wait, frame):
    """One check of a render's wait: True when the frame's tiles have loaded, or Max wait has passed."""
    now = time.monotonic()
    quiet = now - _state.get("last_change_t", now)
    clip_pending = any(st.get("clip_dirty_t") is not None or st.get("clip_todo")
                       for st in _state["streams"].values())
    if (_state.get("pending_total", 1) == 0 and not clip_pending and quiet >= props.render_settle_s
            and now - t0 >= max(props.render_settle_s, min_wait)):
        print(f"[3DTiles] frame {frame}: tiles loaded in {now - t0:.1f} s")
        from ..io import flush_render_visibility
        flush_render_visibility()                     # the render sees exactly the tiles shown (main thread)
        tex_full_res_all()                            # ... with every texture at full resolution
        return True
    if now - t0 >= props.render_max_wait_s:
        print(f"[3DTiles] frame {frame}: Max wait ({props.render_max_wait_s:.0f} s) "
              f"reached with {_state.get('pending_total', '?')} tiles still loading, rendered as is")
        from ..io import flush_render_visibility
        flush_render_visibility()
        tex_full_res_all()
        return True
    return False


def _render_converge(scene, depsgraph):
    """Renders that Blender drives (blender -b -a / -f, F12, Ctrl+F12): before each frame renders, stream for
    the scene camera as the render depsgraph evaluated it and wait until the tiles have loaded. Blender runs
    this frame_change_post handler between evaluating the frame and rendering it, and evaluates again after
    it, so the tiles built here are in the frame.

    The command line runs it on the main thread: the wait is a loop of stream ticks. F12 and Ctrl+F12 run it
    on the render job's thread, where tiles cannot be built: there it hands the frame's view to
    _render_handoff_tick (a main-thread timer, the window keeps running during a render) and sleeps until that
    says the tiles are in. The render thread touches nothing while the main thread builds."""
    import threading
    props = getattr(scene, "ogc3dtiles", None)
    if props is None or depsgraph is None or depsgraph.mode != "RENDER" or not props.render_converge_cli:
        return
    if scene.camera is None or not any(it.enabled for it in props.tilesets):
        return
    from .. import camera as _camera
    from ..io import _render_pre
    cam = scene.camera.evaluated_get(depsgraph)
    if threading.current_thread() is not threading.main_thread():
        if bpy.app.background or not _state["streams"]:
            return                      # no stream to wait for
        _camera.RENDER_CAMERA[0] = (cam, depsgraph)
        try:                            # the view as plain matrices: the main thread must not read this depsgraph
            src = _camera.CesiumCameraAdapter(scene)._source(props, force_camera=True)
        finally:
            _camera.RENDER_CAMERA[0] = None
        if src is None:
            return
        req = {"scene_name": scene.name, "src": src, "frame": scene.frame_current,
               "done": threading.Event(), "t0": None}
        _state["render_req"] = req
        if not req["done"].wait(props.render_max_wait_s + 10.0):
            print("[3DTiles] render: the window did not answer, frame rendered as is")
        _render_pre(scene, cam=cam)
        return
    if not bpy.app.background:
        return
    first = not _state["streams"]       # a fresh session (the saved file may still say streaming)
    if first:
        props.is_streaming = False
        props.view_source = "CAMERA"
        if "FINISHED" not in bpy.ops.ogc3dtiles.start_stream():
            print("[3DTiles] command-line render: streaming could not start, rendering as is")
            return
    _camera.RENDER_CAMERA[0] = (cam, depsgraph)
    prev_source = props.view_source
    props.view_source = "CAMERA"
    t0 = time.monotonic()
    min_wait = props.render_warmup_s if first else 0.0
    _state["last_change_t"] = t0
    try:
        while True:
            stream_tick(bpy.context)
            if _render_converged(props, t0, min_wait, scene.frame_current):
                break
            time.sleep(0.03)
        _render_pre(scene, cam=cam)                 # point sizes from this frame's camera
    finally:
        _camera.RENDER_CAMERA[0] = None
        props.view_source = prev_source


def _render_handoff_tick():
    """Main-thread half of an F12 / Ctrl+F12 render (see _render_converge). While the render lasts the streams
    follow the frame being rendered, not the viewport, so its tiles stay as they are while it renders; the
    viewport's view comes back when the render ends."""
    try:
        from .. import camera as _camera
        req = _state.get("render_req")
        hold = _state.get("render_hold")           # (scene name, view_source before the render)
        if req is None:
            if hold is not None and _state.pop("render_release", False):
                _camera.RENDER_CAMERA[0] = None
                sc = bpy.data.scenes.get(hold[0])
                if sc is not None:
                    sc.ogc3dtiles.view_source = hold[1]
                _state["render_hold"] = None
            return 0.1
        scene = bpy.data.scenes.get(req["scene_name"])
        if scene is None:
            req["done"].set(); _state["render_req"] = None
            return 0.1
        props = scene.ogc3dtiles
        if req["t0"] is None:
            if hold is None:
                _state["render_hold"] = (scene.name, props.view_source)
            _state.pop("render_release", None)
            _camera.RENDER_CAMERA[0] = {"src": req["src"]}
            if props.view_source != "CAMERA":
                props.view_source = "CAMERA"
            req["t0"] = _state["last_change_t"] = time.monotonic()
        if not _state["streams"]:                   # the stream is driven by its own modal timer; none left
            req["done"].set(); _state["render_req"] = None
            return 0.1
        stream_tick(bpy.context)
        if _render_converged(props, req["t0"], 0.0, req["frame"]):
            req["done"].set(); _state["render_req"] = None
            return 0.05
        return 0.03
    except Exception as e:                           # noqa: BLE001 — never leave the render thread waiting
        print(f"[3DTiles] render wait failed: {e}")
        req = _state.get("render_req")
        if req is not None:
            req["done"].set(); _state["render_req"] = None
        return 0.5


def _render_release(*_args):
    _state["render_release"] = True


_render_release._bpy_persistent = True


_render_converge._bpy_persistent = True             # = @bpy.app.handlers.persistent


def _is_animated(o) -> bool:
    ad = o.animation_data
    return ad is not None and (ad.action is not None or len(ad.drivers) > 0)


def _parent_clip_objects(item, root) -> None:
    """Parentless clipping objects follow the tileset's root, staying in place."""
    for cp in item.clip_polygons:
        o = cp.obj
        if o is not None and o.parent is None:
            o.parent = root
            o.matrix_parent_inverse = root.matrix_world.inverted()


def _unparent_clip_object(o) -> None:
    m = o.matrix_world.copy()
    o.parent = None
    o.matrix_parent_inverse.identity()
    o.matrix_world = m


def _clip_live(scene, st, item, dg=None) -> None:
    """While an object is being dragged or animated: the cut follows through the
    shader's attributes. The rest waits for it to settle (_refresh_clip)."""
    from .. import clip_nodes, clipping
    root = bpy.data.objects.get(st.get("root_obj") or "")
    if root is None:
        return
    try:
        loops, boxes = _clip_volumes(scene, None, item, st, dg)
        small, _dense = clipping.split_polygons(loops)
        clip_nodes.update_volume_values(scene, item.uid, root.name, [loops[i] for i in small],
                                        boxes, dg)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] clipping: {e}")


def _refresh_clip(scene, props, st, item) -> None:
    """Rebuild an entry's clipping: the tiles' shared shader group, cesium masks
    for the densest outlines (only when they changed) and the point / splat
    Geometry Nodes group."""
    from .. import clip_nodes, clipping
    backend = st.get("backend")
    root = bpy.data.objects.get(st.get("root_obj") or "")
    _state["last_change_t"] = time.monotonic()
    try:
        loops, boxes = _clip_volumes(scene, props, item, st)
        small, dense = clipping.split_polygons(loops)
        frame = _frame(props, st)
        local = _frame_is_local(frame)
        # a keyframed volume can uncover any tile later on, and a render doesn't stream
        animated = [cp.obj for cp in item.clip_polygons if item.use_clipping and cp.enabled
                    and cp.obj and _is_animated(cp.obj)]
        clip_nodes.set_animated_deps(scene, item.uid, animated)
        st["clip_no_excluders"] = bool(animated) or (local and bool(loops))
        lonlat = [] if local else clipping.loops_to_lonlat(loops, frame)
        specs = clipping.clip_specs(item, [lonlat[i] for i in dense] if lonlat else [])
        excluders = [] if animated else clipping.clip_excluders(item, lonlat, n_boxes=len(boxes))
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] clipping: {e}")
        loops, boxes, specs, excluders, small = [], [], [], [], []
    op, outside = clipping.mode_op(item.clip_mode)
    sig = repr(specs)
    if backend is not None and hasattr(backend, "add_overlay") and sig != st.get("clip_sig"):
        for uid in st.get("clip_uids", []):
            backend.remove_overlay(uid)
        st["clip_uids"] = []
        for spec in specs:
            if backend.add_overlay(spec):
                st["clip_uids"].append(spec["uid"])
        st["clip_sig"] = sig
        st["last_sig"] = None
    st["clip_ex_specs"] = excluders
    _apply_excluders(props, st, item)
    clip_nodes.set_mode(scene, item.uid, *clipping.mode_attrs(item.clip_mode))
    if root is None:
        return
    try:
        _parent_clip_objects(item, root)
        coll = root.users_collection[0] if root.users_collection else scene.collection
        helper = clip_nodes.update_helper(item.uid, root, loops, coll)
        volumes = clip_nodes.update_volumes(scene, item.uid, root.name, [loops[i] for i in small], boxes)
        cfg = None
        if loops or boxes:
            cfg = clip_nodes.make_cfg(item.uid, op, outside, boxes, len(loops),
                                      helper.name if helper else "",
                                      [s["uid"] for s in specs], item.clip_geometry, volumes)
        st["clip_todo"] = clip_nodes.apply_to_tileset(root, cfg)
    except Exception as e:                           # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"[3DTiles] clipping nodes: {e}")


def _tick_clip(scene, props, st, now) -> None:
    if not _state.get("origin_set"):
        return
    if st.get("clip_todo"):
        from .. import clip_nodes
        st["clip_todo"] = clip_nodes.apply_to_tiles(st["clip_todo"])
        if not st["clip_todo"]:
            clip_nodes.prune_groups(bpy.data.objects.get(st.get("root_obj") or ""))
    t, tb = st.get("clip_dirty_t"), st.get("clip_box_t")
    full = t is not None and now - t >= CLIP_SETTLE_S
    item = next((it for it in props.tilesets if it.uid == st["key"]), None)
    if item is not None and not full and (t is not None or tb is not None):
        _clip_live(scene, st, item)
    if not full and (tb is None or now - tb < CLIP_SETTLE_S):
        return
    st["clip_box_t"] = None
    if full:
        st["clip_dirty_t"] = None
    if item is not None:
        (_refresh_clip(scene, props, st, item) if full else _apply_excluders(props, st, item))


def _clip_depsgraph_watch(scene, depsgraph):
    """A clipping object moved or was edited: rebuild that tileset's masks."""
    if not _state["streams"]:
        return
    props = getattr(scene, "ogc3dtiles", None)
    if props is None:
        return
    watched, polygons, boxes, roots = {}, set(), {}, {}
    for it in props.tilesets:
        if it.use_clipping and it.uid in _state["streams"]:
            for cp in it.clip_polygons:
                if cp.enabled and cp.obj is not None:
                    watched.setdefault(cp.obj.name, []).append(it)
                    if cp.shape != "BOX":
                        polygons.add(cp.obj.name)
                    else:
                        boxes.setdefault(cp.obj.name, []).append(it)
            if watched:
                roots[_state["streams"][it.uid].get("root_obj")] = it
    if not watched:
        return
    for u in depsgraph.updates:
        idb = u.id
        name = getattr(idb, "name", None)
        # a box move only needs its attributes (_clip_live) and tile excluder;
        # polygons are baked for the masks and Geometry Nodes, so they rebuild on
        # a move too, as does everything when the tileset moves
        if isinstance(idb, bpy.types.Object) and u.is_updated_transform and name in roots:
            st = _state["streams"][roots[name].uid]
            m = tuple(tuple(r) for r in idb.matrix_world)
            if st.get("clip_root_m", m) != m:
                clip_mark_dirty(scene, roots[name])
            st["clip_root_m"] = m
        if isinstance(idb, bpy.types.Object) and name in watched and (
                u.is_updated_geometry or (u.is_updated_transform and name in polygons)):
            for it in watched[name]:
                clip_mark_dirty(scene, it)
        elif isinstance(idb, bpy.types.Object) and u.is_updated_transform and name in boxes:
            for it in boxes[name]:
                _state["streams"][it.uid]["clip_box_t"] = time.monotonic()
        elif isinstance(idb, (bpy.types.Mesh, bpy.types.Curve)):
            for oname, its in watched.items():
                o = bpy.data.objects.get(oname)
                if o is not None and o.data is not None and o.data.name == name:
                    for it in its:
                        clip_mark_dirty(scene, it)


_clip_depsgraph_watch._bpy_persistent = True       # = @bpy.app.handlers.persistent


class OGC3D_OT_ClipAdd(Operator):
    """Add the selected mesh / curve objects as clipping volumes of the active
    tileset (an empty slot when none is selected); cube-like meshes become boxes"""
    bl_idname = "ogc3dtiles.clip_add"
    bl_label = "Add Clipping Volume"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        if not (0 <= props.active_tileset < len(props.tilesets)):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        have = {cp.obj for cp in it.clip_polygons if cp.obj is not None}
        sel = [o for o in context.selected_objects
               if o.type in {"MESH", "CURVE"} and "tile_url" not in o and o not in have]
        from .. import clipping
        for o in sel or [None]:
            cp = it.clip_polygons.add()
            if o is not None:
                cp.obj = o
                if o.type == "MESH" and clipping.looks_like_box(len(o.data.vertices),
                                                                 len(o.data.polygons)):
                    cp.shape = "BOX"
        it.active_clip = len(it.clip_polygons) - 1
        it.use_clipping = True
        clip_mark_dirty(context.scene, it)
        return {"FINISHED"}


class OGC3D_OT_ClipRemove(Operator):
    """Remove the selected clipping volume"""
    bl_idname = "ogc3dtiles.clip_remove"
    bl_label = "Remove Clipping Volume"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        if not (0 <= props.active_tileset < len(props.tilesets)):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        i = it.active_clip
        if not (0 <= i < len(it.clip_polygons)):
            return {"CANCELLED"}
        o = it.clip_polygons[i].obj
        if o is not None and o.parent is not None and o.parent.get("ogc3dtiles_root"):
            _unparent_clip_object(o)
        it.clip_polygons.remove(i)
        it.active_clip = max(0, min(i, len(it.clip_polygons) - 1))
        clip_mark_dirty(context.scene, it)
        return {"FINISHED"}


class OGC3D_UL_ClipPolygons(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.prop(item, "obj", text="")
        row.prop(item, "shape", text="")


class OGC3D_OT_TilesetRemove(Operator):
    """Remove the selected tileset entry (and its objects)"""
    bl_idname = "ogc3dtiles.tileset_remove"
    bl_label = "Remove Tileset"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        i = props.active_tileset
        if 0 <= i < len(props.tilesets):
            key = _item_key(props.tilesets[i])
            st = _state["streams"].pop(key, None)
            if st is not None:
                _teardown_stream(st, remove_objects=True)
            props.tilesets.remove(i)
            props.active_tileset = max(0, min(i, len(props.tilesets) - 1))
            _forget_tiles_data(context.scene)
        return {"FINISHED"}


class OGC3D_OT_StartStream(Operator):
    """Start streaming all enabled tilesets"""
    bl_idname = "ogc3dtiles.start_stream"
    bl_label = "Start Streaming"
    bl_options = {"REGISTER"}

    confirmed: bpy.props.BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        """Ask first when this Start would write the scene's georeference over keys or objects already there."""
        from .. import scene_georef
        scene = context.scene
        conf = None if scene.ogc3dtiles.is_streaming else scene_georef.start_confirmation(scene, scene.ogc3dtiles)
        return origin_change.ask(self, context, conf, "Start")

    def draw(self, context):
        origin_change.draw_dialog(self, self.layout)

    def execute(self, context):
        global _state
        scene = context.scene
        props = scene.ogc3dtiles
        if self.confirmed:
            from .. import scene_georef
            scene_georef.allow_write(scene)
        if props.is_streaming:
            self.report({"WARNING"}, "Already streaming")
            return {"CANCELLED"}
        items = _enabled_items(props)
        if not items:
            self.report({"ERROR"}, "No tileset URL")
            return {"CANCELLED"}

        # tiles left on screen by Stop belong to a dead selection: drop them so
        # a restart never keeps stale geometry around
        for st in list(_state["streams"].values()):
            _teardown_stream(st, remove_objects=True)
        _state = _fresh_state()
        from ..io import ply_tiles
        ply_tiles.configure()                        # Build tiles with Geometry Nodes (PLY): read once per Start
        from ..io import addon_pref
        from ..tileset import seam_normals
        seam_normals.configure(addon_pref("seam_normals", True))   # Smooth Normals Across Seams: once per Start
        from ..tileset import tex_lod
        tex_lod.configure(addon_pref("texture_detail_by_screen", True))   # Texture Detail by Screen Size
        from ..tileset import weld
        weld.configure(addon_pref("share_vertices", True))         # Share Vertices Within Tiles: once per Start
        from ..tileset import timeline
        timeline.configure(addon_pref("record_load_timeline", False))   # developer: Record Load Timeline
        props.status_text = "Connecting…"
        props.tiles_loaded = 0
        props.tiles_pending = 0
        prefs = _get_prefs(context)
        _state["choice"] = getattr(prefs, "traversal_backend", "AUTO") or "AUTO"
        _state["cache"] = DiskCache(default_cache_dir(), enabled=props.use_disk_cache)
        if props.use_disk_cache:
            from .extras import trim_cache_once
            trim_cache_once(_state["cache"].root)
        _state["camera_adapter"] = CesiumCameraAdapter(scene)
        # CUSTOM: the user's lat/lon/h is the origin; AUTO: decided per tileset in _decide_origin()
        if props.origin_mode == "CUSTOM":
            props.origin_valid = True
        # SEARCH: a picked place is a custom origin; before any pick it
        # behaves like Auto (centre on the tileset)
        _state["origin_set"] = props.origin_mode == "CUSTOM" or (
            props.origin_mode in ("SEARCH", "DATASET") and props.origin_valid)
        # BlenderGIS's GeoScene keys: the origin goes to crs x / crs y, whatever the mode; an origin the choice
        # has already set is written as the scene's reference (when it may be) and followed
        from .. import scene_georef
        if scene_georef.start(scene, props, decided=_state["origin_set"]):
            _state["origin_set"] = True

        started = 0
        for index, item in items:
            st = _start_item(scene, props, item)
            if st.get("error"):
                self.report({"WARNING"}, f"{st['name']}: {st['error']}")
            else:
                started += 1
        if not started:
            self.report({"ERROR"}, "No tileset could be started")
            return {"CANCELLED"}

        _orient_viewport(context, props)
        if props.hide_relation_lines:
            _set_relationship_lines(context, False)
        if bpy.app.background:
            props.is_streaming = True      # drive with ui.stream_tick() yourself
        elif MODAL_RUNNING[0]:
            # Stop then Start inside one script leaves the previous modal alive (it
            # only exits on its next event): reuse it instead of stacking another
            props.is_streaming = True
            props.status_text = "Streaming…"
        else:
            bpy.ops.ogc3dtiles.modal_stream("INVOKE_DEFAULT")
        return {"FINISHED"}



def _start_item(scene, props, item) -> dict:
    """Create and start the stream for one list entry; registers it in
    ``_state`` (with ``error`` set when the start failed)."""
    failed = ""
    try:
        url = item_url(item, post=True)
    except Exception as e:                           # noqa: BLE001
        url, failed = item_url(item), str(e)
    default_name = ("WGS84 globe" if url == GLOBE_URL else
                    f"ion {url[6:]}" if url.startswith("ion://") else
                    os.path.splitext(os.path.basename(item.url.strip().replace("\\", "/")))[0][:40] or "aggregate"
                    if item.kind == "AGGREGATE" else _short_label(url))
    st = _new_stream(_item_key(item), item.name or default_name,
                     url, item_token(item, props), effective_sse(props, item))
    st["overlays"] = _overlay_specs(item)
    st["terrain"] = item.kind == "TERRAIN"
    if item.use_clipping:
        st["clip_dirty_t"] = 0.0          # masks once the scene origin is known
    try:
        if failed:
            raise RuntimeError(failed)
        _start_stream(scene, props, st, _state["choice"], _state["cache"])
        if st["name"] != item.name:
            item.name = st["name"]
    except Exception as e:                           # noqa: BLE001
        import traceback
        traceback.print_exc()
        st["error"] = str(e)
        st["backend"] = None
        _state["start_failed"][st["key"]] = time.monotonic()
    _state["streams"][st["key"]] = st
    return st


def _start_stream(scene, props, st, choice, cache) -> None:
    backend = make_backend(choice, max_sse=st["max_sse"] * _state.get("cap_factor", 1.0),
                           max_tiles=props.max_loaded_tiles,
                           max_cached_mb=props.native_cache_mb,
                           max_simultaneous_loads=props.max_concurrent_requests,
                           detail_falloff=props.detail_falloff,
                           max_dist=props.load_distance,
                           cache_dir=cache.root if props.use_disk_cache else None,
                           direct_mesh=addon_pref("direct_mesh", True),
                           cache_network_files=addon_pref("cache_network_files", False),
                           read_metadata=props.read_metadata,
                           voxel_grids=props.voxel_display != "FACES",
                           voxel_exaggeration=1.0 if props.voxel_display == "PROJECT" else props.voxel_exaggeration,
                           foveated_cone=props.foveated_cone,
                           foveated_relaxation=props.foveated_relaxation)
    # two entries can share a label (same share-link token, user-typed names):
    # give the second one its own collection + root Empty
    label = st["name"]
    taken = {o["name"] for k, o in _state["streams"].items() if k != st["key"] and o.get("coll")}
    if label in taken:
        n = 2
        while f"{label} - {n}" in taken:
            n += 1
        label = f"{label} - {n}"
    st["name"] = label
    sub = _coll_name(label)
    st["coll"] = ensure_collection(scene, sub).name
    st["root_obj"] = ensure_root_empty(scene, _root_name(label), sub).name

    if isinstance(backend, PythonBackend):
        if st["url"] == GLOBE_URL:
            raise RuntimeError("The WGS84 globe needs the cesium-native backend")
        if _is_ion_url(st["url"]):
            raise RuntimeError("Cesium ion assets need the cesium-native backend")
        if st.get("terrain"):
            raise RuntimeError("Quantized-mesh terrain needs the cesium-native backend")
        headers = {}
        if st["token"]:
            headers["Authorization"] = f"Bearer {st['token']}"
        raw = http_get(st["url"], headers)
        data = json.loads(raw.decode("utf-8"))
        root_tile = parse_tileset(data, st["url"])
        backend.set_root(root_tile)
        st["root_tile"] = root_tile
        cx, cy, cz, root_r = root_tile.sphere_ecef()
        st["frame"] = _decide_origin(props, (cx, cy, cz), root_r)
        st["frame_set"] = True
        from .. import scene_georef
        from ..tileset.georef import volume_of
        scene_georef.place_root(scene, props, st, volume_of(root_tile.bounding_volume, root_tile.transform))
        if not bpy.app.background:
            fit_clip_range(root_r)
        st["download_mgr"] = TileDownloadManager(
            # its own thread per download: kept at the old maximum of the setting (256 is for cesium-native)
            max_concurrent=min(PYTHON_MAX_CONCURRENT, props.max_concurrent_requests),
            token=st["token"], cache=cache,
            direct_mesh=addon_pref("direct_mesh", True))
        st["mode"] = "python"
        _add_root_bbox(scene, st)
    else:
        headers = {}
        # the ion token goes to Cesium ion through the Tileset constructor,
        # never as a header to other servers
        backend.main_thread_ms = max(4.0, 12.0 * props.imports_per_tick)
        backend.on_main_thread_ready = _make_native_builder(scene, props, st)
        backend.load_tileset(url=st["url"], ion_token=st["token"],
                             options={"request_headers": headers,
                                      "overlays": st.get("overlays") or []})
        st["mode"] = "native"
    st["backend"] = backend


def _forget_tiles_data(scene) -> None:
    """No stream left: the next tileset's columns and voxels start afresh. A column
    kept from the last one would drive the colors of tiles that don't have it."""
    if _state["streams"]:
        return
    from .. import voxel_lookup
    from ..tileset.feature_meta import REGISTRY
    voxel_lookup.clear()
    REGISTRY.clear()
    props = scene.ogc3dtiles
    props.meta_columns.clear()
    props.meta_classes.clear()
    props["meta_column"] = ""
    if "ogc3d_voxel_colors" in scene:
        del scene["ogc3d_voxel_colors"]


ORIGIN_WAIT_S = 10.0


def _markers_item(props, st):
    """The tileset of a stream: the markers settings are its own."""
    return next((x for x in props.tilesets if x.uid == st.get("key")), None)


def _dataset_markers(scene, props, st) -> None:
    """Beta: the Empties of an aggregate's datasets, made (or removed) when the checkbox or the list changes."""
    from ..tileset.feature_meta import TILESET_METADATA
    it = _markers_item(props, st)
    want = bool(it is not None and it.dataset_markers and it.dataset_empties)
    sig = (want, TILESET_METADATA.version, _state["origin_set"])
    if st.get("markers_sig") == sig or not _state["origin_set"]:
        return
    st["markers_sig"] = sig
    from .. import dataset_empties
    try:
        if want:
            if TILESET_METADATA.datasets_of(st.get("url") or ""):
                root_obj, coll = _root_and_coll(scene, st)
                dataset_empties.markers(scene, st, root_obj, coll, _frame(props, st))
        else:
            dataset_empties.remove_markers(st)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] dataset markers: {e}")


def _stream_hidden(st) -> bool:
    """The tileset's eye in the list (its collection, in this view layer) is closed."""
    try:
        lc = _layer_collection(bpy.context.view_layer.layer_collection, st.get("coll") or "")
    except Exception:                                # noqa: BLE001
        return False
    return lc is not None and (lc.hide_viewport or lc.exclude)


def _origin_waits(props, st, center_ecef, radius_m, now) -> bool:
    """Auto origin: the first tileset of the list that is ticked, visible and has a place decides. A tileset
    whose centre is known waits, at most ORIGIN_WAIT_S, while one that comes before it has yet to say where it
    is. A global tileset (Google, a terrain layer, the bare globe: no place of its own) and a hidden one come
    after every other, so they wait for any of them."""
    if _state["origin_set"]:
        return False
    near_centre = math.dist(center_ecef, (0.0, 0.0, 0.0)) < LOCAL_TILESET_RADIUS_M
    if near_centre and (radius_m is None or radius_m >= LOCAL_TILESET_RADIUS_M):
        st["is_global"] = True
    if now - st.setdefault("origin_wait_t", now) > ORIGIN_WAIT_S:
        return False
    order = {it.uid: i for i, it in enumerate(props.tilesets)}
    last = len(order)

    def rank(s):
        return (bool(s.get("is_global")) or _stream_hidden(s), order.get(s.get("key"), last))

    mine = rank(st)
    return any(o is not st and o.get("backend") is not None and not o.get("frame_set") and not o.get("is_global")
               and not o.get("error") and not o.get("paused") and rank(o) < mine
               for o in _state["streams"].values())


def _decide_origin(props, center_ecef, radius_m=None):
    """Scene-origin policy, evaluated when a tileset's centre becomes known.
    Only the first tileset of a session can move the origin; afterwards every
    stream shares it. Returns the stream's own (lat, lon, h) frame when it
    can't: a tileset that isn't georeferenced (its centre sits deep inside the
    Earth) arriving once the origin is fixed lands at the Blender origin in its
    own axes instead of 6000 km underground. None: the scene origin."""
    cx, cy, cz = center_ecef
    near_centre = math.dist((cx, cy, cz), (0.0, 0.0, 0.0)) < LOCAL_TILESET_RADIUS_M
    is_global = near_centre and (radius_m is None or radius_m >= LOCAL_TILESET_RADIUS_M)
    if _state["origin_set"]:
        if near_centre and not is_global and not is_local_origin(props):
            print("[3DTiles] Tileset is not georeferenced: placed at the scene origin in its own axes")
            return _local_frame(cz)
        return None
    if is_global:
        # a global tileset (Google, a terrain layer): its centre is the Earth's
        # centre, which is no origin. Keep whatever origin is set, else the
        # lat/lon/h in the panel (use Custom to pick the place of interest)
        print("[3DTiles] Global tileset: origin kept at "
              f"{props.origin_lat:.4f}, {props.origin_lon:.4f} (set a Custom origin to move)")
        props.origin_valid = True
        _state["origin_set"] = True
        for other in _state["streams"].values():
            other["last_sig"] = None
        return None
    if props.origin_mode == "AUTO" and props.origin_valid:
        ox, oy, oz = geodetic_to_ecef(*origin_lla(props))
        d_km = math.dist((cx, cy, cz), (ox, oy, oz)) / 1000.0
        if d_km <= props.origin_reuse_km:
            print(f"[3DTiles] Scene origin kept (tileset centre {d_km:.1f} km away)")
            _state["origin_set"] = True
            _adopt_origin(props)
            for other in _state["streams"].values():
                other["last_sig"] = None
            return None
        print(f"[3DTiles] Scene origin re-centred: tileset centre {d_km:.1f} km "
              f"> {props.origin_reuse_km:g} km")
    if near_centre:
        _set_origin_local(props, cz)
    else:
        _set_origin_from_ecef(props, cx, cy, cz)
    props.origin_valid = True
    _state["origin_set"] = True
    if not near_centre:
        _adopt_origin(props)
    for other in _state["streams"].values():
        other["last_sig"] = None
    return None


def _adopt_origin(props) -> None:
    """The origin the add-on just chose becomes the scene's reference, when it may (``scene_georef.adopt``)."""
    from .. import scene_georef
    lat, lon, _h = origin_lla(props)
    try:
        scene_georef.adopt(props.id_data, props, lat, lon)
    except Exception as e:                           # noqa: BLE001 — the tiles stream on in the add-on's own frame
        import traceback
        traceback.print_exc()
        print(f"[3DTiles] Scene georeference not written: {e}")


# ── Place search (Photon) ─────────────────────────────────────────────────────
_places: list = []          # last search results: {label, lat, lon, kind}


def place_search(context) -> str:
    """Run the Photon query in Location > Change…; returns a status text."""
    from .. import geosearch
    props = context.scene.ogc3dtiles
    q = props.place_query.strip()
    _places.clear()
    if not q:
        return ""
    prefs = _get_prefs(context)
    try:
        _places.extend(geosearch.photon_search(q, getattr(prefs, "photon_url", geosearch.PHOTON_URL)))
    except Exception as e:                           # noqa: BLE001
        return f"Search failed: {e}"
    return f"{len(_places)} place(s)" if _places else "No place found"


def _on_place_query(self, context):
    self.place_status = place_search(context)
    for area in context.screen.areas if context.screen else []:
        area.tag_redraw()


def _start_stream_in_view():
    """Start streaming from a timer (no operator context): run Start in the
    first 3D view."""
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    region = next(r for r in area.regions if r.type == "WINDOW")
                    with bpy.context.temp_override(window=window, screen=window.screen,
                                                   area=area, region=region):
                        bpy.ops.ogc3dtiles.start_stream()
                    return
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] restart after place pick failed: {e}")


def _look_at_origin(context, z: float = 0.0):
    """Point the 3D views at the new origin (at height ``z``) from 1.5 km, 60° down."""
    import mathutils
    from .. import globe_nav
    globe_nav.sync_origin(context.scene)
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            r3d = area.spaces.active.region_3d
            r3d.view_location = (0.0, 0.0, z)
            r3d.view_rotation = mathutils.Euler((math.radians(60), 0, 0), "XYZ").to_quaternion()
            r3d.view_distance = 1500.0
            area.tag_redraw()


def origin_to_dataset(context, props) -> None:
    """Location > Change… > Dataset: the origin goes to the dataset named in props.origin_dataset. Called from the
    field's update, so stopping and starting the stream is left to a timer."""
    from .. import dataset_empties
    name = props.origin_dataset.strip()
    if not name:
        return
    lla = dataset_empties.find(name)
    if lla is None:
        hits = dataset_empties.names_matching(name)
        lla = dataset_empties.find(hits[0]) if len(hits) == 1 else None
        if lla is None:
            props.place_status = (f"No dataset named '{name}'" if not hits
                                  else f"{len(hits)} datasets match '{name}'")
            return
        name = hits[0]
    scene = context.scene
    from .. import scene_georef
    if scene_georef.confirmation(scene, props, lla) is not None:
        origin_change.hold_dataset(scene, lla, name)          # Move Origin Here… asks first
        props.place_status = f"{name}: Move Origin Here… moves the origin there"
        return
    scene_name = scene.name
    bpy.app.timers.register(lambda: move_to_dataset(bpy.data.scenes.get(scene_name), lla, name), first_interval=0.05)


def move_to_dataset(scene, lla, name: str, confirmed: bool = False) -> None:
    """The origin goes to the dataset's centre (and becomes the scene's reference when it may); a running
    stream restarts there. Called from a timer or from Move Origin Here…"""
    if scene is None:
        return None
    from .. import scene_georef
    pr = scene.ogc3dtiles
    was_streaming = pr.is_streaming
    if was_streaming:
        bpy.ops.ogc3dtiles.stop_stream()
    set_origin(pr, *lla)
    pr.origin_valid = True
    pr.origin_place = name
    following = scene_georef.adopt(scene, pr, lla[0], lla[1], confirmed=confirmed)
    pr.place_status = f"Origin at {name}: {lla[0]:.5f}, {lla[1]:.5f}, {lla[2]:.0f} m"
    print(f"[3DTiles] Scene origin: dataset {name} lat={lla[0]:.5f} lon={lla[1]:.5f} h={lla[2]:.1f} m")
    _look_at_origin(bpy.context, lla[2] if following else 0.0)
    if was_streaming:
        _start_stream_in_view()
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()
    return None


class OGC3D_OT_PlaceSearch(Operator):
    """Search a place by name (Photon / OpenStreetMap)"""
    bl_idname = "ogc3dtiles.place_search"
    bl_label = "Search Place"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        props.place_status = place_search(context)
        return {"FINISHED"}


class OGC3D_OT_PlacePick(Operator):
    """Put the scene origin at this place (ground height from terrain tiles + EGM96 geoid);
    a running stream restarts there"""
    bl_idname = "ogc3dtiles.place_pick"
    bl_label = "Use Place"

    index: bpy.props.IntProperty(default=0)
    confirmed: bpy.props.BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        from .. import scene_georef
        if not (0 <= self.index < len(_places)):
            return {"CANCELLED"}
        p = _places[self.index]
        props = context.scene.ogc3dtiles
        conf = scene_georef.confirmation(context.scene, props, (p["lat"], p["lon"], props.origin_height))
        return origin_change.ask(self, context, conf, "Move Origin")

    def draw(self, context):
        origin_change.draw_dialog(self, self.layout)

    @classmethod
    def description(cls, context, properties):
        if 0 <= properties.index < len(_places):
            pl = _places[properties.index]
            kind = f" ({pl['kind'].replace('_', ' ')})" if pl["kind"] else ""
            return (f"{pl['label']}{kind}\n{pl['lat']:.5f}, {pl['lon']:.5f}\n"
                    "Put the scene origin here")
        return cls.__doc__

    def execute(self, context):
        import threading
        from .. import geosearch
        from ..io import default_cache_dir
        if not (0 <= self.index < len(_places)):
            return {"CANCELLED"}
        p = dict(_places[self.index])
        props = context.scene.ogc3dtiles
        prefs = _get_prefs(context)
        terrain = getattr(prefs, "terrain_tiles_url", geosearch.TERRARIUM_URL)
        geoid = getattr(prefs, "geoid_url", geosearch.GEOID_URL)
        cache = default_cache_dir()
        was_streaming = props.is_streaming
        if was_streaming:
            bpy.ops.ogc3dtiles.stop_stream()       # the old tiles go at the next Start
        # latitude / longitude at once (a Start pressed meanwhile lands at the
        # place); the height follows and restarts a stream started meanwhile
        set_origin(props, p["lat"], p["lon"], props.origin_height)
        props.origin_valid = True
        props.origin_place = p["label"]
        origin_change.clear_pending(context.scene)
        from .. import scene_georef
        scene_georef.adopt(context.scene, props, p["lat"], p["lon"], confirmed=self.confirmed)
        props.place_status = "Fetching the ground height..."
        # the height lookup downloads a terrain tile (and the geoid grid the
        # first time): off the main thread, so Blender stays responsive
        box = {}
        threading.Thread(target=lambda: box.update(
            r=geosearch.ellipsoid_height(p["lat"], p["lon"], cache, terrain, geoid)),
            daemon=True).start()
        scene_name = context.scene.name

        def _apply():
            if "r" not in box:
                return 0.1
            scene = bpy.data.scenes.get(scene_name)
            if scene is None:
                return None
            pr = scene.ogc3dtiles
            h, msl, n, notes = box["r"]
            # following the scene's reference, Z is absolute height: the origin stays on the ellipsoid and the
            # ground is at Z = h; otherwise the origin goes on the ground, as before
            following = pr.location_choice == "GEOREF"
            if not following:
                set_origin(pr, p["lat"], p["lon"], h)
            pr.origin_valid = True
            pr.place_status = (f"Ground {msl:.0f} m + geoid {n:+.0f} m = {h:.0f} m (ellipsoid)"
                               + (f", at Z {h:.0f} m" if following else "")
                               + ("; " + "; ".join(notes) if notes else ""))
            print(f"[3DTiles] Scene origin: {p['label']} lat={p['lat']:.5f} lon={p['lon']:.5f} "
                  f"h={h:.1f} m (ground {msl:.1f} + geoid {n:.1f})")
            _look_at_origin(bpy.context, h if following else 0.0)
            if pr.is_streaming:                    # started while the height was pending
                bpy.ops.ogc3dtiles.stop_stream()
                bpy.app.timers.register(lambda: _start_stream_in_view(), first_interval=0.3)
            elif was_streaming:
                _start_stream_in_view()
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    area.tag_redraw()
            return None

        bpy.app.timers.register(_apply, first_interval=0.05)
        return {"FINISHED"}


class OGC3D_OT_OriginReset(Operator):
    """Forget the stored origin so the next Start re-centres on the first tileset"""
    bl_idname = "ogc3dtiles.origin_reset"
    bl_label = "Reset Origin"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        props.origin_valid = False
        _state["origin_set"] = False
        self.report({"INFO"}, "Origin will be re-centred on the next Start")
        return {"FINISHED"}


def _relationship_lines_shown(context) -> bool:
    sd = getattr(context, "space_data", None)
    if sd is not None and sd.type == "VIEW_3D":
        return bool(sd.overlay.show_relationship_lines)
    for area in context.screen.areas:
        if area.type == "VIEW_3D":
            return bool(area.spaces.active.overlay.show_relationship_lines)
    return True


class OGC3D_OT_RelationLines(Operator):
    """Toggle the dashed parent-relation lines overlay in every 3D viewport"""
    bl_idname = "ogc3dtiles.relation_lines"
    bl_label = "Toggle Relation Lines"

    def execute(self, context):
        _set_relationship_lines(context, not _relationship_lines_shown(context))
        return {"FINISHED"}


class OGC3D_OT_StopStream(Operator):
    """Stop streaming"""
    bl_idname = "ogc3dtiles.stop_stream"
    bl_label = "Stop Streaming"
    bl_options = {"REGISTER"}

    def execute(self, context):
        context.scene.ogc3dtiles.is_streaming = False
        tex_full_res_all()                           # the tiles left on screen keep full-resolution textures
        for st in _state["streams"].values():
            _teardown_stream(st, remove_objects=False)
        context.scene.ogc3dtiles.status_text = "Stopped"
        from ..io import flush_render_visibility, ply_tiles
        ply_tiles.pool_clear()                       # objects made ahead for tiles that will not come now
        flush_render_visibility()                    # the tiles left on screen render as shown
        if ply_tiles.stats_text():
            print(f"[3DTiles] {ply_tiles.stats_text()}")
        ply_tiles.cleanup()                          # files no tile uses; the tiles left on screen keep theirs
        return {"FINISHED"}


def _teardown_stream(st, remove_objects: bool):
    if st.get("merged"):                         # Merge Settled Tiles: the tiles as they were, first
        from ..io import merge_tiles
        merge_tiles.split_all(st)
    dm = st.get("download_mgr")
    if dm:
        dm.cancel_all()
    b = st.get("backend")
    if b is not None and st.get("mode") == "native":
        try:
            b.teardown()
        except Exception:
            pass
    st["backend"] = None
    from .. import dataset_empties
    if remove_objects:
        from ..io import ply_tiles
        ply_tiles.pool_clear()
        root = bpy.data.objects.get(st.get("root_obj") or "")
        if root is not None:                         # clipping objects outlive the root
            for o in [o for o in root.children
                      if "tile_url" not in o and not o.get("tile_bbox") and dataset_empties.PROP not in o
                      and ply_tiles.POOL_PROP not in o]:
                _unparent_clip_object(o)
        dataset_empties.save(bpy.context.scene, st)
        remove_tiles([(rec.holder, rec.data) for rec in st["tiles"].values()],
                     extra_objects=[root, *dataset_empties.empties(st)])
        st.pop("datasets", None)
        st["tiles"].clear()
        from .. import clip_nodes
        clip_nodes.forget_groups(st["key"])
        coll = bpy.data.collections.get(st.get("coll") or "")
        dataset_empties.drop_empty_collections(coll)
        if coll is not None and not coll.objects and not coll.children:
            bpy.data.collections.remove(coll)


class OGC3D_OT_MatchHeights(Operator):
    """Move the selected tileset up or down onto the terrain under it, once: its lowest heights are compared with the terrain's where they overlap, and its Empty moves by the median difference. In a tileset of tilesets each dataset with tiles shown moves by its own amount. On a terrain entry, every other tileset moves onto it. Any terrain, globe with terrain, Google or Bing 3D Tiles entry that streams is the terrain. Undo, or the Empty's location, brings it back"""
    bl_idname = "ogc3dtiles.match_heights"
    bl_label = "Match Height to Terrain"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .. import blend, height_match
        props = context.scene.ogc3dtiles
        if not 0 <= props.active_tileset < len(props.tilesets):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        on_terrain = it.use_blend or blend.is_background(it, _state["streams"].get(it.uid))
        try:
            moved = (height_match.match(props, _state["streams"], terrain=it) if on_terrain
                     else height_match.match(props, _state["streams"], datasets=[it]))
        except RuntimeError as e:
            self.report({"WARNING"}, str(e))
            return {"CANCELLED"}
        if not moved:
            self.report({"WARNING"}, "No tile of a dataset is shown: Start streaming and wait for the tiles")
            return {"CANCELLED"}
        _state["height_match"] = [(n, dz) for n, dz in moved]
        done = [(n, dz) for n, dz in moved if dz is not None]
        text = "; ".join(f"{n[:24]}: {dz:+.1f} m" for n, dz in done[:6])
        if len(done) > 6:
            text += f"; and {len(done) - 6} more (see the console)"
            print("[3DTiles] Match Height to Terrain:", "; ".join(f"{n}: {dz:+.2f} m" for n, dz in done))
        if len(done) < len(moved):
            text += f"{'; ' if text else ''}{len(moved) - len(done)} with no terrain under their tiles"
        self.report({"INFO"}, text)
        return {"FINISHED"}


class OGC3D_OT_ColorMatch(Operator):
    """Fill Gain and Gamma so this tileset's colors match the tileset chosen in Match to: both are sampled where they overlap, seen from above, at the level of detail shown. Both have to be streaming"""
    bl_idname = "ogc3dtiles.color_match"
    bl_label = "Match Colors"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .. import color_correct
        props = context.scene.ogc3dtiles
        if not 0 <= props.active_tileset < len(props.tilesets):
            return {"CANCELLED"}
        it = props.tilesets[props.active_tileset]
        try:
            n = color_correct.match(props, _state["streams"], it)
        except RuntimeError as e:
            self.report({"WARNING"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Matched over {n} ground cells: gain " + " ".join(f"{v:.2f}" for v in it.color_gain)
                    + ", gamma " + " ".join(f"{v:.2f}" for v in it.color_gamma))
        return {"FINISHED"}


class OGC3D_OT_ColorReset(Operator):
    """Gain, gamma, exposure, saturation and contrast back to no correction"""
    bl_idname = "ogc3dtiles.color_reset"
    bl_label = "Reset"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .. import color_correct
        props = context.scene.ogc3dtiles
        if 0 <= props.active_tileset < len(props.tilesets):
            color_correct.reset(props.tilesets[props.active_tileset])
        return {"FINISHED"}


class OGC3D_OT_ClearTiles(Operator):
    """Remove all loaded tile objects and their mesh data from scene"""
    bl_idname = "ogc3dtiles.clear_tiles"
    bl_label = "Clear All Tiles"
    # no UNDO: an undo step would snapshot every tile mesh and image, and
    # undoing would bring back tiles no stream owns any more
    bl_options = {"REGISTER"}

    def execute(self, context):
        if context.scene.ogc3dtiles.is_streaming:
            bpy.ops.ogc3dtiles.stop_stream()
        n = 0
        for st in list(_state["streams"].values()):
            n += len(st["tiles"])
            _teardown_stream(st, remove_objects=True)
        _state["streams"].clear()
        # anything left over from earlier sessions (saved .blend): the tile
        # objects, their meshes, materials and the images those use
        left = [o for o in bpy.data.objects
                if "tile_url" in o or o.get("tile_bbox") or o.get("ogc3dtiles_root")]
        data = []
        for o in left:
            if o.type == "MESH" and o.data is not None:
                data.append(o.data.name)
                for m in o.data.materials:
                    if m is None:
                        continue
                    data.append(m.name)
                    if m.node_tree is not None:
                        data += [nd.image.name for nd in m.node_tree.nodes
                                 if nd.type == "TEX_IMAGE" and nd.image is not None]
        from ..io import ply_tiles
        ply_tiles.pool_clear()
        n += remove_tiles([(o.name, []) for o in left] + [("", data)])
        ply_tiles.cleanup()
        context.scene.ogc3dtiles.tiles_loaded = 0
        _forget_tiles_data(context.scene)
        self.report({"INFO"}, f"Removed {n} tile objects")
        return {"FINISHED"}


class OGC3D_OT_ReloadTiles(Operator):
    """Clear the loaded tiles and start streaming again, so that every tile is loaded with the settings of now (Read feature metadata, for one). Tiles already on disk come from the cache"""
    bl_idname = "ogc3dtiles.reload_tiles"
    bl_label = "Reload Tiles"
    bl_options = {"REGISTER"}

    def execute(self, context):
        bpy.ops.ogc3dtiles.clear_tiles()
        return bpy.ops.ogc3dtiles.start_stream()


class OGC3D_OT_SaveLoadTimeline(Operator):
    """Write the load timeline recorded since the last Start (Preferences > Developer > Record Load Timeline) to a
    JSON file in your home folder, with a summary per stage. Tile URLs are written without their query string,
    so API keys and session tokens stay out of the file"""
    bl_idname = "ogc3dtiles.save_load_timeline"
    bl_label = "Save Load Timeline"

    filepath: bpy.props.StringProperty(name="File", default="", subtype="FILE_PATH")

    def execute(self, context):
        import os
        from ..tileset import timeline
        if not timeline.events():
            self.report({"WARNING"}, "No load timeline: tick Record Load Timeline, then Start")
            return {"CANCELLED"}
        path = self.filepath or os.path.join(os.path.expanduser("~"),
                                             time.strftime("ogc3d_load_timeline_%Y%m%d_%H%M%S.json"))
        timeline.dump(path)
        summ = timeline.summary()
        print("[3DTiles] load timeline summary:", json.dumps(summ, default=str)[:4000])
        pct = summ.get("time_to_pct_s", {})
        self.report({"INFO"}, f"Load timeline: {path} ({summ.get('events', 0)} events, 90 % of the tiles "
                              f"on screen after {pct.get(90, '?')} s)")
        return {"FINISHED"}


class OGC3D_OT_ClearCache(Operator):
    """Delete the on-disk GLB cache"""
    bl_idname = "ogc3dtiles.clear_cache"
    bl_label = "Clear Disk Cache"

    def execute(self, context):
        n = DiskCache(default_cache_dir(), enabled=False).clear()
        self.report({"INFO"}, f"Deleted {n} cached files")
        return {"FINISHED"}


# ── Modal operator ────────────────────────────────────────────────────────────

MODAL_RUNNING = [False]     # scripts/dev_watch.py waits for this before a reload


class OGC3D_OT_ModalStream(Operator):
    bl_idname = "ogc3dtiles.modal_stream"
    bl_label = "3D Tiles Modal Stream"
    INTERVAL = 0.05
    _timer = None
    _quiet_t = 0.0              # time.monotonic() of the last tick that changed or loaded anything, or of input
    _ui_sig = None
    _ui_t = 0.0

    def _retime(self, context, want) -> None:
        if self._timer is not None and abs(self._timer.time_step - want) > 1e-6:
            wm = context.window_manager
            wm.event_timer_remove(self._timer)
            self._timer = wm.event_timer_add(want, window=context.window)

    def modal(self, context, event):
        props = context.scene.ogc3dtiles
        if not props.is_streaming:
            self._finish(context)
            return {"FINISHED"}
        if event.type != "TIMER" and event.type not in ("NONE", "WINDOW_DEACTIVATE"):
            # input (navigation, a key, the mouse): the next ticks at the normal rate at once
            self._quiet_t = time.monotonic()
            if self._timer is not None and self._timer.time_step > self.INTERVAL + 1e-6:
                self._retime(context, self.INTERVAL)
            return {"PASS_THROUGH"}
        if event.type == "TIMER":
            try:
                changed = stream_tick(context)
            except Exception as e:                   # noqa: BLE001
                import traceback
                traceback.print_exc()
                props.status_text = f"tick error: {e}"
                changed = True
            now = time.monotonic()
            pending = _state.get("pending_total", 0) > 0
            if changed or pending or context.screen.is_animation_playing:
                self._quiet_t = now
            # the viewport redraws when tiles changed; the sidebar (every panel's Python draw, ~2 ms per redraw
            # measured) only when its numbers changed, at most every UI_REDRAW_S: tagging the whole area redrew it
            # on every tick that changed anything
            sig = (props.status_text, props.tiles_loaded, props.tiles_pending, _state.get("counts"),
                   _state.get("status"), round(_state.get("mem_factor", 1.0), 2))
            ui_due = sig != self._ui_sig and now - self._ui_t >= UI_REDRAW_S
            if ui_due:
                self._ui_sig, self._ui_t = sig, now
            for area in context.screen.areas:
                if area.type != "VIEW_3D":
                    continue
                for r in area.regions:
                    if (changed and r.type == "WINDOW") or (ui_due and r.type == "UI"):
                        r.tag_redraw()
            # tiles filling in: shorter ticks, each inside the frame's headroom (see "main-thread budget"); nothing
            # loading or changing for IDLE_AFTER_S: IDLE_INTERVAL (input brings the normal rate back at once)
            if pending:
                want = FAST_INTERVAL
            elif now - self._quiet_t > IDLE_AFTER_S:
                want = IDLE_INTERVAL
            else:
                want = self.INTERVAL
            self._retime(context, want)
        return {"PASS_THROUGH"}

    def invoke(self, context, event):
        props = context.scene.ogc3dtiles
        props.is_streaming = True
        props.status_text = "Streaming…"
        _state["status"] = None
        self._timer = context.window_manager.event_timer_add(self.INTERVAL, window=context.window)
        context.window_manager.modal_handler_add(self)
        MODAL_RUNNING[0] = True
        frame_timing(True)
        return {"RUNNING_MODAL"}

    def _finish(self, context):
        MODAL_RUNNING[0] = False
        frame_timing(False)
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None


def stream_tick(context) -> bool:
    """One streaming step for every stream. Module-level so it can be driven
    without a window (``blender -b``)."""
    scene = context.scene
    props = scene.ogc3dtiles
    now = time.monotonic()
    from .. import globe_nav, scene_georef
    if scene_georef.tick(scene, props, _state["streams"]) == "restart":
        _restart_streams()                           # new GeoScene keys move the origin
        return True
    globe_nav.sync_origin(scene)                     # an origin moved by a search or the fields: the Globe follows
    changed = _sync_streams(scene, props, now)
    _update_view(scene, props)
    loaded = pending = visible = 0
    tile_ms = 0.0
    n_native = 0
    # the frame's budget is shared by the native streams that load (_work_budget_ms divides it)
    _state["n_loading"] = max(1, sum(1 for s_ in _state["streams"].values()
                                     if s_.get("backend") is not None and s_.get("mode") == "native"
                                     and s_.get("pending", 0) > 0))
    parts = []
    for st in _state["streams"].values():
        if st.get("datasets"):
            from .. import dataset_empties
            dataset_empties.save(scene, st, now)       # the Empties the user moved, kept on the tileset's entry
        if st["backend"] is None:
            continue
        if st.get("paused"):
            parts.append(f"{st['name'][:14]} paused {len(st['tiles'])}")
            loaded += len(st["tiles"])
            continue
        if st["mode"] == "native":
            _tick_clip(scene, props, st, now)
            t_tn = time.perf_counter()
            changed |= _tick_native(scene, props, st, now)
            tile_ms += (time.perf_counter() - t_tn) * 1000.0
            n_native += 1
        else:
            changed |= _tick_python(scene, props, st, now)
        loaded += len(st["tiles"])
        pending += st.get("pending", 0)
        visible += len(st["render_keys"])
        parts.append(f"{st['name'][:14]} {len(st['render_keys'])}/{len(st['tiles'])}")
    if n_native:
        t_ev = time.perf_counter()
        _evaluate_streams(context)
        tile_ms += (time.perf_counter() - t_ev) * 1000.0
    if _state["streams"]:
        try:
            from .. import blend
            changed |= blend.tick(scene, props, _state["streams"], now)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] terrain blending: {e}")
        try:
            from .. import color_correct
            changed |= color_correct.tick(props, _state["streams"], now)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] color correction: {e}")
    moving = any(_moving(st, now) for st in _state["streams"].values() if st.get("backend") is not None)
    t_up = time.perf_counter()
    # a relations rebuild (pool batch, parking) waits for a tick whose tile work left room for it, at most
    # UPKEEP_WAIT_S: together they made the slowest frames while tiles fill
    full = tile_ms > 0.5 * REST_FRAME_MS and now - _state.get("upkeep_t", 0.0) < UPKEEP_WAIT_S
    if not full:
        _state["upkeep_t"] = now
    _pool_upkeep(now, pending, moving, full)
    _part(_state, "pool", t_up)
    t_up = time.perf_counter()
    _visibility_upkeep(now, pending, moving=moving, full=full)
    _part(_state, "upkeep", t_up)
    # kept in _state, not in scene properties: a scene property write tags the
    # scene for update and restarts the Cycles viewport render every tick
    _tick_cap(props, now, pending)
    _state["status"] = f"Visible {visible}  Loaded {loaded}  Queue {pending}  |  " + "  ".join(parts)
    mem = memory_status()
    if mem:
        _state["status"] += "  |  " + mem
    _state["counts"] = (loaded, pending)
    _state["pending_total"] = pending
    _state["last_tick_t"] = now
    if changed:
        _state["last_change_t"] = now
    _ftime["tick_end"] = time.perf_counter()
    return changed


def _restart_streams() -> None:
    """Stop and Start again, the scene origin having to move (as after a place pick)."""
    bpy.ops.ogc3dtiles.stop_stream()
    if bpy.app.background:
        bpy.ops.ogc3dtiles.start_stream()
    else:
        bpy.app.timers.register(lambda: _start_stream_in_view(), first_interval=0.3)


CAP_PERIOD_S = 0.5
CAP_STUCK_STEPS = 4


POOL_REST_S = 0.5           # at rest: a batch every this often until the pool is full
POOL_MOVING_S = 0.5         # while the view moves: a batch at most this often, and only when running low
POOL_MAX_BATCH = 64         # after misses (~0.3 ms per object made)
UPKEEP_WAIT_S = 0.5         # pool batches and parking skip ticks busy with tiles, at most this long
POOL_LEAD_S = 1.5           # the ready pool holds what the streams took in this long (_pool_target) ...
POOL_TARGET_MAX = 128       # ... up to this many per key


def _overlay_slots(root) -> list:
    """(uid, order) of the raster overlays (not clipping masks) of the stream whose root this is."""
    from ..overlays import is_clip_uid
    props = bpy.context.scene.ogc3dtiles
    order_for = _overlay_order_lookup(props)
    for st in _state["streams"].values():
        if st.get("root_obj") == root.name:
            return [(sp["uid"], order_for(sp["uid"])) for sp in (st.get("overlays") or [])
                    if not is_clip_uid(sp["uid"])]
    return []


def _pool_upkeep(now, pending, moving=False, full=False) -> None:
    """PLY tile objects made ahead (io.ply_tiles, "object pool"). A tile taken from the pool costs ~5 ms of
    evaluation, one built new ~17 ms in Solid and ~31 ms in Material Preview (relations rebuild, new
    material), so the pool is kept full: at rest a batch of POOL_BATCH every POOL_REST_S until POOL_TARGET,
    while the view moves a batch only when fewer than POOL_BATCH are left. Each batch is one rebuild. Tiles
    that found the pool empty (built new, a rebuild each tick they come) get a bigger batch at once: two
    objects per miss, up to POOL_MAX_BATCH."""
    from ..io import ply_tiles
    if not ply_tiles.pooling():
        return
    misses = ply_tiles.POOL_STATS["miss"] - _state.get("pool_miss_seen", 0)
    if not misses and (full or now - _state.get("pool_t", 0.0) < (POOL_MOVING_S if moving else POOL_REST_S)):
        return
    _state["pool_miss_seen"] = ply_tiles.POOL_STATS["miss"]
    target = _pool_target(now)
    batch = min(POOL_MAX_BATCH, ply_tiles.POOL_BATCH + 2 * max(0, misses))
    for root, coll, normals, unlit, weld, overlays, textured in ply_tiles.pool_wanted():
        key = ply_tiles.pool_key(root, coll, normals, unlit, weld, overlays, textured)
        have = ply_tiles.pool_size(key)
        if have < (target // 2 if moving and not misses else target):
            _state["pool_t"] = now
            want = min(target, have + batch)
            if ply_tiles.reserve_size(key):            # recycled tiles parked: back in, nothing made
                _rebuild_cause("pool_activate")
                if ply_tiles.pool_activate(key, want - have) >= want - have:
                    return
                have = ply_tiles.pool_size(key)
            _rebuild_cause("pool_fill")
            ply_tiles.pool_fill(bpy.context.scene, root, coll, normals, unlit, weld, n=want,
                                overlays=overlays, slots=_overlay_slots(root) if overlays else (),
                                textured=textured)
            return                                   # one batch per tick
    if not moving and not pending and not full:
        extra = ply_tiles.pool_trim()               # over POOL_CAP per key: deleted while nothing happens
        if extra:
            _rebuild_cause("pool_trim")
            ply_tiles.delete_pool_objects(extra)


def _pool_target(now) -> int:
    """Ready pool objects per key: what the streams took in the last POOL_LEAD_S (an average of the take rate),
    at least ply_tiles.POOL_TARGET, at most POOL_TARGET_MAX, so the pool grows ahead of churn at rest instead of
    missing (a new object, a relations rebuild, in the tick that needs it)."""
    from ..io import ply_tiles
    taken = ply_tiles.POOL_STATS["taken"]
    t0, n0 = _state.get("pool_rate_t", now), _state.get("pool_rate_n", taken)
    if now - t0 >= 1.0:
        rate = (taken - n0) / (now - t0)
        _state["pool_rate"] = max(rate, 0.8 * _state.get("pool_rate", 0.0))   # rises at once, falls slowly
        _state["pool_rate_t"], _state["pool_rate_n"] = now, taken
    elif "pool_rate_t" not in _state:
        _state["pool_rate_t"], _state["pool_rate_n"] = now, taken
    return int(min(POOL_TARGET_MAX, max(ply_tiles.POOL_TARGET, _state.get("pool_rate", 0.0) * POOL_LEAD_S)))


def _visibility_upkeep(now, pending, moving=False, full=False) -> None:
    """Tiles are hidden with the view-layer hide (io, "tile visibility"): every AUDIT_PERIOD_S, while the view
    rests, the hidden ones are hidden again where Alt+H or a new view layer showed them. The queued
    hide_render changes go in once the streams have settled (nothing loading, no change for
    io.RENDER_SETTLE_S, the view at rest): one relations rebuild per settle."""
    from .. import io as _io
    if not full:
        _park_upkeep(now, pending, moving)
    if moving:
        return
    if now - _state.get("vis_audit_t", 0.0) >= _io.AUDIT_PERIOD_S:
        _state["vis_audit_t"] = now
        hidden = [rec.holder for st in _state["streams"].values() if st.get("backend") is not None
                  for rec in st["tiles"].values() if not rec.visible]
        if _io.audit_hidden(hidden):
            _state["last_change_t"] = now
    if pending == 0 and _io.render_flush_due(now):
        _rebuild_cause("render_flush")
        _io.flush_render_visibility()


PARK_AFTER_S = 5.0          # hidden this long: out of the depsgraph (io.park_tile)
PARK_LOD_S = 1.0            # ... this long when replaced by its own ancestor or descendants (zooming)
PARK_CHURN_S = 1.0          # ... or this long while more tiles wait hidden in the depsgraph than are shown
PARK_PERIOD_S = 1.0         # a batch at most this often (one relations rebuild each)
PARK_MIN = 64               # while tiles load or the view moves, only batches at least this big


def _park_upkeep(now, pending, moving) -> None:
    """Tiles hidden for PARK_AFTER_S leave the depsgraph (io, "parked tiles"): every evaluation, even of one
    new tile, walks every object of the depsgraph, eye-hidden ones included (~6 us per textured tile object,
    measured on 5.3), so with cesium keeping many more tiles loaded than shown, each new tile cost more the
    longer one streamed. Under churn (zooming in through many levels: more tiles hidden and waiting in the
    depsgraph than shown) they leave after PARK_CHURN_S. Parking costs one relations rebuild per batch;
    showing a parked tile again costs one too, and a re-import of its PLY file. cesium-native streams only.
    A tile hidden because its own ancestor or descendants replaced it (a change of detail: zooming) leaves
    after PARK_LOD_S; one hidden for another reason (out of the view while orbiting, likely back soon, where a
    parked tile would cost a rebuild in each tick that brings one back) after PARK_AFTER_S."""
    if now - _state.get("park_t", 0.0) < PARK_PERIOD_S:
        return
    hidden, shown, lod = [], 0, set()
    for st in _state["streams"].values():
        if st.get("backend") is None or st["mode"] != "native":
            continue
        tiles = st["tiles"]
        n0 = len(hidden)
        for rec in tiles.values():
            if rec.visible:
                shown += 1
            elif not rec.parked:
                hidden.append(rec)
        if len(hidden) > n0:
            lod |= _lod_replaced(st)
    after = PARK_CHURN_S if len(hidden) > max(PARK_MIN, shown) else PARK_AFTER_S
    due = [rec for rec in hidden
           if now - rec.hidden_t >= (min(after, PARK_LOD_S) if rec.holder in lod else after)]
    if not due or (len(due) < PARK_MIN and (moving or pending)):
        return
    _state["park_t"] = now
    _rebuild_cause("park")
    from .. import io as _io
    for rec in due:
        _io.park_tile(rec.holder)
        rec.parked = True
    from ..tileset import timeline
    if timeline.on():
        timeline.add("park", "", (len(due),))


def _lod_replaced(st) -> set:
    """Holders of the stream's hidden tiles that an ancestor or descendants on screen replace
    (backend.ancestor_keys): what a change of detail hid, not the view."""
    anc = getattr(st.get("backend"), "ancestor_keys", None)
    if anc is None:
        return set()
    tiles = st["tiles"]
    shown = {k for k, rec in tiles.items() if rec.visible}
    up = set()                                   # ancestors of shown tiles
    for k in shown:
        up.update(anc(k))
    return {rec.holder for k, rec in tiles.items()
            if not rec.visible and not rec.parked and (k in up or any(a in shown for a in anc(k)))}


def _elements(holder_name) -> int:
    holder = bpy.data.objects.get(holder_name)
    total = 0
    from ..io import tile_family
    from ..io.ply_tiles import is_ply, vertex_count
    for obj in (tile_family(holder) if holder is not None else ()):
        data = obj.data
        if obj.type == "MESH":
            total += vertex_count(obj) if is_ply(obj) else len(data.vertices)
        elif obj.type == "POINTCLOUD":
            total += len(data.points)
    return total


def _tick_cap(props, now, pending) -> None:
    """The two caps that coarsen every stream (their SSE multipliers multiply into ``cap_factor``): Max points
    / vertices (_tick_elements_cap) and the memory cap (_tick_memory_cap)."""
    f_el = _tick_elements_cap(props, now, pending)
    f_mem = _tick_memory_cap(now, pending)
    new = f_el * f_mem
    if abs(new - _state.get("cap_factor", 1.0)) > 1e-9:
        _state["cap_factor"] = new
        for st in _state["streams"].values():
            _push_sse(st, st["max_sse"])


MEM_PERIOD_S = 0.25         # memory cap: a check (and at most one step of the multiplier) this often
GPU_BYTES_PER_VERTEX = 400  # memory cap where the GPU's memory is not in the process's figure: per vertex shown
GPU_BYTES_PER_TEXTURE = 0.35 * 1048576   # ... plus per textured tile (a 256 px image and its mipmaps)


def _gpu_estimate_mb() -> float:
    """What the tiles in the depsgraph hold on the GPU (measured ~2 MB for a 3,600-vertex, 256 px tile)."""
    total = 0.0
    for st in _state["streams"].values():
        for rec in st["tiles"].values():
            if rec.parked:
                continue
            if rec.count < 0:
                rec.count = _elements(rec.holder)
            total += rec.count * GPU_BYTES_PER_VERTEX + GPU_BYTES_PER_TEXTURE
    return total / 1048576.0


def _tick_memory_cap(now, pending) -> float:
    """Memory cap (addon preferences "Memory Cap" and "Memory Budget"): while Blender uses more than the budget
    (tileset.memory: the process's memory, plus an estimate of the tiles' GPU memory where that is not in it),
    every stream's SSE grows by memory.STEP per MEM_PERIOD_S; once under memory.RELAX_BELOW of it with nothing
    loading, it comes back. Returns the multiplier."""
    from ..io import addon_pref
    from ..tileset import memory
    f = _state.get("mem_factor", 1.0)
    if not addon_pref("memory_cap", True):
        _state["mem_factor"] = 1.0
        _state.pop("mem_used", None)
        return 1.0
    if now - _state.get("mem_t", 0.0) < MEM_PERIOD_S:
        return f
    _state["mem_t"] = now
    budget = memory.budget_mb(float(addon_pref("memory_budget_gb", 0.0)))
    used = memory.used_mb()
    if used is None or not budget:
        return f
    if not memory.gpu_counted():
        used += _gpu_estimate_mb()
    _state["mem_used"], _state["mem_budget"] = used, budget
    new = memory.mem_factor(f, used, budget, settled=pending == 0)
    if new > f:                  # raising it does not free anything (memory not given back): hold
        stuck = _state.get("mem_stuck", 0) + 1 if used >= _state.get("mem_raised_at", 0.0) else 0
        _state["mem_stuck"], _state["mem_raised_at"] = stuck, used
        if stuck >= MEM_STUCK_STEPS:
            new = f
    else:
        _state["mem_stuck"] = 0
    _state["mem_factor"] = new
    return new


MEM_STUCK_STEPS = 12        # memory cap: this many steps up without the memory going down: no further steps


def memory_status() -> str:
    """For the status line while the memory cap coarsens the view, else ""."""
    f = _state.get("mem_factor", 1.0)
    if f <= 1.0 or "mem_used" not in _state:
        return ""
    return (f"Memory cap: detail ÷{f:.2f} ({_state['mem_used'] / 1024:.1f} of "
            f"{_state['mem_budget'] / 1024:.1f} GB)")


def _tick_elements_cap(props, now, pending) -> float:
    """Max points / vertices: coarsen every stream while the visible tiles hold
    more than the cap, give detail back once the view is loaded and under it. Returns the multiplier."""
    cap = float(getattr(props, "max_elements_m", 0.0)) * 1e6
    factor = _state.get("elem_factor", 1.0)
    if cap <= 0 and factor == 1.0:
        return factor
    if now - _state.get("cap_t", 0.0) < CAP_PERIOD_S:
        return factor
    _state["cap_t"] = now
    total = 0
    for st in _state["streams"].values():
        for rec in st["tiles"].values():
            if rec.visible:
                if rec.count < 0:
                    rec.count = _elements(rec.holder)
                total += rec.count
    _state["cap_total"] = total
    new = cap_factor(factor, total, cap, settled=pending == 0)
    if new > factor:            # several coarser steps changed nothing: the coarsest tiles are over the cap
        stuck = _state.get("cap_stuck", 0) + 1 if total == _state.get("cap_raised_at") else 0
        _state["cap_stuck"], _state["cap_raised_at"] = stuck, total
        if stuck >= CAP_STUCK_STEPS:
            new = factor
    else:
        _state.pop("cap_raised_at", None)
    _state["elem_factor"] = new
    return new


def _python_backend_in_use(context) -> bool:
    """The pure Python traversal is chosen, or is what runs (no cesium-native)."""
    choice = getattr(_get_prefs(context), "traversal_backend", "AUTO") or "AUTO"
    if choice == "PYTHON" or (choice == "AUTO" and not _cesium_status[0]):
        return True
    return any(st["backend"] is not None and st["mode"] != "native" for st in _state["streams"].values())


def _sync_streams(scene, props, now) -> bool:
    """Reconcile the tileset list with the running streams: start entries
    that were added or ticked while streaming, pause unticked ones, tear
    down removed ones."""
    changed = False
    by_key = {}
    for item in props.tilesets:
        by_key[_item_key(item)] = item
    for key in list(_state["streams"].keys()):
        if key not in by_key:
            st = _state["streams"].pop(key)
            _teardown_stream(st, remove_objects=True)
            changed = True
    for key, item in by_key.items():
        st = _state["streams"].get(key)
        want = bool(item.enabled and item.url.strip())
        if st is None:
            if not want:
                continue
            last_fail = _state["start_failed"].get(key)
            if last_fail is not None and now - last_fail < START_RETRY_S:
                continue
            st = _start_item(scene, props, item)
            changed = True
        elif st["backend"] is None:
            # failed earlier: retry when the entry changed or after a delay
            if want and (st["url"] != item_url(item)
                         or now - _state["start_failed"].get(key, 0) > START_RETRY_S):
                _state["streams"].pop(key, None)
                st = _start_item(scene, props, item)
                changed = True
            continue
        if st["url"] != item_url(item):
            _state["streams"].pop(key, None)
            _teardown_stream(st, remove_objects=True)
            if want:
                _start_item(scene, props, item)
            changed = True
            continue
        paused = not item.enabled or _stream_hidden(st)     # unticked, or its eye closed: nothing loads or refines
        if paused != bool(st.get("paused")):
            st["paused"] = paused
            if paused and st.get("download_mgr"):
                st["download_mgr"].cancel_all()
            st["last_sig"] = None
            changed = True
    return changed


def _update_view(scene, props):
    """View-dependent point display, refreshed from the 3D viewport (and from
    the scene camera when rendering, see io._render_pre):
    Screen pixels → eye proxy Empty + per-pixel scale (per-point distance);
    Adaptive → metre bounds from the pixel bounds at the view-pivot distance;
    Disc splats → towards-eye direction for normal-less points."""
    from ..camera import viewport_focus
    from ..io import update_view_proxy, update_adaptive, update_view_dir
    if props.clip_materials:
        from .. import materials as _materials
        _materials.update_clip_planes()
    mode = props.point_radius_mode
    discs = props.point_display == "DISCS"
    if mode not in ("SCREEN", "ADAPTIVE") and not discs:
        return
    vf = viewport_focus()
    if vf is None:
        return
    if mode == "SCREEN":
        update_view_proxy(scene, vf.eye, vf.p11, vf.height, vf.persp)
    elif mode == "ADAPTIVE":
        update_adaptive(scene, vf.dist, vf.p11, vf.height)
    if discs:
        update_view_dir(vf.dir)


NAV_SETTLE_S = 0.3          # the view counts as moving this long after its last change


def _navigating(st, now) -> bool:
    """True while the stream's view changes (and NAV_SETTLE_S after)."""
    view = _view_for(st)
    sig = view.signature if view is not None else None
    if sig != st.get("nav_sig"):
        st["nav_sig"] = sig
        st["nav_t"] = now
    return now - st.get("nav_t", 0.0) < NAV_SETTLE_S


# ── main-thread budget ───────────────────────────────────────────────────────
# Tile work (builds, and the depsgraph evaluation of the new tiles, done in the tick so the next redraw does
# not pay it) gets the frame's headroom: the frame target minus the measured 3D view draw time, at least
# MIN_BUDGET_MS, at most the Imports / tick budget. Builds stop when the build time plus the evaluation time
# predicted from the last ticks reaches it. While the view moves (and NAV_SETTLE_S after) the target is
# FRAME_TARGET_MS (60 fps) and "Build ms while navigating" (> 0) caps the budget further, as upstream.
# At rest the target is REST_FRAME_MS (a 30 fps floor while tiles fill, a fixed main-thread slice as in Cesium
# for Unreal): an evaluation costs about the same whatever it holds (every object of the depsgraph is walked,
# ~6 us each, measured on 5.3), so fewer, bigger ones fill the view sooner. For the same reason, at rest the
# ready tiles are left to gather (ACCUM_TILES, at most ACCUM_MAX_S) before cesium-native's update builds them,
# and parked tiles come back UNPARK_MS apiece within the budget, by families (see _apply_visibility).
FRAME_TARGET_MS = 16.7
REST_FRAME_MS = 33.3        # at rest, while tiles fill: tick + draw at most this (30 fps)
MIN_BUDGET_MS = 2.0
ACCUM_TILES = 24            # at rest: build when this many tiles are ready ...
ACCUM_MAX_S = 0.1           # ... or the last update is this old
BACKPRESSURE_QUEUE = 32     # main-thread queue above which loads in flight shrink in proportion (_loads_allowed)
BACKPRESSURE_EMA = 0.2      # smoothing of that queue per tick
UNPARK_MS = 0.4             # evaluation of one more parked tile shown again (its re-import, its visibility;
                            # measured on 5.3)
UNPARK_MIN = 64             # parked tiles shown again per tick at least: every tick that shows one rebuilds
                            # the depsgraph relations (~17 us per object), so slices are not made thinner
UNPARK_MOVING_S = 0.25      # while the view moves: parked tiles come back at most this often (each time one
                            # relations rebuild, ~40 ms with 1000 tiles, instead of one in every tick)
FAST_INTERVAL = 0.02        # modal timer while tiles fill in at rest
IDLE_INTERVAL = 0.25        # ... when nothing has loaded, changed or been input for IDLE_AFTER_S
IDLE_AFTER_S = 2.0
UI_REDRAW_S = 0.25          # the sidebar's numbers redrawn at most this often
SELECT_SHARE = 0.25         # while tiles load: cesium-native's update at most this share of the time
_ftime = {"draw_ema": None, "t_pre": 0.0, "handles": None, "tick_end": 0.0, "t_post": 0.0}


def _draw_pre():
    _ftime["t_pre"] = time.perf_counter()


def _draw_post():
    from ..tileset import timeline
    timeline.frame()
    t = _ftime["t_pre"]
    if t:
        now = time.perf_counter()
        d = (now - t) * 1000.0
        e = _ftime["draw_ema"]
        _ftime["draw_ema"] = d if e is None else 0.8 * e + 0.2 * d
        _ftime["t_pre"] = 0.0
        if timeline.on():
            # (the view's draw ms, ms from the end of the streaming tick to the start of the draw: the rest of
            # the depsgraph update, the draw caches of new and newly shown tiles, other handlers) or -1 when no
            # tick ran since the last draw
            te = _ftime["tick_end"]
            gap = (t - te) * 1000.0 if te > _ftime["t_post"] else -1.0
            timeline.add("draw", "", (round(d, 3), round(gap, 3)))
        _ftime["t_post"] = now


def frame_timing(on: bool) -> None:
    """3D view draw time (the start of the view's drawing to the end of its overlays), for the budget."""
    if on and _ftime["handles"] is None and not bpy.app.background:
        S = bpy.types.SpaceView3D
        _ftime["handles"] = (S.draw_handler_add(_draw_pre, (), "WINDOW", "PRE_VIEW"),
                             S.draw_handler_add(_draw_post, (), "WINDOW", "POST_PIXEL"))
    elif not on and _ftime["handles"] is not None:
        for h in _ftime["handles"]:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(h, "WINDOW")
            except Exception:                    # noqa: BLE001
                pass
        _ftime["handles"] = None
        _ftime["draw_ema"] = None


def _moving(st, now) -> bool:
    """The stream's view is being navigated (never in the background: no one navigates there)."""
    return not bpy.app.background and _navigating(st, now)


def _work_budget_ms(props, moving: bool) -> float:
    """Main-thread ms for tile work this tick: the frame's headroom, a 60 fps frame while the view moves, a
    30 fps one at rest (see "main-thread budget")."""
    full = max(4.0, 12.0 * props.imports_per_tick)
    draw = _ftime["draw_ema"]
    target = FRAME_TARGET_MS if moving else REST_FRAME_MS
    head = full if (bpy.app.background or draw is None) else min(full, max(MIN_BUDGET_MS, target - draw))
    head = max(MIN_BUDGET_MS, head / _state.get("n_loading", 1))      # shared by the streams that load
    nav = float(getattr(props, "nav_build_ms", 0.0))
    return min(head, nav) if moving and nav > 0 else head


def _part(st, name, t0, seconds=None) -> None:
    """Main-thread time of one part of the tick, summed per stream (``st["tick_parts"]``, for profiling)."""
    parts = st.setdefault("tick_parts", {})
    parts[name] = parts.get(name, 0.0) + (seconds if seconds is not None else time.perf_counter() - t0)


def _build_share(st) -> float:
    """Of a tick's tile work, the part the builds may take: the rest is the evaluation of what they made
    (all of it in the background: no redraw to keep smooth there)."""
    return 1.0 if bpy.app.background else st.get("build_share", 0.6)


def _evaluate_streams(context) -> None:
    """One depsgraph evaluation for the new tiles of every native stream of this tick (an evaluation costs about
    the same whatever it holds), each stream's build share set from its part of it."""
    sts = [st for st in _state["streams"].values() if st.get("eval_pending") is not None]
    if not sts:
        return
    if len(sts) == 1:
        st = sts[0]
        built, build_ms = st.pop("eval_pending")
        t_ev = time.perf_counter()
        _evaluate_new(context, st, built, build_ms)
        _part(st, "evaluate", t_ev)
        return
    pend = [(st, *st.pop("eval_pending"), st.pop("built_keys", []), st.pop("unparked_keys", [])) for st in sts]
    n = sum(b + len(u) for _st, b, _ms, _k, u in pend)
    if not n or bpy.app.background:
        return
    t0 = time.perf_counter()
    try:
        dg = context.evaluated_depsgraph_get()
    except Exception:                            # noqa: BLE001
        return
    eval_ms = (time.perf_counter() - t0) * 1000.0
    from ..tileset import timeline
    for st, built, build_ms, keys, unparked in pend:
        part = eval_ms * (built + len(unparked)) / n
        _part(st, "evaluate", 0.0, part / 1000.0)
        if timeline.on() and (built or unparked):
            timeline.add("eval", "", (part / 1000.0, [timeline.redact(k) for k in keys],
                                      _eval_breakdown(dg, st, keys, unparked)))
        if built:
            share = build_ms / max(build_ms + part, 1e-3)
            st["build_share"] = min(0.95, max(0.1, 0.7 * _build_share(st) + 0.3 * share))


def _evaluate_new(context, st, built: int, build_ms: float) -> None:
    """The new tiles evaluated now (PLY import, modifiers), inside the tick's budget instead of the next
    redraw; the measured split between building and evaluating sets the next ticks' build share."""
    keys = st.pop("built_keys", [])
    unparked = st.pop("unparked_keys", [])
    if not (built or unparked) or bpy.app.background:
        return
    t0 = time.perf_counter()
    try:
        dg = context.evaluated_depsgraph_get()
    except Exception:                            # noqa: BLE001
        return
    eval_ms = (time.perf_counter() - t0) * 1000.0
    from ..tileset import timeline
    if timeline.on():
        timeline.add("eval", "", (eval_ms / 1000.0, [timeline.redact(k) for k in keys],
                                  _eval_breakdown(dg, st, keys, unparked)))
    if built:
        share = build_ms / max(build_ms + eval_ms, 1e-3)
        st["build_share"] = min(0.95, max(0.1, 0.7 * _build_share(st) + 0.3 * share))


# What made relations rebuilds since the last evaluation (load timeline): counted where they are caused.
_rebuilds = {}


def _rebuild_cause(name, n=1) -> None:
    _rebuilds[name] = _rebuilds.get(name, 0) + n


def _eval_breakdown(dg, st, keys, unparked) -> dict:
    """For the load timeline, after an evaluation: the modifiers' own times on the tiles built (and shown again
    from parked) this tick, their size, what the depsgraph held, and what rebuilt its relations since the last
    one. The rest of the evaluation (eval minus the modifiers) is the depsgraph's own cost."""
    from ..io import ply_tiles
    mods = {"ply": 0.0, "normals": 0.0, "other": 0.0}
    n_v = n_f = n = 0
    objs = bpy.data.objects
    tiles = st["tiles"]
    for k in (*keys, *unparked):
        rec = tiles.get(k)
        o = objs.get(rec.holder) if rec is not None else None
        if o is None:
            continue
        n += 1
        try:
            ev = o.evaluated_get(dg)
            for m in ev.modifiers:
                kind = ("ply" if m.name == ply_tiles.PLY_MOD else
                        "normals" if m.name == ply_tiles.NORMALS_MOD else "other")
                mods[kind] += m.execution_time
            if ply_tiles.COUNT_PROP in o:
                cv, cf = o[ply_tiles.COUNT_PROP]
            elif o.type == "MESH":
                cv, cf = len(o.data.vertices), len(o.data.polygons)
            else:
                cv = cf = 0
            n_v += int(cv)
            n_f += int(cf)
        except (ReferenceError, RuntimeError, ValueError):
            pass
    vis = parked = hid = 0
    for rec in tiles.values():
        if rec.visible:
            vis += 1
        elif rec.parked:
            parked += 1
        else:
            hid += 1
    merged_tiles, merged_objs = len(st.get("merged_of", ())), len(st.get("merged", ()))
    out = {"mods": {k: round(v, 6) for k, v in mods.items()}, "n": n, "unparked": len(unparked),
           "verts": n_v, "faces": n_f,
           "objs": {"visible": vis - merged_tiles + merged_objs, "hidden": hid, "parked": parked + merged_tiles,
                    "pool": ply_tiles.pool_size(), "merged_tiles": merged_tiles, "merged_objs": merged_objs},
           "rebuilds": dict(_rebuilds)}
    miss = ply_tiles.POOL_STATS["miss"] - _state.get("eval_miss_seen", 0)
    _state["eval_miss_seen"] = ply_tiles.POOL_STATS["miss"]
    if miss:
        out["rebuilds"]["pool_miss"] = miss
    _rebuilds.clear()
    return out


def _view_for(st):
    cam = _state["camera_adapter"]
    return cam.get_view_state(bpy.data.objects.get(st["root_obj"] or ""), frame=st.get("frame"))


def _dpi_scale(view) -> float:
    """Display density of the 3D viewport (Preferences > Interface: Resolution Scale, and 2 on a Retina
    display): the viewport view is selected for its size divided by it, as CesiumJS divides the SSE by the
    pixel ratio and Cesium for Unreal scales it by DPI (preference "Scale Detail by Display Density"). 1.0 for
    camera views (render resolution)."""
    from ..io import addon_pref
    try:
        sig = view.signature
        if not (sig and isinstance(sig[-1], tuple) and sig[-1] and sig[-1][0] == "VIEW"):
            return 1.0
        if not addon_pref("scale_lod_by_dpi", True):
            return 1.0
        return max(1.0, float(bpy.context.preferences.system.pixel_size))
    except Exception:                            # noqa: BLE001
        return 1.0


def _in_flight(stats, queued) -> int:
    """Tile loads under way (requested, decoding) besides the queues: cesium-native's queues only hold loads
    not started yet, so with many loads allowed they are often empty while tiles are still coming. From its
    load progress, loaded / (loaded + loading + queued) in %."""
    p = float(stats.get("progress", 100.0) or 0.0)
    if p >= 100.0:
        return 0
    loaded = int(stats.get("loaded", 0))
    if p <= 0.0:
        return 1
    return max(1, int(round(loaded * (100.0 / p - 1.0))) - queued)


def _loads_allowed(st, backend) -> int:
    """Backpressure: tile loads in flight allowed now. When cesium-native's main-thread queue holds more than
    BACKPRESSURE_QUEUE tiles the loads shrink in proportion (down to a quarter of Concurrent Requests): loads
    far ahead of the main thread were mostly freed before they were built, or built for a view already gone
    (Mac capture: 39 % of the loads never reached the main thread, 42 % were reloads). The queue is smoothed
    (BACKPRESSURE_EMA) so one long update does not starve the network."""
    full = int(getattr(backend, "_max_loads", 0) or 0)
    q = float(st.get("stats", {}).get("main_queue", 0))
    ema = st["bp_queue"] = q if "bp_queue" not in st else (1 - BACKPRESSURE_EMA) * st["bp_queue"] + BACKPRESSURE_EMA * q
    if full <= 0 or ema <= BACKPRESSURE_QUEUE:
        return full
    return max(max(1, full // 4), int(full * BACKPRESSURE_QUEUE / ema))


def _ready_to_batch(st, backend, now) -> bool:
    """At rest, while tiles load: whether cesium-native's update (which builds the ready tiles) should run
    now, or the ready tiles gather a little longer so that one evaluation takes many (see "main-thread
    budget"). Always when nothing more is coming from the workers."""
    est = getattr(backend, "ready_estimate", None)
    if est is None:
        return True
    if int(st.get("stats", {}).get("worker_queue", 0)) == 0:
        return True
    return est() >= ACCUM_TILES or now - st["last_sel_t"] >= ACCUM_MAX_S


def _unpark_quota(budget_ms, st=None, now=0.0, moving=False) -> int:
    """Parked tiles to show again this tick (each re-imports its PLY file and joins the depsgraph, all of
    them one relations rebuild): the budget over UNPARK_MS, at least UNPARK_MIN; none while the view moves
    and the last ones came back less than UNPARK_MOVING_S ago."""
    if moving and st is not None and now - st.get("unpark_t", 0.0) < UNPARK_MOVING_S:
        return 0
    return max(UNPARK_MIN, int(budget_ms / UNPARK_MS))


def _deferred_families(st, render_keys, quota) -> set:
    """When more parked tiles are to be shown than ``quota``: the changes (tiles to show and to hide) left for
    the next ticks, by families: a tile, the ancestors and descendants (backend.ancestor_keys) that change with
    it go in together, so the slices leave no hole (a parent hidden before its children are back) and no
    overlap (a parent back before its children are hidden). Families without parked tiles always go in."""
    tiles = st["tiles"]
    shows = [k for k, rec in tiles.items() if k in render_keys and not rec.visible]
    if sum(1 for k in shows if tiles[k].parked) <= quota:
        return set()
    hides = [k for k, rec in tiles.items() if k not in render_keys and rec.visible]
    changing = set(shows) | set(hides)
    anc = getattr(st.get("backend"), "ancestor_keys", None)
    root = {k: k for k in changing}

    def find(k):
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k
    for k in (changing if anc is not None else ()):
        for a in anc(k):
            if a in changing:
                ra, rk = find(a), find(k)
                if ra != rk:
                    root[rk] = ra
    fams = {}
    for k in shows + hides:                      # shows first: their order is the build order
        fams.setdefault(find(k), []).append(k)
    left, deferred, took = quota, set(), False
    hide_only = []
    for members in fams.values():
        if not any(k in render_keys for k in members):
            hide_only.append(members)
            continue
        cost = sum(1 for k in members if k in render_keys and tiles[k].parked)
        if cost == 0 or cost <= left or (not took and quota > 0):
            left -= cost
            took = took or cost > 0
        else:
            deferred.update(members)
    if deferred:
        # tiles to hide with no known relative among those shown: what replaces them may be among the
        # deferred ones (through a tile never loaded here), so they stay until the last slice (no hole)
        for members in hide_only:
            deferred.update(members)
    return deferred


def _apply_visibility(st, render_keys, keep_ids, now, unpark_quota=None) -> bool:
    """Show and hide the tiles as cesium-native's selection asks; with ``unpark_quota``, parked tiles come
    back at most that many per call (_deferred_families), the rest on the next ticks (st["vis_deferred"])."""
    from ..tileset import timeline
    changed = False
    deferred = _deferred_families(st, render_keys, unpark_quota) if unpark_quota is not None else set()
    st["vis_deferred"] = sum(1 for k in deferred if k in render_keys)
    if st.get("merged_of"):                      # Merge Settled Tiles: a merged tile about to change splits first
        from ..io import merge_tiles
        merge_tiles.split_keys(st, [k for k, rec in st["tiles"].items()
                                    if (k in render_keys) != rec.visible and k not in deferred])
    for k, rec in st["tiles"].items():
        vis = k in render_keys
        if vis or (rec.tile is not None and id(rec.tile) in keep_ids):
            rec.last_wanted = now
        if vis != rec.visible and k not in deferred:
            set_tile_visible(rec.holder, vis)       # a parked tile shown goes back into the depsgraph
            if vis and rec.parked:
                st.setdefault("unparked_keys", []).append(k)
                st["unpark_t"] = now
                _rebuild_cause("unpark")
            rec.visible = vis
            rec.hidden_t = now
            rec.parked = False
            changed = True
            st.setdefault("vis_changed", set()).add(k)
            if timeline.on():
                timeline.shown(k) if vis else timeline.add("hidden", k)
    st["render_keys"] = render_keys
    return changed


def _octree_links(st, backend) -> None:
    """Adaptive point size: take the parent links the backend found since the last tick."""
    links = backend.pop_links() if hasattr(backend, "pop_links") else ()
    if not links:
        return
    from ..tileset import octree_mask
    masks = st.get("octree")
    if masks is None:
        masks = st["octree"] = octree_mask.Masks()
    boxes = backend.tile_boxes
    for key, parent in links:
        if key in boxes and parent in boxes and \
                masks.link(key, parent, octree_mask.octant_bits(boxes[parent], boxes[key])):
            st.setdefault("vis_changed", set()).add(key)


def _octree_update(st) -> None:
    """Adaptive point size: one integer per tile, rewritten only for the ancestors of the tiles that appeared
    or disappeared since the last call."""
    changed, masks = st.get("vis_changed"), st.get("octree")
    if not changed:
        return
    if masks is not None:
        tiles = st["tiles"]
        out = masks.update(changed, {k for k, rec in tiles.items() if rec.visible})
        if out:
            from ..io import set_octree_masks
            set_octree_masks({tiles[k].holder: m for k, m in out.items() if k in tiles})
    changed.clear()


def _evict(st, props, now) -> bool:
    if now - st["last_evict_t"] < EVICT_PERIOD_S:
        return False
    st["last_evict_t"] = now
    tiles = st["tiles"]
    over = len(tiles) - props.max_loaded_tiles
    if over <= 0:
        return False
    merged = st.get("merged_of", ())
    victims = sorted((rec.last_wanted, k) for k, rec in tiles.items()
                     if not rec.visible and now - rec.last_wanted > EVICT_GRACE_S and k not in merged)
    batch = []
    for _t, k in victims[:over]:
        rec = tiles.pop(k)
        batch.append((rec.holder, rec.data))
        if rec.tile is not None:
            rec.tile.state = TileState.UNLOADED
    remove_tiles(batch)
    _rebuild_cause("remove", len(batch))
    return bool(batch)


def _root_and_coll(scene, st):
    root = bpy.data.objects.get(st["root_obj"] or "")
    if root is None:
        sub = _coll_name(st["name"])
        root = ensure_root_empty(scene, _root_name(st["name"]), sub)
        st["root_obj"] = root.name
    coll = bpy.data.collections.get(st["coll"] or "") or ensure_collection(scene, _coll_name(st["name"]))
    return root, coll


# ---------------------------------------------------------- python
def _tick_python(scene, props, st, now) -> bool:
    if not _state["origin_set"]:
        return False
    backend, dm, tiles = st["backend"], st["download_mgr"], st["tiles"]
    changed = False

    # 1. results from workers
    for res in dm.tick():
        tile = res.tile
        key = _tile_key(tile)
        if res.error:
            tile.state = TileState.FAILED
            st["failed_at"][key] = now
            print(f"[3DTiles] {res.error}: {res.url}")
            changed = True
            continue
        if res.kind == "json":
            try:
                data = json.loads(res.raw_json.decode("utf-8"))
                n = graft_external(tile, data, res.url)
                tile.state = TileState.UNLOADED
                print(f"[3DTiles] grafted {n} children from {res.url}")
            except Exception as e:               # noqa: BLE001
                tile.state = TileState.FAILED
                print(f"[3DTiles] external tileset parse failed {res.url}: {e}")
            changed = True
            continue
        st["ready"].append((tile, res.parts, res.payloads))
        changed = True

    # 2. budgeted imports: the frame's headroom (see "main-thread budget"), capped by Build ms while
    #    navigating while the view moves; always one at least
    budget = _work_budget_ms(props, _moving(st, now))
    imported = 0
    enu = _enu_from_ecef(props, st)
    root_obj, coll = _root_and_coll(scene, st)
    build_limit = budget * _build_share(st)
    t_builds = time.perf_counter()
    while st["ready"] and (imported == 0 or (time.perf_counter() - t_builds) * 1000.0 < build_limit):
        tile, parts, payloads = st["ready"].pop(0)
        key = _tile_key(tile)
        holders, data = [], []
        t_imp = time.perf_counter()
        for i, part in enumerate(parts):
            m = tile_world_matrix(tile.transform, part.get("rtc"), enu)
            payload = payloads[i] if i < len(payloads) else None
            if payload is not None:
                r = build_tile_from_payload(payload, key, scene, root_obj, m, hidden=True, coll=coll)
            else:
                r = import_glb_file(part["path"], key, scene, root_obj, m, hidden=True, coll=coll)
            if r:
                holders.append(r[0])
                data.extend(r[1])
        st["import_s"] = st.get("import_s", 0.0) + (time.perf_counter() - t_imp)
        st["import_n"] = st.get("import_n", 0) + 1
        if holders:
            for i, h in enumerate(holders):
                tiles[key if i == 0 else f"{key}#{i}"] = _Rec(h, data if i == 0 else [], tile)
            tile.state = TileState.LOADED
        else:
            tile.state = TileState.FAILED
            st["failed_at"][key] = now
        imported += 1
        changed = True
    _evaluate_new(bpy.context, st, imported, (time.perf_counter() - t_builds) * 1000.0)

    # 3. selection
    view = _view_for(st)
    need = view is not None and (
        view.signature != st["last_sig"] or changed or now - st["last_sel_t"] > SELECTION_MAX_AGE_S)
    if need:
        def is_ready(t: Tile) -> bool:
            if t.is_external_tileset:
                return t.grafted
            return t.state == TileState.LOADED

        load, render, _unload = backend.select(view, is_ready)
        render_keys = set()
        for t in render:
            k = _tile_key(t)
            render_keys.add(k)
            i = 1
            while f"{k}#{i}" in tiles:
                render_keys.add(f"{k}#{i}")
                i += 1
        sel = backend.last_selection()
        changed |= _apply_visibility(st, render_keys, sel.keep if sel else set(), now)
        st["last_sig"] = view.signature
        st["last_sel_t"] = now

        # 4. submit loads in priority order
        for t in load:
            if dm.inflight >= dm.max_concurrent:
                break
            if t.state == TileState.FAILED:
                if now - st["failed_at"].get(_tile_key(t), 0) > RETRY_AFTER_S:
                    t.state = TileState.UNLOADED
                else:
                    continue
            dm.enqueue(t)

    # 5. eviction
    changed |= _evict(st, props, now)
    st["pending"] = dm.inflight + len(st["ready"])
    return changed


def _write_tex(st, items) -> int:
    """Pixel payloads (tileset.tex_lod) into the tiles' pooled images: [(tile key, payload)]."""
    from ..io import write_pixels
    n = 0
    lod = getattr(st.get("backend"), "tex_lod", {})
    for key, ip in items:
        rec = st["tiles"].get(key)
        o = bpy.data.objects.get(rec.holder) if rec is not None else None
        try:
            mat = o.data.materials[0] if o is not None and o.data is not None else None
            tex = next((nd for nd in mat.node_tree.nodes if nd.type == "TEX_IMAGE"), None) if mat else None
        except (AttributeError, IndexError, TypeError):
            tex = None
        if tex is None or tex.image is None or not write_pixels(tex.image, ip):
            continue
        n += 1
        ent = lod.get(key)
        if ent is not None:
            if ip["w"] >= ent[1]:
                lod.pop(key, None)
            else:
                ent[0] = ip["w"]
    return n


def tex_full_res_all() -> int:
    """Every tile written below full resolution (texture detail by screen size) at full resolution: before a
    render, Freeze, saving, Stop."""
    n = 0
    for st in _state["streams"].values():
        b = st.get("backend")
        if b is not None and getattr(b, "tex_lod", None):
            n += _write_tex(st, b.tex_full_res())
    return n


def _build_native_tile(scene, props, st, rt) -> bool:
    """Create the Blender object for a native ReadyTile. Returns True on success."""
    from ..tileset import timeline
    if timeline.on():
        st.setdefault("built_keys", []).append(rt.key)
        with timeline.span("build", rt.key):
            return _build_native_tile_now(scene, props, st, rt)
    return _build_native_tile_now(scene, props, st, rt)


def _build_native_tile_now(scene, props, st, rt) -> bool:
    import numpy as np
    from ..tileset.native_backend import blender_matrix_for_tile

    root_obj, coll = _root_and_coll(scene, st)
    if st.get("merged_of"):
        from ..io import merge_tiles
        merge_tiles.split_keys(st, [rt.key])
    old = st["tiles"].pop(rt.key, None)
    if old is not None:
        # same content loaded a second time: without this the first object is
        # orphaned and stays visible over the finer tiles
        remove_tiles([(old.holder, old.data)])
        _rebuild_cause("remove")
    frame = _frame(props, st)
    m = blender_matrix_for_tile(rt.transform_ecef, *frame, rt.rtc, rt.up_axis)
    ecef = None
    t_imp = time.perf_counter()
    if rt.mesh_payload is not None:
        # build_tile_from_payload folds payload["offset"] into the matrix (float64)
        if rt.mesh_payload.get("voxel_grid"):
            builder = build_voxel_lookup if props.voxel_display == "PROJECT" else build_voxel_volume
        else:
            builder = build_tile_from_payload
            from ..io import apply_payload_offset
            ecef = np.asarray(apply_payload_offset(m.tolist(), rt.mesh_payload), dtype=np.float64)
        r = builder(rt.mesh_payload, rt.key, scene, root_obj, m.tolist(), hidden=True, coll=coll)
    else:
        ecef = np.asarray(m, dtype=np.float64)
        r = import_glb_file(rt.glb_path, rt.key, scene, root_obj, m.tolist(), hidden=True, coll=coll)
    st["import_s"] = st.get("import_s", 0.0) + (time.perf_counter() - t_imp)
    st["import_n"] = st.get("import_n", 0) + 1
    if r:
        live = st.setdefault("live", {})
        live[rt.key] = live.get(rt.key, 0) + 1
        tw = rt.mesh_payload.get("tex_written") if isinstance(rt.mesh_payload, dict) else None
        lod = getattr(st["backend"], "tex_lod", None)
        if lod is not None:
            if tw is not None:                   # texture detail by screen size: written below full resolution
                from ..tileset import tex_lod
                sph = tex_lod.shape_sphere(getattr(st["backend"], "tile_volumes", {}).get(rt.key))
                lod[rt.key] = list(tw) + ([sph[0], sph[1]] if sph is not None else [])
            else:
                lod.pop(rt.key, None)
        rec = st["tiles"][rt.key] = _Rec(r[0], r[1])
        if ecef is not None:
            from ..tileset.native_backend import enu_from_ecef_matrix
            rec.ecef = np.linalg.solve(enu_from_ecef_matrix(*frame), ecef)
            box = getattr(st["backend"], "tile_boxes", {}).get(rt.key)
            if box is not None and rt.mesh_payload is not None and rt.mesh_payload.get("points"):
                from ..io import set_octree_box
                inv = np.linalg.inv(rec.ecef)                 # ECEF to the tile's own space
                set_octree_box(r[0], inv[:3, :3] @ box[0] + inv[:3, 3], box[1] @ inv[:3, :3].T)
                masks = st.get("octree")
                if masks is not None:                         # built again under shown children
                    st.setdefault("vis_changed", set()).update(masks.children.get(rt.key, ()))
        st["dirty"] = True
        ds = getattr(st["backend"], "tile_dataset", {}).get(rt.key) if getattr(_markers_item(props, st), "dataset_empties", False) else None
        if ds is not None:
            from .. import dataset_empties
            dataset_empties.adopt(scene, st, root_obj, coll, r[0], ds, frame)
        try:
            from .. import blend, color_correct
            color_correct.new_tile(props, st, bpy.data.objects.get(r[0]))
            blend.new_tile(bpy.data.objects.get(r[0]))
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] color correction: {e}")
        info = getattr(st["backend"], "tile_info", {}).get(rt.key)
        if info:
            from ..io import set_tile_info
            set_tile_info(r[0], info, scene)
        waiting = st.get("pending_overlays", {}).pop(rt.key, None)
        if waiting:
            from .. import overlays as ovl
            obj = bpy.data.objects.get(r[0])
            if obj is not None and obj.type == "MESH":
                alpha_for = _overlay_alpha_lookup(props)
                order_for = _overlay_order_lookup(props)
                for ev in waiting.values():
                    try:
                        ovl.apply_event(obj, ev, alpha_for, order_for)
                    except Exception as e:           # noqa: BLE001
                        print(f"[3DTiles] overlay attach failed on {rt.key}: {e}")
                try:
                    color_correct.new_tile(props, st, obj)
                except Exception as e:               # noqa: BLE001
                    print(f"[3DTiles] color correction: {e}")
        return True
    return False


def _make_native_builder(scene, props, st):
    """Callback for CesiumNativeBackend.on_main_thread_ready: build immediately
    when the scene origin is known, otherwise let the backend queue it."""
    def cb(rt):
        if not _state["origin_set"] or not st.get("frame_set"):
            return False
        return _build_native_tile(scene, props, st, rt)
    return cb


# ---------------------------------------------------------- native
def _tick_native(scene, props, st, now) -> bool:
    backend, tiles = st["backend"], st["tiles"]
    changed = False
    # the frame's headroom (see "main-thread budget"); cesium-native's own time limit bounds our builds inside
    # update_view
    moving = bool(st.get("frame_set")) and _moving(st, now)
    budget = _work_budget_ms(props, moving)
    build_limit = max(0.5, budget * _build_share(st))
    if hasattr(backend, "set_main_thread_budget") and _state["origin_set"]:
        backend.set_main_thread_budget(build_limit)
    if hasattr(backend, "throttle_loads"):
        backend.throttle_loads(_loads_allowed(st, backend))
    t_work = time.perf_counter()
    import_s0, import_n0 = st.get("import_s", 0.0), st.get("import_n", 0)
    backend.tick()      # dispatches cesium-native main-thread work → builds tiles via callback

    if not st.get("frame_set"):
        c = backend.root_center_ecef()
        if c is None:
            st["pending"] = 0
            return False
        if _origin_waits(props, st, c, backend.root_radius_m(), now):
            st["pending"] = 0
            return False
        st["frame"] = _decide_origin(props, c, backend.root_radius_m())
        st["frame_set"] = True
        from .. import scene_georef
        scene_georef.place_root(scene, props, st, backend.root_volume())
    _dataset_markers(scene, props, st)
    if props.meta_color and props.meta_source == "ELEVATION":
        from ..materials import update_elevation_frame
        update_elevation_frame(scene)                # the Globe was scaled or moved: heights stay metres
    if not st.get("clip_fit"):
        r = backend.root_radius_m()
        if r is not None:
            st["clip_fit"] = True
            if not bpy.app.background:
                fit_clip_range(r)

    batch = []
    recycled = 0
    from ..io import ply_tiles
    pooled = ply_tiles.pooling()
    live = st.setdefault("live", {})
    freed = backend.pop_freed()
    if freed and st.get("merged_of"):
        from ..io import merge_tiles
        merge_tiles.split_keys(st, freed)
    for key in freed:
        # a tile freed and loaded again in the same update is rebuilt (inside
        # backend.tick) before we get here: this free is for the object that
        # _build_native_tile already replaced, the record is the new one
        n = live.get(key, 0) - 1
        if n > 0:
            live[key] = n
            continue
        live.pop(key, None)
        rec = tiles.pop(key, None)
        if rec is not None:
            o = bpy.data.objects.get(rec.holder) if pooled else None
            if o is not None and ply_tiles.recycle(o):
                recycled += 1                        # back into the pool: no deletion, no relations rebuild
                changed = True
            else:
                batch.append((rec.holder, rec.data))
            if st.get("octree") is not None:
                st["octree"].unlink(key)
                st.setdefault("vis_changed", set()).add(key)
        st.get("pending_overlays", {}).pop(key, None)
    if batch:
        t_rm = time.perf_counter()
        remove_tiles(batch)
        _rebuild_cause("remove", len(batch))
        _part(st, "remove", t_rm)
        changed = True
    if _process_overlay_events(scene, props, st):
        changed = True

    # tiles that arrived before the origin was known (queued by the backend)
    imported = 0
    for rt in backend.pop_ready():
        if imported and (time.perf_counter() - t_work) * 1000.0 >= build_limit:
            backend.push_back_ready(rt)
            continue
        try:
            _build_native_tile(scene, props, st, rt)
        except Exception as e:                       # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"[3DTiles] tile build failed for {rt.key}: {e}")
        imported += 1
        changed = True
    if st.pop("dirty", False):
        changed = True

    view = _view_for(st)
    if view is None:
        return changed
    offsets, off_sig, hidden = (), (), ()
    if st.get("datasets"):                 # datasets moved by their Empty: selected for a camera moved back
        t_now = time.monotonic()           # read twice a second: it looks every dataset's Empty up by name
        if t_now - st.get("offsets_t", 0.0) >= 0.5 or "offsets_read" not in st:
            from .. import dataset_empties
            offsets, off_sig = dataset_empties.view_offsets(st)
            hidden = dataset_empties.hidden_urls(st, _layer_collection(bpy.context.view_layer.layer_collection,
                                                                        st.get("coll") or ""))
            st["offsets_t"], st["offsets_read"] = t_now, (offsets, (off_sig, hidden), hidden)
        offsets, off_sig, hidden = st["offsets_read"]
    import_s1 = st.get("import_s", 0.0)
    # while tiles load, cesium-native's update (which starts loads, finishes the ready tiles and shows them)
    # runs as often as the frame allows: every tick when cheap, else so that it takes at most
    # SELECT_SHARE of the time (it was every SELECTION_MAX_AGE_S, which held every level of detail ~0.5 s)
    loading = st.get("pending", 0) > 0
    sel_ms = st.get("select_ms", 0.0)
    forced = (view.signature != st["last_sig"] or changed or off_sig != st.get("offsets_sig", ())
              or now - st["last_sel_t"] > SELECTION_MAX_AGE_S)
    need = forced or (loading and now - st["last_sel_t"] >= sel_ms / 1000.0 / SELECT_SHARE
                      and (moving or _ready_to_batch(st, backend, now)))
    if not need and st.get("vis_deferred"):
        # parked tiles still to show (and the tiles they replace): the next slice, without a new selection
        t_vis = time.perf_counter()
        changed |= _apply_visibility(st, st.get("render_keys", set()), set(), now, _unpark_quota(budget, st, now, moving))
        _part(st, "visibility", t_vis)
    if need:
        st["offsets_sig"] = off_sig
        t_uv = time.perf_counter()
        from ..tileset import timeline
        with timeline.span("select", ""):        # cesium-native's selection and main-thread loading (load timeline)
            vw, vh = view.viewport_width, view.viewport_height
            dpi = _dpi_scale(view)
            if dpi > 1.0:                        # the viewport in interface pixels (see _dpi_scale)
                vw, vh = max(1, int(round(vw / dpi))), max(1, int(round(vh / dpi)))
            res = backend.update_view(view.position, view.direction, view.up, vw, vh,
                                      view.fov_x, view.fov_y, dt=now - st["last_sel_t"],
                                      ortho=view.ortho_extents, faces=view.faces, offsets=offsets,
                                      extra=view.extra, hidden=hidden)
        t_vis = time.perf_counter()
        own = (t_vis - t_uv - (st.get("import_s", 0.0) - import_s1)) * 1000.0   # without our builds inside it
        st["select_ms"] = own if "select_ms" not in st else 0.8 * st["select_ms"] + 0.2 * own
        _part(st, "update_view", t_uv, t_vis - t_uv - (st.get("import_s", 0.0) - import_s1))
        changed |= _apply_visibility(st, set(res.to_render), set(), now, _unpark_quota(budget, st, now, moving))
        _part(st, "visibility", t_vis)
        _octree_links(st, backend)
        _octree_update(st)
        if hasattr(backend, "pop_tex_up"):            # texture detail: tiles grown on screen get more texels
            _write_tex(st, backend.pop_tex_up())
        st["stats"] = res.stats
        st["last_sig"] = view.signature
        st["last_sel_t"] = now
    from ..io import addon_pref, merge_tiles
    merge_tiles.configure(addon_pref("merge_settled_tiles", False))     # Merge Settled Tiles: live
    if merge_tiles.CONFIG["enabled"] or st.get("merged"):
        t_m = time.perf_counter()
        left = budget - (t_m - t_work) * 1000.0
        if merge_tiles.upkeep(scene, st, now, moving or st.get("vis_deferred", 0) > 0, left):
            changed = True
        _part(st, "merge", t_m)
    built = st.get("import_n", 0) - import_n0
    _part(st, "builds", 0.0, st.get("import_s", 0.0) - import_s0)
    # evaluated once for every stream at the end of stream_tick (_evaluate_streams)
    st["eval_pending"] = (built, (st.get("import_s", 0.0) - import_s0) * 1000.0)
    s = st["stats"]
    queued = int(s.get("worker_queue", 0)) + int(s.get("main_queue", 0))
    st["pending"] = queued + _in_flight(s, queued) + st.get("vis_deferred", 0)
    from ..tileset import timeline
    if timeline.on():
        timeline.add("tick", "", (int(s.get("worker_queue", 0)), int(s.get("main_queue", 0)), len(tiles),
                                  len(st.get("render_keys", ()))))
    return changed


# ── Helpers ───────────────────────────────────────────────────────────────────

_splats_seen = [0.0, False]


def _any_splats() -> bool:
    """A Gaussian splat tile in the file (the Display panel's note): every object looked at, so at most every 2 s
    (the panel redraws many times a second while tiles stream; scanning ~2000 objects took ~0.3 ms each time)."""
    now = time.monotonic()
    if now - _splats_seen[0] > 2.0:
        _splats_seen[0] = now
        _splats_seen[1] = any(o.get("splats") for o in bpy.data.objects)
    return _splats_seen[1]


def _short_label(url: str) -> str:
    base = url.split("?", 1)[0].rstrip("/")
    parts = [p for p in base.split("/") if p]
    if parts and parts[-1].lower().endswith(".json") and len(parts) >= 2:
        if len(parts) >= 3 and parts[-3] == "s":        # /s/<token>/<asset>.json
            return parts[-1][:-5][:40]
        return parts[-2][:40]
    return (parts[-1] if parts else "tileset")[:40]


def _root_name(name: str) -> str:
    return ("3D Tiles · " + name)[:60]


def _coll_name(name: str) -> str:
    return ("Tiles · " + name)[:60]


def _add_root_bbox(scene, st):
    """Wireframe cube showing the tileset extent (immediate feedback)."""
    root_tile = st.get("root_tile")
    if root_tile is None:
        return
    try:
        from ..tileset.traversal import ecef_to_enu
        props = scene.ogc3dtiles
        cx, cy, cz, radius = root_tile.sphere_ecef()
        ex, ey, ez = ecef_to_enu((cx, cy, cz), *_frame(props, st))
        root = bpy.data.objects.get(st.get("root_obj") or "")
        name = f"bbox · {st['name']}"[:60]
        old = bpy.data.objects.get(name)
        if old is not None:
            bpy.data.objects.remove(old, do_unlink=True)
        empty = bpy.data.objects.new(name, None)
        empty.empty_display_type = "CUBE"
        empty.empty_display_size = max(radius, 1.0)
        empty["tile_bbox"] = True
        empty.hide_select = True
        coll = bpy.data.collections.get(st.get("coll") or "") or scene.collection
        coll.objects.link(empty)
        if root is not None:
            empty.parent = root
        empty.location = (ex, ey, ez)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] BBox failed: {e}")


def _set_relationship_lines(context, show: bool):
    """Blender draws a dashed line from every tile to its parent Empty; the
    overlay toggle is per 3D viewport, not per object."""
    try:
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    for space in area.spaces:
                        if space.type == "VIEW_3D":
                            space.overlay.show_relationship_lines = show
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] overlay toggle failed: {e}")


def _orient_viewport(context, props):
    """Only when the view is clearly unset: look at the origin from above."""
    try:
        import mathutils
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type != "VIEW_3D":
                    continue
                for space in area.spaces:
                    if space.type != "VIEW_3D":
                        continue
                    r3d = space.region_3d
                    if r3d.view_distance > 1e5 or r3d.view_distance < 1.0:
                        r3d.view_rotation = mathutils.Euler(
                            (math.radians(65), 0, 0), "XYZ").to_quaternion()
                        r3d.view_distance = 500.0
                        r3d.view_location = (0.0, 0.0, 0.0)
                    return
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] Viewport orient failed: {e}")


CLIP_END_MIN, CLIP_END_MAX = 1000.0, 2.0e5
CLIP_RATIO_MAX = 1.0e6      # far / near; Alt+B (clip region) breaks past ~1e7


def fit_clip_range(radius_m):
    """Size the 3D viewports' clip range to the tileset: far = a few times the
    root radius, near = far / 1e6.  A fixed far of 1e6 m (the old behaviour)
    made Blender's clipping region (Alt+B) degenerate in perspective and left
    orthographic depth at centimetre precision."""
    try:
        want = min(max(6.0 * float(radius_m or 0.0), CLIP_END_MIN), CLIP_END_MAX)
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type != "VIEW_3D":
                    continue
                for space in area.spaces:
                    if space.type != "VIEW_3D":
                        continue
                    if space.clip_end < want or space.clip_end > CLIP_END_MAX:
                        space.clip_end = want
                    space.clip_start = max(space.clip_start, space.clip_end / CLIP_RATIO_MAX)
                    area.tag_redraw()
        # camera objects default to a 100 m clip end: a render of a site-scale
        # tileset would come out empty (world colour only)
        for cam in bpy.data.cameras:
            if cam.clip_end < want:
                cam.clip_end = want
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] Clip range fit failed: {e}")


# a tileset whose centre is this close to the ECEF origin is not georeferenced
# (it sits deep inside the Earth): local converter output such as 3dtiled
# splat tilesets, photogrammetry exported without a root transform, ...
LOCAL_TILESET_RADIUS_M = 1.0e6
_WGS84_B = 6356752.314245


def _local_frame(cz):
    """Origin at the north pole, longitude -90, height -b: the ENU frame is
    then the identity (E=X, N=Y, U=Z, origin at ECEF 0), so a non-georeferenced
    tileset keeps its own Z-up axes and metres in Blender; the height takes
    the tileset's vertical centre to z=0."""
    return (90.0, -90.0, -_WGS84_B + cz)


def _set_origin_local(props, cz):
    set_origin(props, *_local_frame(cz))
    print("[3DTiles] Scene origin: local (tileset is not georeferenced), identity frame")


def _frame_is_local(frame) -> bool:
    return frame[0] >= 89.999 and frame[2] < -6.0e6


def is_local_origin(props) -> bool:
    return _frame_is_local(origin_lla(props))


def _set_origin_from_ecef(props, ex, ey, ez):
    lat, lon, h = ecef_to_geodetic(ex, ey, ez)
    set_origin(props, lat, lon, h)
    print(f"[3DTiles] Scene origin: lat={lat:.5f} lon={lon:.5f} h={h:.1f}m")


# ── Panels ────────────────────────────────────────────────────────────────────

def _layer_collection(lc, name):
    if lc.collection.name == name:
        return lc
    for child in lc.children:
        r = _layer_collection(child, name)
        if r is not None:
            return r
    return None


class OGC3D_UL_Tilesets(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.prop(item, "name", text="", emboss=False)
        st = _state["streams"].get(item.uid) if item.uid else None
        if st is not None and st["backend"] is not None:
            if st.get("paused"):                     # the closed eye or the cleared checkbox already says paused
                row.label(text=f"{len(st['tiles'])}")
            else:
                row.label(text=f"{len(st['render_keys'])}/{len(st['tiles'])}")
        elif st is not None and st.get("error"):
            row.label(text="", icon="ERROR")
        lc = _layer_collection(context.view_layer.layer_collection, st["coll"])             if st and st.get("coll") else None
        if lc is not None:       # same eye as the outliner (per view layer)
            row.prop(lc, "hide_viewport", text="", emboss=False)


class _OGC3DSidebar:
    """Every section is its own sidebar panel (boxed, collapsible, and
    re-orderable by its drag handle, like the Object Properties tabs). Open by default: what gets tiles on
    screen (status and Start, the tileset list, the origin). Everything else is folded, and what is per
    machine (cache, download and build budgets) is in the add-on preferences."""
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3D Tiles"

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, "ogc3dtiles")


def _addon_module() -> str:
    return __package__.rpartition(".")[0]


def _prefs_button(layout, text="Preferences: Performance, Cache, Tokens"):
    """Opens this add-on's preferences, where the per machine settings are."""
    op = layout.operator("preferences.addon_show", text=text, icon="PREFERENCES", emboss=not text == "")
    op.module = _addon_module()


def _backend_choice(context) -> str:
    return getattr(_get_prefs(context), "traversal_backend", "AUTO") or "AUTO"


def _active_entry(context):
    """(selected tileset list entry, its stream) or (None, None)."""
    props = getattr(context.scene, "ogc3dtiles", None)
    if props is None or not 0 <= props.active_tileset < len(props.tilesets):
        return None, None
    it = props.tilesets[props.active_tileset]
    return it, (_state["streams"].get(it.uid) if it.uid else None)


def _tile_kinds() -> tuple:
    """(any tile loaded, any point or splat tile loaded)."""
    any_tile = False
    for o in bpy.data.objects:
        if "tile_url" in o:
            any_tile = True
            if o.modifiers.get("Points") is not None or o.get("splats"):
                return True, True
    return any_tile, False


class OGC3D_PT_MainPanel(_OGC3DSidebar, Panel):
    """What am I streaming? Start / Stop, the detail, the list and the selected entry; its own settings are the
    closed sections under it, and the scene-wide rare ones the Advanced section at the bottom."""
    bl_label = "Tilesets"
    bl_idname = "OGC3D_PT_main"
    bl_order = 1
    bl_ui_units_x = 17                  # as a popover (a shortcut, wm.call_panel): wide enough for its labels

    @classmethod
    def poll(cls, context):
        return True

    def draw_header_preset(self, context):
        _prefs_button(self.layout, text="")

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not hasattr(scene, "ogc3dtiles"):
            layout.label(text="Properties not registered", icon="ERROR")
            layout.operator("script.reload", text="Reload Scripts")
            return
        props = scene.ogc3dtiles
        try:
            from .. import globe_nav
            globe_nav.draw_tilt_warning(layout)
        except Exception:                                # noqa: BLE001
            pass

        ok, status = _cesium_status
        if not ok and _backend_choice(context) != "PYTHON":   # the backend choice is in the add-on preferences
            col = layout.column(align=True)
            col.alert = True    # Blender's red error tint
            col.label(text=f"cesium-native-python: {status}", icon="ERROR")
            from .. import addon_prefs as _ap
            if _ap.wheel_install:
                col.operator("ogc3dtiles.install_cesium_wheel", icon="IMPORT",
                             text="Install cesium-native-python library")

        # the status, the PLY / mesh build timing and the points cap are lines of the viewport's info text
        # (ui/viewport_status.py); only an error to act on stays here
        if (props.status_text or "").startswith("tick error"):
            row = layout.row()
            row.alert = True
            row.label(text=props.status_text[:80], icon="ERROR")
        row = layout.row(align=True)
        if not props.is_streaming:
            row.operator("ogc3dtiles.start_stream", icon="PLAY", text="Start")
        else:
            row.operator("ogc3dtiles.stop_stream", icon="PAUSE", text="Stop")
        row.operator("ogc3dtiles.clear_tiles", icon="TRASH", text="Clear")
        layout.prop(props, "max_screen_space_error", text="Detail")
        row = layout.row()
        row.template_list("OGC3D_UL_Tilesets", "", props, "tilesets", props, "active_tileset", rows=5)
        col = row.column(align=True)
        col.operator("ogc3dtiles.tileset_add", icon="ADD", text="")
        col.operator("ogc3dtiles.tileset_remove", icon="REMOVE", text="")
        col.separator()
        col.operator("ogc3dtiles.library_add", icon="BOOKMARKS", text="")
        col.separator()
        col.operator("ogc3dtiles.setup_copy", icon="COPYDOWN", text="")
        col.operator("ogc3dtiles.setup_paste", icon="PASTEDOWN", text="")
        it, st = _active_entry(context)
        if it is None:                   # Start streams the URL field alone; + puts it in the list
            layout.prop(props, "tileset_url", text="URL")
            return
        _draw_properties(layout, it, st)
        from .extras import draw_entry_tools
        draw_entry_tools(layout, it, save=False)       # the progress of Copy Tileset into Project


def _draw_properties(b, it, st) -> None:
    """What the tileset is: its type and address (its own detail and the rest are in Options)."""
    b.prop(it, "kind", text="Type")
    if it.kind == "GLOBE":
        if not it.overlays:                      # hints only while something is missing
            hint(b, "Bare globe: add Imagery below")
    elif it.kind == "AGGREGATE":                 # its server parameters are in Options
        row = b.row(align=True)
        row.prop(it, "url", text="Set")
        row.operator("ogc3dtiles.tileset_browse", text="", icon="FILEBROWSER")
        if not it.url.strip():
            hint(b, "A set name (opendata), or a manifest file")
    elif it.kind == "ION":
        b.prop(it, "ion_asset_id", text="Asset ID")
    else:
        row = b.row(align=True)
        row.prop(it, "url", text="URL")
        row.operator("ogc3dtiles.tileset_browse", text="", icon="FILEBROWSER")
        if it.kind == "TERRAIN" and not it.url.strip():
            hint(b, "layer.json URL. Worldwide: set a Custom origin")
    _draw_key_hint(b, it)
    if st is not None and st.get("error"):
        b.label(text=st["error"][:60], icon="ERROR")


def _is_ion_entry(it) -> bool:
    return it.kind == "ION" or _is_ion_url(it.url.strip())    # ion ids in the URL field: older versions


def _is_google_entry(it) -> bool:
    return it.kind == "TILESET" and is_google_url(it.url)


def _draw_key_hint(b, it) -> None:
    """Tokens and keys are in the preferences: say so when one is needed and none is set anywhere."""
    props = bpy.context.scene.ogc3dtiles
    if _is_ion_entry(it):
        missing = not item_token(it, props)
        text = "No ion token: see Preferences"
    elif _is_google_entry(it):
        missing = not has_url_key(item_url(it))
        text = "No Google key: see Preferences"
    else:
        return
    if missing:
        row = b.row(align=True)
        row.alert = True
        row.label(text=text, icon="ERROR")
        _prefs_button(row, text="")


def _draw_key_override(layout, it) -> None:
    """Options > Token Override: the key this .blend keeps for this tileset, over the preferences' one."""
    if _is_ion_entry(it):
        layout.prop(it, "ion_token", text="ion Token Override")
        if it.ion_token.strip():
            row = layout.row(align=True)
            row.active = False
            hint(row, "Saved in this .blend")
            row.operator("ogc3dtiles.key_to_prefs", icon="PREFERENCES").source = "ITEM_ION"
        return
    if _is_google_entry(it):
        from .extras import url_key
        row = layout.row()
        row.active = False
        if url_key(it.url):
            hint(row, "The URL carries its key= (saved in this .blend)")
            layout.operator("ogc3dtiles.key_to_prefs", icon="PREFERENCES").source = "ITEM_GOOGLE"
        else:
            hint(row, "Key: the preferences' Google Maps API key")
        return
    row = layout.row()
    row.active = False
    hint(row, "No token or key for this tileset type")


class _TilesetSection(_OGC3DSidebar):
    """A folded section of the Tilesets panel, about the selected entry."""
    bl_parent_id = "OGC3D_PT_main"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return _active_entry(context)[0] is not None


def _check_header(layout, it, use: str, icon: str) -> None:
    """A section header: its checkbox, then its icon before the name (the icons of upstream's boxes)."""
    row = layout.row(align=True)
    row.prop(it, use, text="")
    row.label(text="", icon=icon)


def _count_preset(layout, n: int) -> None:
    if n:
        row = layout.row()
        row.active = False
        row.label(text=str(n))


class OGC3D_PT_TilesetOptions(_TilesetSection, Panel):
    """This tileset's own detail, server parameters, library, Match Height, and its token override."""
    bl_label = "Options"
    bl_idname = "OGC3D_PT_tileset_options"
    bl_order = 6

    def draw(self, context):
        layout = self.layout
        it, st = _active_entry(context)
        if it.kind == "AGGREGATE":               # the field takes the full width, its label above it
            col = layout.column(align=True)
            col.label(text="Server Parameters")
            col.prop(it, "agg_params", text="")
            from .. import aggregate
            value = it.url.strip()
            if value and not aggregate.is_set_name(value):
                row = layout.row()
                row.active = False
                hint(row, "Manifest file: sent to the 3dtiled server on Start")
        row = layout.row(align=True)
        row.prop(it, "use_own_sse", text="")
        sub = row.row(align=True)
        sub.enabled = it.use_own_sse
        sub.prop(it, "max_sse", text="Own Detail")
        from .extras import draw_entry_tools
        draw_entry_tools(layout, it, progress=False)
        from .. import blend
        if st is not None and st.get("backend") is not None and not blend.is_background(it, st) \
                and not it.use_blend:
            layout.operator("ogc3dtiles.match_heights", icon="TRIA_DOWN_BAR")
        if st is not None:
            root = bpy.data.objects.get(st["root_obj"] or "")
            if root is not None:
                hint(layout, f"Root: {root.name}")
        head, body = layout.panel("ogc3d_tileset_advanced", default_closed=True)
        head.label(text="Token Override")          # not "Advanced": the Tilesets panel has a section of that name
        if body is not None:
            _draw_key_override(body, it)


class OGC3D_PT_Overlays(_TilesetSection, Panel):
    """Raster overlays: imagery draped on the tileset."""
    bl_label = "Imagery"
    bl_idname = "OGC3D_PT_overlays"
    bl_order = 2

    @classmethod
    def poll(cls, context):            # cesium-native only: hidden for the Python backend unless in use
        it = _active_entry(context)[0]
        return it is not None and (bool(it.overlays) or it.kind == "GLOBE"
                                   or not _python_backend_in_use(context))

    def draw_header(self, context):
        _check_header(self.layout, _active_entry(context)[0], "use_overlays", "TEXTURE")

    def draw_header_preset(self, context):
        _count_preset(self.layout, len(_active_entry(context)[0].overlays))

    def draw(self, context):
        it, st = _active_entry(context)
        self.layout.active = it.use_overlays
        _draw_overlays(self.layout, it, st)


class OGC3D_PT_Markers(_TilesetSection, Panel):
    """The datasets of a tileset of tilesets: the settings are the tileset's own."""
    bl_label = "Markers"
    bl_idname = "OGC3D_PT_markers"
    bl_order = 4

    @classmethod
    def poll(cls, context):             # cesium-native, and only a tileset of tilesets has datasets to mark
        it, st = _active_entry(context)
        if it is None or _python_backend_in_use(context):
            return False
        if it.kind == "AGGREGATE":
            return True
        if st is not None and st.get("backend") is not None:
            from ..tileset.feature_meta import TILESET_METADATA
            return bool(st.get("datasets")) or bool(TILESET_METADATA.datasets_of(st.get("url") or ""))
        return False

    def draw_header(self, context):
        _check_header(self.layout, _active_entry(context)[0], "dataset_empties", "PINNED")

    def draw_header_preset(self, context):
        st = _active_entry(context)[1]
        _count_preset(self.layout, len(st.get("datasets") or ()) if st is not None else 0)

    def draw(self, context):
        layout = self.layout
        it, st = _active_entry(context)
        layout.active = it.dataset_empties
        n_ds = len(st.get("datasets") or ()) if st is not None else 0
        from ..tileset.feature_meta import TILESET_METADATA
        n_all = len(TILESET_METADATA.datasets_of(st.get("url") or "")) if st is not None else 0
        layout.prop(it, "dataset_marker_px", text="Dot Radius (px)")
        act = getattr(context, "active_object", None)
        if act is not None and act.get("ogc3dtiles_dataset") and act.parent is not None \
                and st is not None and act.parent.name == st.get("root_obj"):
            row = layout.row(align=True)         # the dataset whose Empty is active: its tileset's address
            row.label(text=act.name[:40], icon="EMPTY_AXIS")
            row.operator("ogc3dtiles.dataset_url_copy", text="Copy URL", icon="COPYDOWN")
        layout.prop(it, "dataset_markers",
                    text=f"Also the {n_all - n_ds} Not Loaded Yet (Beta)" if n_all > n_ds
                    else "Also Datasets Not Loaded Yet (Beta)")
        if st is None or st.get("backend") is None:
            hint(layout, "Markers appear with the tiles")


class OGC3D_PT_Clipping(_TilesetSection, Panel):
    """Clipping volumes."""
    bl_label = "Clip"
    bl_idname = "OGC3D_PT_clipping"
    bl_order = 1

    def draw_header(self, context):
        _check_header(self.layout, _active_entry(context)[0], "use_clipping", "SHADING_BBOX")

    def draw_header_preset(self, context):
        _count_preset(self.layout, len(_active_entry(context)[0].clip_polygons))

    def draw(self, context):
        it, st = _active_entry(context)
        self.layout.active = it.use_clipping
        _draw_clipping(self.layout, it, st, context.scene.ogc3dtiles)


class OGC3D_PT_ColorCorrection(_TilesetSection, Panel):
    """Color correction, and Match Colors onto another tileset."""
    bl_label = "Match Colors"
    bl_idname = "OGC3D_PT_color"
    bl_order = 3

    def draw_header(self, context):
        _check_header(self.layout, _active_entry(context)[0], "use_color", "FCURVE")

    def draw(self, context):
        it, st = _active_entry(context)
        self.layout.active = it.use_color
        _draw_color(self.layout, it, st, context.scene.ogc3dtiles)


class OGC3D_PT_TerrainBlend(_TilesetSection, Panel):
    bl_label = "Blend with Terrain (Beta)"
    bl_idname = "OGC3D_PT_blend"
    bl_order = 5

    @classmethod
    def poll(cls, context):            # beta preference, and only a background (globe, terrain, Google...)
        it, st = _active_entry(context)
        if it is None:
            return False
        from .. import blend
        return blend.enabled() and (it.use_blend or blend.is_background(it, st))

    def draw_header(self, context):
        _check_header(self.layout, _active_entry(context)[0], "use_blend", "MOD_OCEAN")

    def draw(self, context):
        it, st = _active_entry(context)
        self.layout.active = it.use_blend
        _draw_blend(self.layout, it, st, context.scene.ogc3dtiles)


def _draw_color(b, it, st, props) -> None:
    from .. import color_correct
    row = b.row(align=True)
    row.prop(it, "color_exposure")
    _group_button(row, color_correct.group_name(it))
    row = b.row(align=True)                          # a column each: drag down one to set R, G and B together
    for prop, label in (("color_gamma", "Gamma"), ("color_gain", "Gain")):
        col = row.column(align=True)
        col.label(text=label)
        for i, ch in enumerate("RGB"):
            col.prop(it, prop, index=i, text=ch)
    row = b.row(align=True)
    row.prop(it, "color_saturation")
    row.prop(it, "color_contrast")
    b.prop(it, "color_ref_pick")                     # a plain list of the other tilesets
    row = b.row(align=True)
    sub = row.row(align=True)
    sub.enabled = bool(it.color_ref)
    sub.operator("ogc3dtiles.color_match", icon="COLOR")
    row.operator("ogc3dtiles.color_reset", icon="LOOP_BACK", text="")
    if st is None:
        hint(b, "Applies while streaming")


def _draw_overlays(b, it, st) -> None:
    """Overlay list + the selected overlay's fields."""
    row = b.row()
    row.template_list("OGC3D_UL_Overlays", "", it, "overlays", it, "active_overlay", rows=2)
    col = row.column(align=True)
    col.operator("ogc3dtiles.overlay_add", icon="ADD", text="")
    col.operator("ogc3dtiles.overlay_remove", icon="REMOVE", text="")
    col.operator("ogc3dtiles.overlay_library", icon="BOOKMARKS", text="")
    if 0 <= it.active_overlay < len(it.overlays):
        ov = it.overlays[it.active_overlay]
        ob = b.box()
        ob.prop(ov, "kind", text="Type")
        if ov.kind in ("URL", "TMS", "WMTS", "WMS", "BING"):
            ob.prop(ov, "url", text="URL")
        if ov.kind == "ION":
            ob.prop(ov, "url", text="Asset ID")
        if ov.kind in OVERLAY_KEY_PREFS:                 # the default is in the preferences
            ob.prop(ov, "key", text="Key Override")
            if not overlay_key(ov):
                row = ob.row(align=True)
                row.alert = True
                row.label(text="No key: see Preferences", icon="ERROR")
                _prefs_button(row, text="")
        if ov.kind in ("WMTS", "WMS", "BING", "GOOGLE"):
            ob.prop(ov, "layer", text={"WMTS": "Layer", "WMS": "Layers", "BING": "Style",
                                       "GOOGLE": "Map Type"}[ov.kind])
        if ov.kind == "WMTS":
            ob.prop(ov, "style", text="Style")
            ob.prop(ov, "matrix_set", text="Matrix Set")
        if ov.kind in ("WMTS", "WMS"):
            ob.prop(ov, "image_format", text="Format")
        if ov.kind in ("URL", "TMS", "WMTS", "WMS"):
            r = ob.row(align=True)
            r.prop(ov, "min_level", text="Min Level")
            r.prop(ov, "max_level", text="Max Level")
        ob.prop(ov, "detail_px", text="Raster Detail (px)")
        ob.prop(ov, "alpha", text="Opacity", slider=True)
        if st is not None and st.get("mode") == "python":
            hint(ob, "Imagery needs the cesium-native backend")


def _draw_view_source(layout, props) -> None:
    """Which view selects the tiles (Render & Export: the cameras are what renders)."""
    col = layout.column(align=True)
    col.label(text="Load Tiles For")
    col.prop(props, "view_source", text="")
    if props.view_source == "OBJECT":
        layout.prop(props, "view_camera", text="Camera")
        if props.view_camera is None:
            hint(layout, "No camera chosen: the 3D viewport is used")
    if props.view_source in ("CAMERA", "OBJECT"):       # its animation sampled into a collection of cameras
        row = layout.row(align=True)
        row.operator("ogc3dtiles.cameras_along_path", icon="ANIM")
        row.prop(props, "path_camera_count", text="")
    elif props.view_source == "COLLECTION":
        from ..camera import collection_cameras
        row = layout.row(align=True)
        row.prop(props, "view_collection", text="")
        row.prop(props, "view_collection_viewport", text="", icon="VIEW3D")
        n = len(collection_cameras(props))
        layout.label(text=f"{n} camera{'s' if n != 1 else ''}" + (" and the viewport" if props.view_collection_viewport
                                                                   else ""), icon="OUTLINER_OB_CAMERA")
        row = layout.row(align=True)
        row.operator("ogc3dtiles.cameras_along_path", icon="ANIM")
        row.prop(props, "path_camera_count", text="")


def _group_button(row, name) -> None:
    """Node-editor button for a node group that exists only once it is in use."""
    if name and name in bpy.data.node_groups:
        op = row.operator("ogc3dtiles.open_nodes", text="", icon="NODETREE")
        op.kind = "NAMED"
        op.group = name


def _draw_blend(b, it, st, props) -> None:
    from .. import blend
    b.prop(props, "blend_auto", text="Distances from the Dataset's Size")
    col = b.column(align=True)
    col.enabled = not props.blend_auto
    col.prop(props, "blend_dataset_fade")
    col.prop(props, "blend_terrain_inset")
    col.prop(props, "blend_terrain_fade")
    row = b.row(align=True)
    row.prop(props, "blend_keep_below")
    sub = row.row(align=True)
    sub.active = props.blend_keep_below
    sub.prop(props, "blend_below_margin", text="")
    root = bpy.data.objects.get(st["root_obj"] or "") if st is not None else None
    if root is not None:
        b.prop(root, "location", index=2, text="Height Offset")
    b.operator("ogc3dtiles.match_heights", icon="TRIA_DOWN_BAR", text="Match Dataset Heights to Terrain")
    if st is None:
        hint(b, "Applies while streaming")
    elif blend._state["info"]:
        b.label(text="Coverage: " + blend._state["info"])
    else:
        hint(b, "No other tileset shown to blend")


def _draw_clipping(b, it, st, props) -> None:
    row = b.row(align=True)             # every tileset: the viewport's Alt+B region, in the materials too
    row.prop(props, "clip_materials", text="Clip to Viewport Region (Alt+B)")
    _group_button(row, "OGC3D Clip")
    if props.clip_materials:
        from ..camera import find_view3d
        r3d, _ = find_view3d()
        if r3d is not None and r3d.use_clip_planes:
            b.label(text="Region active (Alt+B clears it)")
    row = b.row(align=True)
    row.prop(it, "clip_mode", text="")
    from .. import clip_nodes
    volumes = clip_nodes._current_volumes(it.uid) if it.uid else None
    _group_button(row, volumes.name if volumes is not None else "")
    b.prop(it, "clip_geometry", text="Also Cut Geometry (Slower)")
    row = b.row()
    row.template_list("OGC3D_UL_ClipPolygons", "", it, "clip_polygons", it, "active_clip", rows=2)
    col = row.column(align=True)
    col.operator("ogc3dtiles.clip_add", icon="ADD", text="")
    col.operator("ogc3dtiles.clip_remove", icon="REMOVE", text="")
    if st is not None and st.get("mode") == "python":
        hint(b, "Very dense clip outlines on meshes need the cesium-native backend")
    elif not it.clip_polygons:
        hint(b, "+ adds the selected meshes / curves (cubes as boxes)")


def _spaced(v: float) -> str:
    return f"{v:,.2f}".replace(",", " ")


def _origin_line(props, proj=None, crs: str = "") -> str:
    """The origin as one line: easting / northing in ``crs`` when ``proj``, else latitude / longitude."""
    lat, lon, _h = origin_lla(props)
    if proj is not None:
        try:
            from .. import scene_georef
            e, n = scene_georef.to_crs(proj, lat, lon)
            return f"{crs} · E {_spaced(e)}\u00a0·\u00a0N {_spaced(n)}"   # E and N stay on one line
        except Exception:                            # noqa: BLE001 — a point the CRS can't hold
            pass
    return f"{lat:.5f}°, {lon:.5f}°"


def location_summary(scene, props) -> tuple:
    """(text, alert): where the scene is on the Earth, in one quiet line (details in its tooltip)."""
    from .. import scene_georef
    from ..tileset.props import show_projection
    choice = props.location_choice
    if choice == "GEOREF":
        what, problem = scene_georef.status(scene, props)
        return (f"{what} (not used)" if problem else what), bool(problem)
    if props.origin_valid and is_local_origin(props):
        return "Local tileset, not georeferenced", False
    proj, crs, _why = show_projection(props)
    if choice == "AUTO":
        return ("Centred on the first tileset" if props.origin_valid else "Not set yet"), False
    if choice == "SEARCH":
        return (f"{props.origin_place}" if props.origin_place and props.origin_valid
                else "No place picked yet"), False
    if choice == "DATASET":
        return (f"Dataset {props.origin_dataset}" if props.origin_dataset and props.origin_valid
                else "No dataset picked yet"), False
    return _origin_line(props, proj, crs), False


def location_details(scene, props) -> list:
    """The lines behind the summary: the origin in full, and for a georeference where it comes from."""
    from .. import scene_georef
    from ..tileset.props import show_projection
    if props.location_choice == "GEOREF":
        return scene_georef.details(scene, props)
    why = scene_georef.note(scene)
    tail = [f"Not written as the scene's georeference: {why}"] if why else []
    if not props.origin_valid:
        return ["The origin is set at the next Start"] + tail
    lat, lon, h = origin_lla(props)
    lines = [f"Origin: {lat:.7f}°, {lon:.7f}°, {h:.2f} m (ellipsoid)"]
    proj, crs, why_crs = show_projection(props)
    if proj is not None:
        lines.append(_origin_line(props, proj, crs))
    elif crs:
        lines.append(f"Not shown in {crs}: {why_crs}")
    return lines + tail


def _draw_wrapped(layout, context, text: str, icon: str = "NONE", active: bool = True) -> None:
    """``text`` on as many label lines as the sidebar's width needs (Blender's labels do not wrap)."""
    import textwrap
    region = getattr(context, "region", None)
    width = getattr(region, "width", 0) or 300
    scale = (context.preferences.system.ui_scale if context.preferences else 0.0) or 1.0   # 0 in background mode
    chars = max(16, int((width - 60 * scale) / (5.6 * scale)))
    col = layout.column(align=True)
    col.active = active
    for i, line in enumerate(textwrap.wrap(text, chars) or [""]):
        col.label(text=line, icon=icon if i == 0 else ("BLANK1" if icon != "NONE" else "NONE"))


def _sidebar_chars(context) -> int:
    """About how many characters of label text fit across the sidebar."""
    region = getattr(context, "region", None)
    width = getattr(region, "width", 0) or 300
    scale = (context.preferences.system.ui_scale if context.preferences else 0.0) or 1.0   # 0 in background mode
    return max(16, int((width - 30 * scale) / (5.8 * scale)))


_SUMMARY_SHARE = 0.72        # of the width, for Location's summary beside its Change… button


def _split_summary(context, text: str, share: float = 1.0) -> tuple:
    """(first line, further lines) of a summary: what fits in ``share`` of the width on the first line (a
    button takes the rest), the rest under it, cut at " · " where it can be."""
    import textwrap
    full = _sidebar_chars(context)
    first_room = max(10, int(full * share) - 1)
    parts = text.split(" · ")
    first = parts.pop(0)
    while parts and len(first) + 3 + len(parts[0]) <= first_room:
        first += " · " + parts.pop(0)
    if len(first) > first_room:
        head = textwrap.wrap(first, first_room)
        first, parts = head[0], [" ".join(head[1:])] + parts if len(head) > 1 else parts
    rest, line = [], ""
    for part in parts:
        if line and len(line) + 3 + len(part) > full:
            rest.append(line)
            line = part
        else:
            line = f"{line} · {part}" if line else part
    if line:
        rest.append(line)
    return first, [w for r in rest for w in (textwrap.wrap(r, full) or [r])]


class OGC3D_OT_LocationInfo(Operator):
    """Where the scene is"""
    bl_idname = "ogc3dtiles.location_info"
    bl_label = "Location"
    bl_options = {"INTERNAL"}

    @classmethod
    def description(cls, context, properties):
        try:
            props = context.scene.ogc3dtiles
            return "\n".join(location_details(context.scene, props) + ["Click to change"])
        except Exception:                            # noqa: BLE001
            return "Where the scene is"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        props.location_edit = not props.location_edit
        return {"FINISHED"}


class OGC3D_PT_OriginPanel(_OGC3DSidebar, Panel):
    """Where is it? One line (its tooltip has the details); Change… holds the one choice and its settings."""
    bl_label = "Location"
    bl_idname = "OGC3D_PT_origin"
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = scene.ogc3dtiles
        text, alert = location_summary(scene, props)
        first, rest = _split_summary(context, text, share=_SUMMARY_SHARE)
        split = layout.split(factor=_SUMMARY_SHARE)
        left = split.row()
        left.alignment = "LEFT"
        left.alert = alert
        left.operator("ogc3dtiles.location_info", text=first, emboss=False, icon="ERROR" if alert else "NONE")
        split.prop(props, "location_edit", text="Change…", toggle=True)
        for line in rest:                            # a long line goes on, under the button
            more = layout.row()
            more.alignment = "LEFT"
            more.alert = alert
            more.operator("ogc3dtiles.location_info", text=line, emboss=False)
        if props.location_edit:
            _draw_location_choice(layout, context, props)


def _draw_location_choice(layout, context, props) -> None:
    from .. import scene_georef
    from ..hints import hint
    found = scene_georef.detect(context.scene)
    choice = props.location_choice
    col = layout.column(align=True)
    shown = (("GEOREF",) if found is not None else ()) + ("AUTO", "SEARCH", "CUSTOM")
    if choice not in shown:                          # Keep / Dataset, chosen under More
        shown += (choice,)
    for ident in shown:
        _choice_button(col, props, ident)
    body = layout.column()
    if choice == "GEOREF":
        what, problem = scene_georef.status(context.scene, props)
        hint(body, f"Set by {found.source}" if found is not None else "")
        if problem:
            err = body.column()
            err.alert = True
            _draw_wrapped(err, context, f"Not used: {problem}", "ERROR")
        head, sub = body.panel("ogc3d_location_details", default_closed=True)
        head.label(text="Details")
        if sub is not None:
            for line in scene_georef.details(context.scene, props):
                _draw_wrapped(sub, context, line, active=False)
    elif choice == "AUTO":
        body.prop(props, "origin_reuse_km", text="Keep Within (km)")
    elif choice == "SEARCH":
        row = body.row(align=True)
        row.prop(props, "place_query", text="", icon="VIEWZOOM")
        row.operator("ogc3dtiles.place_search", text="", icon="FILE_REFRESH")
        if _places:
            box = body.box()
            c = box.column(align=True)
            for i, pl in enumerate(_places):
                op = c.operator("ogc3dtiles.place_pick", text=pl["label"],
                                depress=pl["label"] == props.origin_place)
                op.index = i
        if props.place_status:
            hint(body, props.place_status)
    elif choice == "DATASET":
        body.prop(props, "origin_dataset", text="", icon="EMPTY_SINGLE_ARROW")
        if props.place_status:
            hint(body, props.place_status)
        _draw_pending(body, context.scene, dataset=True)
    elif choice == "CUSTOM":
        _draw_enter_coordinates(body, context, props)
    if choice != "GEOREF" and scene_georef.note(context.scene):
        _draw_wrapped(body, context, "Not written as the scene's georeference: " + scene_georef.note(context.scene),
                      active=False)
    head, more = layout.panel("ogc3d_location_more", default_closed=True)
    head.label(text="More")
    if more is not None:
        c = more.column(align=True)
        _choice_button(c, props, "DATASET")
        more.prop(props, "origin_show_as", text="Show As")
        if props.origin_show_as == "EPSG" or props.origin_entry_in == "EPSG":
            more.prop(props, "origin_epsg", text="EPSG")
        from ..tileset.props import show_projection
        proj, crs, why = show_projection(props)
        if crs and proj is None:
            hint(more, "A CRS needs pyproj" if "pyproj" in why else f"{crs}: {why}"[:60])
        sub = more.row()
        sub.enabled = props.origin_valid
        sub.operator("ogc3dtiles.origin_reset", text="Reset Origin")
        if props.origin_valid and not is_local_origin(props):
            more.operator("ogc3dtiles.sun_from_origin", icon="LIGHT_SUN")     # upstream 9d576c3
        _draw_cursor(more, context, props)


def _draw_enter_coordinates(layout, context, props) -> None:
    from ..hints import hint
    from ..tileset.props import entry_projection
    layout.prop(props, "origin_entry_in", text="In")
    if props.origin_entry_in == "EPSG":
        layout.prop(props, "origin_epsg", text="EPSG")
    proj, crs = entry_projection(props)
    if crs and proj is None:
        hint(layout, "A CRS needs pyproj: latitude / longitude only")
    elif props.origin_entry_in == "EPSG" and not crs:
        hint(layout, "Type an EPSG code")
    layout.prop(props, "origin_text", text="",
                placeholder=(f"Paste E, N[, height] in {crs}" if proj is not None
                             else "Paste latitude, longitude[, height]"))
    if props.origin_text_status:
        if props.origin_text_status.startswith("Not set"):
            err = layout.column()
            err.alert = True
            _draw_wrapped(err, context, props.origin_text_status, "ERROR")
        else:
            _draw_wrapped(layout, context, props.origin_text_status, active=False)
    _draw_pending(layout, context.scene, dataset=False)
    head, body = layout.panel("ogc3d_location_exact", default_closed=True)
    head.label(text="Exact Values")
    if body is not None:
        col = body.column()
        if proj is not None:
            col.prop(props, "origin_easting", text="Easting")
            col.prop(props, "origin_northing", text="Northing")
        else:
            col.prop(props, "origin_lat_text", text="Latitude °")
            col.prop(props, "origin_lon_text", text="Longitude °")
        col.prop(props, "origin_height_text", text="Height (Ellipsoid) m")


def _choice_button(layout, props, ident: str) -> None:
    """One Location choice, as a button that asks first when the choice moves the origin (origin_change)."""
    from ..tileset.props import LOCATION_CHOICES
    name = next(n for k, n, _d, _v in LOCATION_CHOICES if k == ident)
    op = layout.operator("ogc3dtiles.location_choose", text=name, depress=props.location_choice == ident)
    op.choice = ident


def _draw_pending(layout, scene, dataset: bool) -> None:
    """Move Origin Here… for coordinates or a dataset held until the move is confirmed."""
    p = origin_change.pending(scene)
    if p is None or bool(p.get("dataset")) != dataset:
        return
    row = layout.row(align=True)
    row.operator("ogc3dtiles.origin_apply", text="Move Origin Here…", icon="CHECKMARK")
    row.operator("ogc3dtiles.origin_cancel", text="", icon="X")


def _draw_cursor(layout, context, props) -> None:
    """The 3D cursor on the Earth (Location > More)."""
    from ..hints import hint
    scene = context.scene
    try:
        from ..tileset.traversal import blender_to_ecef
        lat, lon, h = origin_lla(props)
        x, y, z = blender_to_ecef(tuple(scene.cursor.location), lat, lon, h)
        clat, clon, ch = ecef_to_geodetic(x, y, z)
    except Exception:                                # noqa: BLE001
        return
    hint(layout, "Axes: East = X, North = Y, Up = Z")
    if props.origin_valid:
        hint(layout, f"3D Cursor: {clat:.6f}°, {clon:.6f}°, {ch:.1f} m")


class OGC3D_PT_AppearancePanel(_OGC3DSidebar, Panel):
    """How does it look? Sections by what they change; each has Edit Nodes for its node group."""
    bl_label = "Appearance"
    bl_idname = "OGC3D_PT_appearance"
    bl_order = 2
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        from .. import materials as _materials
        _materials.draw_looks(self.layout, context.scene.ogc3dtiles)


class _AppearanceSection(_OGC3DSidebar):
    bl_parent_id = "OGC3D_PT_appearance"
    bl_options = {"DEFAULT_CLOSED"}


class OGC3D_PT_MaterialsPanel(_AppearanceSection, Panel):
    """Light and shading of every tile: the shared shader (Relight), faces, X-ray, a tile's own material."""
    bl_label = "Shading"
    bl_idname = "OGC3D_PT_materials"
    bl_order = 0

    def draw(self, context):
        from .. import materials as _materials
        props = context.scene.ogc3dtiles
        _materials.draw_panel(self.layout, props)
        self.layout.prop(props, "tile_shaders")


class OGC3D_PT_PointsPanel(_AppearanceSection, Panel):
    """How point clouds and splats are drawn, and how large."""
    bl_label = "Points"
    bl_idname = "OGC3D_PT_points"
    bl_order = 1

    def draw(self, context):
        layout = self.layout
        any_tile, points = _tile_kinds()
        if any_tile and not points:       # meshes only: the point settings wait for a point cloud
            row = layout.row()
            row.active = False
            hint(row, "Shown once point cloud tiles are loaded")
            return
        _draw_points(layout, context.scene.ogc3dtiles)


class OGC3D_PT_MetadataPanel(_AppearanceSection, Panel):
    """Colour tiles by a property, the elevation, the tile or the tileset; voxels."""
    bl_label = "Color by Data"
    bl_idname = "OGC3D_PT_metadata"
    bl_order = 2
    bl_ui_units_x = 17

    def draw(self, context):
        from .. import materials as _materials
        _materials.draw_metadata_panel(self.layout, context.scene.ogc3dtiles)


class OGC3D_PT_CompositorPanel(_AppearanceSection, Panel):
    """The compositor look (the beauty compositor): edges, ambient occlusion, haze, grade; the atmosphere
    preset."""
    bl_label = "Compositor Look"
    bl_idname = "OGC3D_PT_compositor"
    bl_order = 3

    def draw(self, context):
        from .. import compositor as _compositor
        _compositor.draw_panel(self.layout, context.scene.ogc3dtiles)


class OGC3D_PT_DisplayPanel(_AppearanceSection, Panel):
    """One Geometry Nodes graph on every tile, for power users."""
    bl_label = "Geometry Graph"
    bl_idname = "OGC3D_PT_display"
    bl_order = 4

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        from .. import node_rows
        node_rows.draw(layout, props, "tile_geometry", "On Every Tile", "GEOMETRY")
        layout.operator_menu_enum("ogc3dtiles.geometry_demo", "demo", text="Demo Graphs",
                                  icon="GEOMETRY_NODES")


def _draw_points(layout, props) -> None:
    layout.prop(props, "point_display", text="Draw As")
    layout.prop(props, "point_radius_mode", text="Radius")
    if props.point_radius_mode == "UNIFORM":
        layout.prop(props, "point_radius", text="Radius m")
    elif props.point_radius_mode == "ADAPTIVE":
        layout.prop(props, "point_scale", text="Point Scale")
        row = layout.row(align=True)
        row.prop(props, "point_adapt_min_px", text="Min px")
        row.prop(props, "point_adapt_max_px", text="Max px")
    elif props.point_radius_mode == "SCREEN":
        row = layout.row(align=True)
        row.prop(props, "point_px", text="Pixels")
        row.prop(props, "point_px_min_m", text="Min m")
        row.prop(props, "point_px_max_m", text="Max m")
    else:
        layout.prop(props, "point_scale", text="Point Scale")
    if props.point_radius_mode in {"ADAPTIVE", "AUTO"}:
        layout.prop(props, "point_adaptive")
    if _any_splats():
        from ..io import SPLATS_NODEGROUP, splats_supported
        row = layout.row(align=True)
        row.label(text=("Gaussian splat tiles: native 3DGS point clouds" if splats_supported()
                        else "Splat tiles shown as points (Blender 5.3+ renders splats)"),
                  icon="OUTLINER_OB_POINTCLOUD" if splats_supported() else "INFO")
        _group_button(row, SPLATS_NODEGROUP)
    if props.point_display == "MESH":
        hint(layout, "Solid mode: Shading → Color → Attribute")
    elif props.point_display == "DISCS":
        hint(layout, "Discs follow glTF normals, else face the view")
    else:
        hint(layout, "Colours: Material Preview, Rendered")
    layout.operator("ogc3dtiles.open_nodes", text="Edit Nodes", icon="NODETREE").kind = "POINTS"


class OGC3D_PT_PhasesPanel(_OGC3DSidebar, Panel):
    bl_label = "Phases (beta)"
    bl_idname = "OGC3D_PT_phases"
    bl_category = "Phases"      # its own tab: drawing phases is not 3D Tiles streaming
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return addon_pref("beta_phases", False)

    def draw_header(self, context):
        self.layout.label(text="", icon="TIME")

    def draw(self, context):
        phases.draw_panel(self.layout, context)


class OGC3D_PT_RenderPanel(_OGC3DSidebar, Panel):
    """What do I take away? Which camera the tiles are loaded for, Freeze and export, renders that wait for
    the tiles."""
    bl_label = "Render & Export"
    bl_idname = "OGC3D_PT_render"
    bl_order = 3
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        _draw_view_source(layout, props)     # the viewport's status line says "for <camera>" when not the viewport
        layout.separator()
        row = layout.row(align=True)
        row.operator("ogc3dtiles.freeze_tiles", icon="FREEZE", text="Freeze")
        row.operator("ogc3dtiles.export_frozen", icon="EXPORT", text="Export Frozen")
        layout.operator("ogc3dtiles.tileset_copy", icon="DUPLICATE", text="Copy Tileset Files into Project")
        layout.separator()
        layout.prop(props, "render_converge_cli", text="Wait for Tiles in Blender Renders")
        col = layout.column(align=True)
        col.prop(props, "render_warmup_s", text="Warm-up s (First Frame)")
        col.prop(props, "render_settle_s", text="Settle s (Every Frame)")
        col.prop(props, "render_max_wait_s", text="Max Wait s")
        layout.operator("ogc3dtiles.render_converged", icon="RENDER_ANIMATION",
                        text="Render Converged Animation")
        prog = _state.get("render_progress")
        if prog:
            hint(layout, prog)


class OGC3D_PT_AdvancedPanel(_OGC3DSidebar, Panel):
    """Rare scene-wide settings, at the bottom of Tilesets: tile outlines, relation lines, the pure Python
    traversal; the per machine ones are in the preferences."""
    bl_label = "Advanced"
    bl_idname = "OGC3D_PT_advanced"
    bl_parent_id = "OGC3D_PT_main"
    bl_order = 99
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        col = layout.column(align=True)
        col.prop(props, "tile_bounds", text="Tile Outlines")
        if props.tile_bounds != "OFF":
            row = col.row(align=True)
            row.prop(props, "tile_bounds_random", text="", icon="COLOR")
            if not props.tile_bounds_random:
                row.prop(props, "tile_bounds_color", text="")
            row.prop(props, "tile_bounds_width", text="Width")
            row.prop(props, "tile_bounds_depth", text="", icon="HIDE_ON")
        layout.prop(props, "hide_relation_lines", text="Hide Relation Lines")
        if _python_backend_in_use(context):     # the pure Python traversal only
            col = layout.column(align=True)
            col.label(text="Python Backend")
            row = col.row(align=True)
            row.prop(props, "foveated_cone", text="Foveation Cone")
            row.prop(props, "foveated_relaxation", text="Edge Coarsening")
            col.prop(props, "detail_falloff", text="Detail Falloff m")
            col.prop(props, "load_distance", text="Max Distance m")
        if props.cesium_ion_token:              # older files: the default token is in the preferences now
            layout.prop(props, "cesium_ion_token", text="Scene ion Token (Older Files)")
            layout.operator("ogc3dtiles.key_to_prefs", icon="PREFERENCES").source = "SCENE_ION"
        _prefs_button(layout)


class OGC3D_OT_RenderConverged(Operator):
    """Render the frame range from the scene camera, waiting before each frame
    until the tile queue is empty and nothing changed for 'Settle time'
    (or 'Max wait' passed).  Streams for the scene camera while it runs."""
    bl_idname = "ogc3dtiles.render_converged"
    bl_label = "Render Converged Animation"
    bl_options = {"REGISTER"}

    _timer = None

    def invoke(self, context, event):
        scene = context.scene
        props = scene.ogc3dtiles
        if scene.camera is None:
            self.report({"ERROR"}, "No scene camera")
            return {"CANCELLED"}
        if not props.is_streaming:
            with context.temp_override(window=context.window, area=context.area, region=context.region):
                if "FINISHED" not in bpy.ops.ogc3dtiles.start_stream():
                    self.report({"ERROR"}, "Streaming could not start")
                    return {"CANCELLED"}
        self._prev_source = props.view_source
        self._prev_frame = scene.frame_current
        self._prev_filepath = scene.render.filepath
        props.view_source = "CAMERA"
        self._frames = list(range(scene.frame_start, scene.frame_end + 1, max(scene.frame_step, 1)))
        self._i = 0
        self._done = 0
        self._goto(scene, self._frames[0])
        self._timer = context.window_manager.event_timer_add(0.1, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def _goto(self, scene, frame):
        scene.frame_set(frame)
        now = time.monotonic()
        self._t_frame = now
        self._min_wait = scene.ogc3dtiles.render_warmup_s if self._i == 0 else 0.0
        _state["last_change_t"] = now
        _state["last_tick_t"] = 0.0
        _state["render_progress"] = f"frame {frame}: waiting for tiles"

    def modal(self, context, event):
        scene = context.scene
        props = scene.ogc3dtiles
        if event.type == "ESC" or not props.is_streaming:
            self._finish(context, cancelled=True)
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        now = time.monotonic()
        waited = now - self._t_frame
        ticked = _state.get("last_tick_t", 0.0) > self._t_frame
        quiet = now - _state.get("last_change_t", now)
        clip_pending = any(st.get("clip_dirty_t") is not None or st.get("clip_todo")
                           for st in _state["streams"].values())
        converged = (ticked and _state.get("pending_total", 1) == 0 and not clip_pending
                     and quiet >= props.render_settle_s
                     and waited >= max(props.render_settle_s, self._min_wait))
        if not converged and waited < props.render_max_wait_s:
            stage = "warm-up" if waited < self._min_wait else "settling"
            _state["render_progress"] = (f"frame {scene.frame_current}: {stage}, queue "
                                         f"{_state.get('pending_total', '?')}, quiet {quiet:.1f} s")
            return {"PASS_THROUGH"}
        frame = self._frames[self._i]
        path = scene.render.frame_path(frame=frame)
        scene.render.filepath = path
        _state["render_progress"] = f"frame {frame}: rendering"
        try:
            bpy.ops.render.render("EXEC_DEFAULT", write_still=True)
        except Exception as e:                       # noqa: BLE001
            self.report({"ERROR"}, f"Render failed at frame {frame}: {e}")
            self._finish(context, cancelled=True)
            return {"CANCELLED"}
        finally:
            scene.render.filepath = self._prev_filepath
        self._done += 1
        print(f"[3DTiles] rendered frame {frame} after {waited:.1f} s -> {path}")
        self._i += 1
        if self._i >= len(self._frames):
            self._finish(context, cancelled=False)
            self.report({"INFO"}, f"Rendered {self._done} frames")
            return {"FINISHED"}
        self._goto(scene, self._frames[self._i])
        return {"PASS_THROUGH"}

    def _finish(self, context, cancelled):
        scene = context.scene
        props = scene.ogc3dtiles
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        props.view_source = self._prev_source
        scene.render.filepath = self._prev_filepath
        scene.frame_set(self._prev_frame)
        _state["render_progress"] = (f"cancelled after {self._done} frames" if cancelled
                                     else f"done: {self._done} frames")


class OGC3D_OT_OpenNodes(Operator):
    """Show the add-on's node tree in a node editor (an existing one, or a new
    one split off the 3D viewport) so it can be edited by hand"""
    bl_idname = "ogc3dtiles.open_nodes"
    bl_label = "Open in Node Editor"

    kind: bpy.props.EnumProperty(items=[
        ("RELIGHT", "Relight shader group", "'OGC3D Relight' shader node group"),
        ("COMPOSITOR", "Beauty compositor", "'OGC3D Beauty' compositor tree"),
        ("POINTS", "Point display nodes", "Geometry Nodes group of the current point display mode"),
        ("GEOMETRY", "Tile geometry nodes", "'OGC3D Tile Geometry' group applied to every tile"),
        ("METADATA", "Metadata color nodes", "'OGC3D Metadata' shader group: the Color Ramp "
                                             "of number columns, the palette of classes"),
        ("TILE", "A tile's material", "Material of the active tile, else of the first tile "
                                      "found: its texture, then the shared groups in a row"),
        ("NAMED", "Node group", "The node group named in 'group'"),
        ("VOXEL", "Voxel lookup nodes", "'OGC3D Voxel Lookup' shader group: colors a surface "
                                        "from the voxel tiles around it"),
    ], default="RELIGHT")
    group: bpy.props.StringProperty(options={"HIDDEN"})

    def execute(self, context):
        from .. import materials as _materials
        from .. import compositor as _compositor
        from ..io import _GROUP_FOR_MODE
        props = context.scene.ogc3dtiles
        if self.kind == "TILE":
            return self._open_tile_material(context)
        if self.kind == "NAMED":
            ng = bpy.data.node_groups.get(self.group)
            ui_type = ng.bl_idname if ng is not None else ""
        elif self.kind == "VOXEL":
            from .. import voxel_lookup
            ng = voxel_lookup.ensure_group()
            ui_type = "ShaderNodeTree"
        elif self.kind == "METADATA":
            _materials.update_metadata_group(context.scene)
            ng = bpy.data.node_groups.get(_materials.META_GROUP)
            ui_type = "ShaderNodeTree"
        elif self.kind == "RELIGHT":
            ng = bpy.data.node_groups.get(_materials.GROUP_NAME)
            if ng is None:
                _materials.ensure_relight_group()
                ng = bpy.data.node_groups.get(_materials.GROUP_NAME)
            ui_type = "ShaderNodeTree"
        elif self.kind == "COMPOSITOR":
            ng = bpy.data.node_groups.get(_compositor.TREE_NAME)
            if ng is None:
                props.comp_enabled = False
                props.comp_enabled = True
                ng = bpy.data.node_groups.get(_compositor.TREE_NAME)
            ui_type = "CompositorNodeTree"
        elif self.kind == "GEOMETRY":
            from ..io import ensure_tile_geometry_group
            ng = ensure_tile_geometry_group()
            if not props.tile_geometry:
                props.tile_geometry = True
            ui_type = "GeometryNodeTree"
        else:
            ng = bpy.data.node_groups.get(_GROUP_FOR_MODE.get(props.point_display, "OGC3D Points"))
            if ng is None:
                self.report({"WARNING"}, "No point tile loaded yet (the group is created with the first one)")
                return {"CANCELLED"}
            ui_type = "GeometryNodeTree"
        if ng is None:
            self.report({"ERROR"}, "Node tree not available")
            return {"CANCELLED"}
        area = _node_editor_area(context, ui_type)
        if area is None:
            self.report({"ERROR"}, "Could not open a node editor")
            return {"CANCELLED"}
        space = area.spaces.active
        try:
            if ui_type == "ShaderNodeTree":
                space.shader_type = "OBJECT"
            space.pin = True
            space.node_tree = ng
        except Exception as e:                       # noqa: BLE001
            self.report({"WARNING"}, f"Editor opened, select the tree by hand ({e})")
        area.tag_redraw()
        _view_all_nodes(context, area)
        return {"FINISHED"}


def _open_tile_material(self, context):
    from .. import materials as _materials

    def usable(o):
        return (o is not None and o.type == "MESH" and o.data is not None
                and any(m is not None and m.use_nodes for m in o.data.materials)
                and _materials._is_tile_object(o))
    layer = context.view_layer
    obj = layer.objects.active if usable(layer.objects.active) else next(
        (o for o in layer.objects if usable(o) and o.visible_get()), None)
    if obj is None:
        self.report({"WARNING"}, "No tile with a material in the scene yet")
        return {"CANCELLED"}
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    layer.objects.active = obj
    from ..node_layout import arrange
    for m in obj.data.materials:        # generated per tile: nobody's hand layout to keep
        if m is not None and m.node_tree is not None:
            arrange(m.node_tree)
    area = _node_editor_area(context, "ShaderNodeTree")
    if area is None:
        self.report({"ERROR"}, "Could not open a node editor")
        return {"CANCELLED"}
    space = area.spaces.active
    space.shader_type = "OBJECT"
    space.pin = False                   # follows the active object: this tile
    area.tag_redraw()
    _view_all_nodes(context, area)
    self.report({"INFO"}, f"Material of tile '{obj.name}'")
    return {"FINISHED"}


OGC3D_OT_OpenNodes._open_tile_material = _open_tile_material


class OGC3D_OT_NodesReset(Operator):
    """Reset a shared node group to the add-on's default nodes, or delete it"""
    bl_idname = "ogc3dtiles.nodes_reset"
    bl_label = "Node Group"
    bl_options = {"REGISTER", "UNDO"}

    kind: bpy.props.EnumProperty(items=[
        ("GEOMETRY", "Tile geometry nodes", ""), ("RELIGHT", "Relight shader group", ""),
        ("COMPOSITOR", "Beauty compositor", ""), ("METADATA", "Metadata color nodes", ""),
    ], default="GEOMETRY", options={"HIDDEN"})
    action: bpy.props.EnumProperty(items=[
        ("RESET", "Reset to default", "Replace the group's nodes with the add-on's defaults; "
                                      "hand edits are lost. Tiles keep using it"),
        ("DELETE", "Delete group", "Switch it off and remove the node group from the file"),
    ], default="RESET")

    _TOGGLE = {"GEOMETRY": "tile_geometry", "RELIGHT": "auto_relight",
               "COMPOSITOR": "comp_enabled", "METADATA": "meta_color"}

    def execute(self, context):
        from .. import compositor as _compositor
        from .. import io as _io
        from .. import materials as _materials
        scene = context.scene
        props = scene.ogc3dtiles
        name = {"GEOMETRY": _io.TILE_GEOMETRY_GROUP, "RELIGHT": _materials.GROUP_NAME,
                "COMPOSITOR": _compositor.TREE_NAME, "METADATA": _materials.META_GROUP}[self.kind]
        toggle = self._TOGGLE[self.kind]
        if self.action == "DELETE":
            if getattr(props, toggle):
                setattr(props, toggle, False)
            ng = bpy.data.node_groups.get(name)
            if ng is not None:
                bpy.data.node_groups.remove(ng)
            self.report({"INFO"}, f"'{name}' deleted")
            return {"FINISHED"}
        if self.kind == "GEOMETRY":
            _io.reset_tile_geometry_group()
        elif self.kind == "RELIGHT":
            _materials.reset_relight_group()
        elif self.kind == "METADATA":
            _materials.reset_metadata_group(scene)
        else:
            _compositor.build_beauty_tree(scene)
            _compositor.set_enabled(context, props.comp_enabled)
        self.report({"INFO"}, f"'{name}' reset to default")
        return {"FINISHED"}


def _node_editor_area(context, ui_type):
    """An existing node editor on this screen, else the 3D viewport split in
    two (bottom 45 % becomes the node editor)."""
    screen = context.screen
    for area in screen.areas:
        if area.type == "NODE_EDITOR":
            area.ui_type = ui_type
            return area
    view = context.area if context.area and context.area.type == "VIEW_3D" else None
    if view is None:
        view = next((a for a in screen.areas if a.type == "VIEW_3D"), None)
    if view is None:
        return None
    before = {a.as_pointer() for a in screen.areas}
    region = next((r for r in view.regions if r.type == "WINDOW"), None)
    try:
        with context.temp_override(area=view, region=region):
            bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.45)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] area split failed: {e}")
        return None
    new = next((a for a in screen.areas if a.as_pointer() not in before), None)
    if new is None:
        return None
    new.type = "NODE_EDITOR"
    new.ui_type = ui_type
    return new


def _view_all_nodes(context, area):
    def _later():
        try:
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            with context.temp_override(area=area, region=region):
                bpy.ops.node.view_all()
        except Exception:
            pass
        return None
    try:
        bpy.app.timers.register(_later, first_interval=0.1)
    except Exception:
        pass


# ── Registration ──────────────────────────────────────────────────────────────
_classes = [
    OGC3D_OT_SaveLoadTimeline,
    OGC3D_OT_OpenNodes,
    OGC3D_OT_NodesReset,
    OGC3D_OT_RenderConverged,
    OGC3D_OT_TilesetAdd,
    OGC3D_OT_TilesetRemove,
    OGC3D_OT_OverlayAdd,
    OGC3D_OT_OverlayRemove,
    OGC3D_UL_Overlays,
    OGC3D_OT_ClipAdd,
    OGC3D_OT_ClipRemove,
    OGC3D_UL_ClipPolygons,
    OGC3D_OT_StartStream,
    OGC3D_OT_StopStream,
    OGC3D_OT_OriginReset,
    OGC3D_OT_PlaceSearch,
    OGC3D_OT_PlacePick,
    OGC3D_OT_RelationLines,
    OGC3D_OT_ClearTiles,
    OGC3D_OT_MatchHeights,
    OGC3D_OT_ColorMatch,
    OGC3D_OT_ColorReset,
    OGC3D_OT_ReloadTiles,
    OGC3D_OT_ClearCache,
    OGC3D_OT_ModalStream,
    OGC3D_UL_Tilesets,
    # Location (first: where the scene is)
    OGC3D_OT_LocationInfo,
    *origin_change.classes,
    OGC3D_PT_OriginPanel,
    # Tilesets and its sections (the selected tileset's, then Advanced)
    OGC3D_PT_MainPanel,
    OGC3D_PT_Overlays,
    OGC3D_PT_Markers,
    OGC3D_PT_Clipping,
    OGC3D_PT_ColorCorrection,
    OGC3D_PT_TerrainBlend,
    OGC3D_PT_TilesetOptions,
    OGC3D_PT_AdvancedPanel,
    # Appearance (Globe Navigation registers itself as its last section)
    OGC3D_PT_AppearancePanel,
    OGC3D_PT_MaterialsPanel,
    OGC3D_PT_PointsPanel,
    OGC3D_PT_MetadataPanel,
    OGC3D_PT_CompositorPanel,
    OGC3D_PT_DisplayPanel,
    # Render & Export
    OGC3D_PT_RenderPanel,
    # the Phases tab
    OGC3D_PT_PhasesPanel,
    phases.OGC3D_OT_PhasesBuild,
    phases.OGC3D_OT_PhaseFromStrokes,
]


EYE_TIMER_S = 0.15


def _eye_tick():
    """Screen / adaptive point sizes depend on the eye position: while a
    stream runs the tick refreshes it, otherwise this timer does (navigating a
    stopped scene, or a .blend reopened later)."""
    try:
        if bpy.app.background:
            return None
        scene = bpy.context.scene
        props = getattr(scene, "ogc3dtiles", None)
        if props is None or props.is_streaming:
            return EYE_TIMER_S
        _update_view(scene, props)
    except Exception:          # noqa: BLE001 — no window / context during file load
        pass
    return EYE_TIMER_S


def register():
    _refresh_cesium_status()
    for cls in _classes:
        bpy.utils.register_class(cls)
    from . import extras, viewport_status
    extras.register()
    viewport_status.register()
    if not bpy.app.background and not bpy.app.timers.is_registered(_eye_tick):
        bpy.app.timers.register(_eye_tick, first_interval=1.0, persistent=True)
    if _clip_depsgraph_watch not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_clip_depsgraph_watch)
    if _clip_frame_change not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_clip_frame_change)
    if _render_converge not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_render_converge)
    for h in (bpy.app.handlers.render_complete, bpy.app.handlers.render_cancel):
        if _render_release not in h:
            h.append(_render_release)
    if not bpy.app.background and not bpy.app.timers.is_registered(_render_handoff_tick):
        bpy.app.timers.register(_render_handoff_tick, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_eye_tick):
        bpy.app.timers.unregister(_eye_tick)
    if _clip_depsgraph_watch in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_clip_depsgraph_watch)
    if _clip_frame_change in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_clip_frame_change)
    if _render_converge in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_render_converge)
    for h in (bpy.app.handlers.render_complete, bpy.app.handlers.render_cancel):
        if _render_release in h:
            h.remove(_render_release)
    if bpy.app.timers.is_registered(_render_handoff_tick):
        bpy.app.timers.unregister(_render_handoff_tick)
    for st in _state["streams"].values():
        dm = st.get("download_mgr")
        if dm:
            try:
                dm.shutdown()
            except Exception:
                pass
    from . import extras, viewport_status
    viewport_status.unregister()
    extras.unregister()
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
