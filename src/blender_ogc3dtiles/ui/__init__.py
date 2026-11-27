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
import re
import time
import uuid

import bpy
from bpy.types import Operator, Panel, UIList

from .. import phases
from ..camera import CesiumCameraAdapter
from ..io import (
    addon_pref,
    DiskCache,
    TileDownloadManager,
    default_cache_dir,
    ensure_collection,
    ensure_root_empty,
    eye_ok,
    http_get,
    build_tile_from_payload,
    build_voxel_lookup,
    build_voxel_volume,
    import_glb_file,
    pool_recycle,
    tile_object,
    remove_tiles,
    set_tile_visible,
    tile_world_matrix,
)
from ..tileset.backend import PythonBackend, make_backend, probe_cesium
from ..tileset import budget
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
PENDING_SEL_S = 0.1         # while tiles load: at most this long between cesium-native updates
EVICT_PERIOD_S = 2.0
EVICT_GRACE_S = 10.0       # never evict something the traversal wanted recently
RETRY_AFTER_S = 5.0
START_RETRY_S = 15.0       # re-try a tileset whose start failed (bad URL, offline …)

# ── Cached backend probe ──────────────────────────────────────────────────────
_cesium_status: tuple = (False, "Not checked yet")


def _refresh_cesium_status():
    global _cesium_status
    _cesium_status = probe_cesium()


# ── Stream state ──────────────────────────────────────────────────────────────
class _Rec:
    __slots__ = ("holder", "data", "last_wanted", "visible", "tile", "count", "ecef", "hidden_t", "parked", "stats")

    def __init__(self, holder, data, tile=None):
        self.hidden_t = time.monotonic()    # hidden since (a tile is built hidden)
        self.parked = False                 # hidden for long: out of the depsgraph (see "parking")
        self.count = -1         # points + vertices, counted when the cap first needs it
        self.stats = None       # (faces, vertices, points, {image name: pixels}) for the Statistics table
        self.ecef = None        # holder matrix in ECEF, float64: globe navigation places the tile again from it
        self.holder = holder
        self.data = data
        self.last_wanted = time.monotonic()
        self.visible = False
        self.tile = tile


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


def _offline_blocked(items) -> list:
    """Names of the entries that need the internet while Blender's Allow Online Access is off ([] when on)."""
    from .. import online
    if online.allowed():
        return []
    from .. import aggregate
    out = []
    for _i, it in items:
        kind = getattr(it, "kind", "TILESET")
        server = ""
        if kind == "AGGREGATE":
            server = aggregate._server(_addon_pref_text("aggregate_server"))
            fallback = _addon_pref_text("aggregate_fallback")
            if online.is_remote(server) and fallback and not online.is_remote(aggregate._server(fallback))                     and aggregate.alive(fallback):
                server = aggregate._server(fallback)         # the desktop app on this computer answers
        overlays = [(o.kind, o.url) for o in it.overlays if o.enabled] if getattr(it, "use_overlays", False) else []
        if online.needs_online(kind, "" if kind in ("GLOBE", "PLANE", "AGGREGATE") else (it.url or ""), overlays, server):
            out.append(it.name or kind)
    return out


def _addon_pref_text(name: str) -> str:
    try:
        return str(getattr(_get_prefs(bpy.context), name, "") or "")
    except Exception:                                # noqa: BLE001
        return ""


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
    if kind == "PLANE":                              # the plane's settings: a change starts it again
        from .plane import entry_url
        return entry_url(item)
    if kind == "AGGREGATE":
        from .. import aggregate
        from ..io import addon_pref
        value = item.url.strip()
        if value.startswith("//") and not value.startswith("///"):
            value = bpy.path.abspath(value)
        main = addon_pref("aggregate_server", aggregate.DEFAULT_SERVER)
        # on Start: the fallback (the desktop app on this computer) when the server does not answer
        server = aggregate.pick_server(main, addon_pref("aggregate_fallback", aggregate.FALLBACK_SERVER), probe=post)
        if post and server != aggregate._server(main):
            print(f"[3DTiles] 3dtiled server {aggregate._server(main)} does not answer: using {server}")
        u = aggregate.tileset_url(server, value, item.agg_params, post=post)
        if post and u:                               # the entry's count and breakdown, in the background
            from .. import aggregate_counts
            aggregate_counts.started(u, value)
            name = aggregate_counts.get_name(server, value)
            if name:
                from .extras import refresh_counts
                refresh_counts([{"kind": "AGGREGATE", "url": name, "agg_params": item.agg_params}], breakdown=True)
        return u or (f"aggregate:{value}" if value else "")   # not sent yet: Start sends it
    if kind == "ION":
        return f"ion://{item.ion_asset_id}" if item.ion_asset_id > 0 else ""
    return resolve_url(item.url)


def stream_url(item, post: bool = False) -> str:
    """What a stream of the entry loads: ``item_url``, and for a 3dtiled server's buildings its lean meshopt
    tiles, without what the scene does not read (aggregate.buildings_url: no normals, and no feature ids either
    while Read feature metadata is off). A 3dtiled aggregate with Pass stream settings to members asks the same
    of its members (aggregate.forward_url). Ticking Read feature metadata changes this URL, and a running stream of the
    buildings starts again with the feature ids (_sync_streams)."""
    url = item_url(item, post)
    kind = getattr(item, "kind", "TILESET")
    if kind == "AGGREGATE" and getattr(item, "agg_forward", False):
        from .. import aggregate
        props = getattr(getattr(item, "id_data", None), "ogc3dtiles", None)
        return aggregate.forward_url(url, bool(getattr(props, "read_metadata", False)),
                                     getattr(item, "agg_compression", "MESHOPT") == "MESHOPT",
                                     bool(getattr(item, "agg_lean", False)))
    if kind != "TILESET" or "/buildings/" not in url:
        return url
    from .. import aggregate
    props = getattr(getattr(item, "id_data", None), "ogc3dtiles", None)
    return aggregate.buildings_url(url, bool(getattr(props, "read_metadata", False)),
                                   (addon_pref("aggregate_server", ""), addon_pref("aggregate_fallback", "")))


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
    return item.ion_token.strip() or props.cesium_ion_token.strip()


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
            from .. import scatter, water
            scatter.reset()                         # its scatter and water settings are keyed by this id
            water.reset()
        specs.append({"uid": ov.uid, "kind": ov.kind, "url": ov.url, "key": ov.key,
                      "layer": ov.layer, "style": ov.style, "matrix_set": ov.matrix_set,
                      "image_format": ov.image_format, "min_level": ov.min_level,
                      "max_level": ov.max_level,
                      "detail_px": item.overlay_detail_px})
        if ov.kind == "GEOJSON":                    # how cesium-native draws the features (VectorStyle)
            specs[-1].update(color=tuple(float(v) for v in ov.geojson_color),
                             stroke=tuple(float(v) for v in ov.geojson_stroke), line_m=float(ov.line_width))
        if getattr(item, "kind", "") == "PLANE":    # an Image Plane: the overlay's footprint is wanted
            specs[-1]["plane"] = True
    return specs


def _overlay_alpha_lookup(props):
    table = {}
    for it in props.tilesets:
        for ov in it.overlays:
            if ov.uid:
                table[ov.uid] = float(ov.alpha) * float(it.overlay_opacity)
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
    freed = []
    for ev in events:
        if ev[0] == "free":
            freed.append(ev[1])                      # after the detaches of this batch, and in one go (below)
            continue
        key, uid = ev[1], ev[3]
        rec = tiles.get(key)
        obj = tile_object(rec.holder) if rec is not None else None
        if obj is None or obj.type != "MESH":
            if ev[0] == "attach":
                pending.setdefault(key, {})[uid] = ev
            else:
                pending.get(key, {}).pop(uid, None)
            continue
        rec.stats = None                             # the Statistics table counts its images again
        try:
            if ovl.apply_event(obj, ev, alpha_for, order_for):   # new nodes: the overlay is this tile's color,
                from .. import color_correct                      # corrected at once
                color_correct.new_tile(props, st, obj)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] overlay {ev[0]} failed on {key}: {e}")
    if freed:
        # rasters cesium-native dropped: one removal for all of them (each images.remove went through the file)
        from ..tileset.native_backend import RASTER_IMAGES     # few rasters ever became an Image (a clip mask):
        made = [n for n in freed if n in RASTER_IMAGES]        # no lookup by name for the others
        RASTER_IMAGES.difference_update(made)
        doomed = [im for im in (bpy.data.images.get(n) for n in made) if im is not None and im.users == 0]
        if doomed:
            bpy.data.batch_remove(doomed)
    return True


class OGC3D_OT_OverlayAdd(Operator):
    """Add a raster overlay to the selected tileset (applied on the next Start)"""
    bl_idname = "ogc3dtiles.overlay_add"
    bl_label = "Add Overlay"

    def execute(self, context):
        props = context.scene.ogc3dtiles
        if not (0 <= props.active_tileset < len(props.tilesets)):
            return {"CANCELLED"}
        new_overlay(props.tilesets[props.active_tileset])
        return {"FINISHED"}


def new_overlay(it):
    """An empty overlay at the end of an entry's list, made the active one."""
    ov = it.overlays.add()
    ov.uid = f"ov_{uuid.uuid4().hex[:8]}"
    ov.name = f"overlay {len(it.overlays)}"
    it.active_overlay = len(it.overlays) - 1
    return ov


def add_first_row(it, coll: str) -> None:
    """Raster overlays or Clipping ticked on an entry whose list is empty: one empty row to fill
    (props._first_row_later)."""
    if coll == "overlays":
        new_overlay(it)
    elif coll == "clip_polygons":
        it.clip_polygons.add()
        it.active_clip = len(it.clip_polygons) - 1
    for w in bpy.context.window_manager.windows:     # the sidebar shows the new row now, not on the next hover
        for a in w.screen.areas:
            if a.type == "VIEW_3D":
                a.tag_redraw()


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
    if boxes:                                        # the "keep" modes: boxes as outlines, tested in cesium-native
        from .. import clipping
        native = getattr(backend, "has_box_excluder", None)
        excluders, boxes = clipping.keep_box_excluders(item.clip_mode, item.uid, excluders, boxes,
                                                       native=bool(native and native()))
    excluders = list(excluders) + list(st.get("plane_ex_specs") or [])   # an Image Plane's footprints (plane)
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


def _max_wait_text(frame, props) -> str:
    n = _state.get("pending_total", "?")
    what = "before the view had settled" if n == 0 else f"with {n} tiles still loading"
    return f"[3DTiles] frame {frame}: Max wait ({props.render_max_wait_s:.0f} s) reached {what}, rendered as is"


def _render_converged(props, t0, min_wait, frame):
    """One check of a render's wait: True when the frame's tiles have loaded, or Max wait has passed."""
    now = time.monotonic()
    quiet = now - _state.get("last_change_t", now)
    clip_pending = any(st.get("clip_dirty_t") is not None or st.get("clip_todo")
                       for st in _state["streams"].values())
    if (_state.get("pending_total", 1) == 0 and not clip_pending and quiet >= props.render_settle_s
            and now - t0 >= max(props.render_settle_s, min_wait)):
        print(f"[3DTiles] frame {frame}: tiles loaded in {now - t0:.1f} s")
        return True
    if now - t0 >= props.render_max_wait_s:
        from .. import render_report
        render_report.note(frame, _state.get("pending_total"))
        print(_max_wait_text(frame, props))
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
        # Stop leaves its streams in _state without a backend: ticking them would start them again
        if bpy.app.background or not props.is_streaming or not any(
                st.get("backend") is not None for st in _state["streams"].values()):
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
        if not _state["streams"] or not props.is_streaming:   # none left, or stopped: never start one here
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
    if not _state.get("render_op"):                 # the operator reports its own frames when it ends
        from .. import render_report
        text = render_report.summary()
        if text:
            print(f"[3DTiles] render: {text}; those frames were rendered as is")


_render_release._bpy_persistent = True


def _render_begin(*_args):
    """A render starts: the Render panel's list of frames that reached Max wait is for this one. Render
    converged animation renders frame by frame, each a render of its own, and keeps its list."""
    if not _state.get("render_op"):
        from .. import render_report
        render_report.reset()


_render_begin._bpy_persistent = True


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
        before = root.get(clip_nodes.CFG_PROP)
        before = before.to_dict() if hasattr(before, "to_dict") else before
        st["clip_todo"] = clip_nodes.apply_to_tileset(root, cfg)
        if before != cfg:
            # the tiles built from now on take the clip nodes of this configuration from their template: the
            # templates (and the pool objects) made for the one before are dropped. A template made before the
            # volumes reached the root had every later tile add the volume nodes itself: 3.4 ms per material
            from ..io import clear_templates
            clear_templates()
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
    by_data = {}                                     # mesh or curve name -> the entries one of its objects clips
    for oname, its in watched.items():
        o = bpy.data.objects.get(oname)
        if o is not None and o.data is not None:
            by_data.setdefault(o.data.name, []).extend(its)
    for u in depsgraph.updates:
        idb = u.id
        name = getattr(idb, "name", None)
        if name not in watched and name not in roots and name not in by_data:
            continue                                 # a tile: nearly every update of a streaming step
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
            for it in by_data.get(name, ()):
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
        blanks = [cp for cp in it.clip_polygons if cp.obj is None]    # rows waiting for an object: filled first
        for o in sel or [None]:
            if o is not None and blanks:
                cp = blanks.pop(0)
            elif o is None and blanks:
                continue                                 # nothing selected and an empty row already there
            else:
                cp = it.clip_polygons.add()
            if o is not None:
                cp.obj = o
                if o.type == "MESH" and clipping.looks_like_box(len(o.data.vertices),
                                                                 len(o.data.polygons)):
                    cp.shape = "BOX"
        it.active_clip = next((i for i, cp in enumerate(it.clip_polygons) if cp.obj is None),
                              len(it.clip_polygons) - 1)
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


class OGC3D_OT_AllowOnlineAccess(Operator):
    """Turn on Preferences > System > Network > Allow Online Access: Blender's own switch for every add-on that uses the internet, not a setting of this add-on. Tilesets, overlays and place search on the internet need it. Turn it off again in the same place"""
    bl_idname = "ogc3dtiles.allow_online_access"
    bl_label = "Allow Online Access"

    def execute(self, context):
        import bpy as _bpy
        context.preferences.system.use_online_access = True
        if not _bpy.app.online_access:               # started with --offline-mode: the command line wins
            self.report({"WARNING"}, "Blender was started with --offline-mode: online access stays off this session")
            return {"CANCELLED"}
        for area in context.screen.areas if context.screen else []:
            area.tag_redraw()
        self.report({"INFO"}, "Preferences > System > Network > Allow Online Access is now on")
        return {"FINISHED"}


class OGC3D_OT_StartStream(Operator):
    """Start streaming all enabled tilesets"""
    bl_idname = "ogc3dtiles.start_stream"
    bl_label = "Start Streaming"
    bl_options = {"REGISTER"}

    confirmed: bpy.props.BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        """Ask first when this Start would write the scene's georeference over keys or objects
        already there."""
        from .. import scene_georef
        scene = context.scene
        conf = None
        if not scene.ogc3dtiles.is_streaming:
            conf = scene_georef.start_confirmation(scene, scene.ogc3dtiles)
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
        blocked = _offline_blocked(items)
        if blocked:                                  # Blender's Allow Online Access is off: nothing is asked
            from .. import online
            self.report({"ERROR"}, f"{online.MESSAGE}: {len(blocked)} of {len(items)} entries need the "
                                   f"internet ({', '.join(blocked[:3])}{'…' if len(blocked) > 3 else ''})")
            return {"CANCELLED"}

        # tiles left on screen by Stop belong to a dead selection: drop them so
        # a restart never keeps stale geometry around
        for st in list(_state["streams"].values()):
            _teardown_stream(st, remove_objects=True)
        _state = _fresh_state()
        from ..io import pool_clear
        pool_clear(everything=True)        # pool objects a file saved while streaming brought back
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
        _state["scene"] = scene.name
        # CUSTOM: the user's lat/lon/h is the origin; AUTO: decided per tileset in _decide_origin()
        if props.origin_mode == "CUSTOM":
            props.origin_valid = True
        # SEARCH: a picked place is a custom origin; before any pick it
        # behaves like Auto (centre on the tileset)
        _state["origin_set"] = props.origin_mode == "CUSTOM" or (
            props.origin_mode in ("SEARCH", "DATASET") and props.origin_valid)
        # BlenderGIS's GeoScene keys: the origin goes to crs x / crs y, whatever the mode; an origin
        # the choice has already set is written as the scene's reference (when it may be) and
        # followed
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
    from ..library import placeholder_error
    failed = placeholder_error(item.url)             # a demo URL still waiting for the user's key: no request
    try:
        url = stream_url(item, post=True)
    except Exception as e:                           # noqa: BLE001
        url, failed = stream_url(item), failed or str(e)
    default_name = ("WGS84 globe" if url == GLOBE_URL else "Image Plane" if item.kind == "PLANE" else
                    f"ion {url[6:]}" if url.startswith("ion://") else
                    os.path.splitext(os.path.basename(item.url.strip().replace("\\", "/")))[0][:40] or "aggregate"
                    if item.kind == "AGGREGATE" else _short_label(url))
    st = _new_stream(_item_key(item), item.name or default_name,
                     url, item_token(item, props), effective_sse(props, item))
    st["overlays"] = _overlay_specs(item)
    st["terrain"] = item.kind == "TERRAIN"
    st["plane"] = item.kind == "PLANE"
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
    st["cache_mb"] = props.native_cache_mb          # the size this stream runs with (it applies at Start)
    from ..tileset import native_backend as _nb     # the preference, read here too: a value set from Python
    _nb.COARSE_GRID = bool(addon_pref("coarse_grid", True))      # does not call its update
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
    from ..image_plane import PLANE_PROP
    root = bpy.data.objects.get(st["root_obj"])
    if root is not None and bool(root.get(PLANE_PROP)) != bool(st.get("plane")):
        if st.get("plane"):                          # its tiles' materials have the plane alpha (io.template_key)
            root[PLANE_PROP] = 1
        else:
            del root[PLANE_PROP]
    try:                                             # an Image Plane's Height: a driver on its root's Z
        from . import plane as _plane
        _plane.sync_height_of(scene, props, st)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] Image Plane height: {e}")

    if isinstance(backend, PythonBackend):
        if st["url"] == GLOBE_URL:
            raise RuntimeError("The WGS84 globe needs the cesium-native backend")
        if st.get("plane"):
            raise RuntimeError("The Image Plane needs the cesium-native backend")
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
        scene_georef.place_root(scene, props, st,
                                volume_of(root_tile.bounding_volume, root_tile.transform))
        if not bpy.app.background:
            fit_clip_range(root_r)
        st["download_mgr"] = TileDownloadManager(
            max_concurrent=props.max_concurrent_requests, token=st["token"], cache=cache,
            direct_mesh=addon_pref("direct_mesh", True))
        st["mode"] = "python"
        _add_root_bbox(scene, st)
    else:
        headers = {}
        # the ion token goes to Cesium ion through the Tileset constructor,
        # never as a header to other servers
        backend.main_thread_ms = max(4.0, 12.0 * props.imports_per_tick)
        backend.on_main_thread_ready = _make_native_builder(st)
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
    """The origin the add-on just chose becomes the scene's reference, when it may
    (``scene_georef.adopt``)."""
    from .. import scene_georef
    lat, lon, _h = origin_lla(props)
    try:
        scene_georef.adopt(props.id_data, props, lat, lon)
    # noqa: BLE001 — tiles stream on in their own frame
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[3DTiles] Scene georeference not written: {e}")


# ── Place search (Photon) ─────────────────────────────────────────────────────
_places: list = []          # last search results: {label, lat, lon, kind}


def place_search(context) -> str:
    """Run the Photon query in Scene Origin; returns a status text."""
    from .. import geosearch
    props = context.scene.ogc3dtiles
    q = props.place_query.strip()
    _places.clear()
    if not q:
        return ""
    prefs = _get_prefs(context)
    from .. import online
    if not online.allowed():
        return online.MESSAGE
    try:
        found, via = geosearch.place_search(q, getattr(prefs, "photon_url", geosearch.PHOTON_URL),
                                            getattr(prefs, "geocoder_fallback_url", geosearch.NOMINATIM_URL))
        _places.extend(found)
    except Exception as e:                           # noqa: BLE001
        return f"Search failed: {e}"
    via = f", from {via}" if via else ""
    return f"{len(_places)} place(s){via}" if _places else f"No place found{via}"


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


def _look_at_origin(context, distance: float = 1500.0, z: float = 0.0):
    """Point the 3D views at the new origin (at height ``z``) from 1.5 km (or ``distance``), 60°
    down."""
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
            r3d.view_distance = distance
            area.tag_redraw()


def origin_to_dataset(context, props) -> None:
    """Scene Origin > Dataset: the origin goes to the dataset named in props.origin_dataset. Called
    from the field's update, so stopping and starting the stream is left to a timer."""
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
    bpy.app.timers.register(lambda: move_to_dataset(bpy.data.scenes.get(scene_name), lla, name),
                            first_interval=0.05)


def move_to_dataset(scene, lla, name: str, confirmed: bool = False) -> None:
    """The origin goes to the dataset's centre (and becomes the scene's reference when it may); a
    running stream restarts there. Called from a timer or from Move Origin Here…"""
    if scene is None:
        return None
    from .. import dataset_empties, scene_georef
    pr = scene.ogc3dtiles
    was_streaming = pr.is_streaming
    if was_streaming:
        bpy.ops.ogc3dtiles.stop_stream()
    set_origin(pr, *lla)
    pr.origin_valid = True
    pr.origin_place = name
    following = scene_georef.adopt(scene, pr, lla[0], lla[1], confirmed=confirmed)
    pr.place_status = f"Origin at {name}: {lla[0]:.5f}, {lla[1]:.5f}, {lla[2]:.0f} m"
    print(f"[3DTiles] Scene origin: dataset {name} lat={lla[0]:.5f} lon={lla[1]:.5f} "
          f"h={lla[2]:.1f} m")
    r = dataset_empties.radius_of.get(name)
    # a 100 m site was a speck at 1.5 km
    _look_at_origin(bpy.context, max(60.0, 3.0 * r) if r else 1500.0,
                    z=lla[2] if following else 0.0)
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
        lla = (p["lat"], p["lon"], props.origin_height)
        conf = scene_georef.confirmation(context.scene, props, lla)
        return origin_change.ask(self, context, conf, "Move Origin")

    def draw(self, context):
        origin_change.draw_dialog(self, self.layout)

    @classmethod
    def description(cls, context, properties):
        if 0 <= properties.index < len(_places):
            pl = _places[properties.index]
            kind = f" ({pl['kind'].replace('_', ' ')})" if pl["kind"] else ""
            en = f"\n{pl['label_en']}" if pl.get("label_en") else ""
            return (f"{pl['label']}{kind}{en}\n{pl['lat']:.5f}, {pl['lon']:.5f}\n"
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
            # following the scene's reference, Z is absolute height: the origin stays on the
            # ellipsoid and the ground is at Z = h; otherwise the origin goes on the ground, as
            # before
            following = pr.location_choice == "GEOREF"
            if not following:
                set_origin(pr, p["lat"], p["lon"], h)
            pr.origin_valid = True
            pr.place_status = (f"Ground {msl:.0f} m + geoid {n:+.0f} m = {h:.0f} m (ellipsoid)"
                               + (f", at Z {h:.0f} m" if following else "")
                               + ("; " + "; ".join(notes) if notes else ""))
            print(f"[3DTiles] Scene origin: {p['label']} lat={p['lat']:.5f} lon={p['lon']:.5f} "
                  f"h={h:.1f} m (ground {msl:.1f} + geoid {n:.1f})")
            _look_at_origin(bpy.context, z=h if following else 0.0)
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


class OGC3D_OT_OriginFromCursor(Operator):
    """Put the scene origin at the 3D cursor: its position becomes latitude, longitude and ellipsoid height
    in the Custom fields. The view keeps looking at the same place, and a running stream restarts there"""
    bl_idname = "ogc3dtiles.origin_from_cursor"
    bl_label = "Origin at 3D Cursor"

    @classmethod
    def poll(cls, context):
        props = context.scene.ogc3dtiles
        from .. import scene_georef
        if scene_georef.pins_origin(context.scene):
            cls.poll_message_set("The origin follows the scene's georeference (crs x, crs y)")
            return False
        return props.origin_valid and not is_local_origin(props)

    def execute(self, context):
        from ..tileset.traversal import blender_to_ecef, ecef_to_geodetic
        scene = context.scene
        props = scene.ogc3dtiles
        cur = scene.cursor.location.copy()
        lla = ecef_to_geodetic(*blender_to_ecef(tuple(cur), *origin_lla(props)))
        scene_name = scene.name

        def _apply():
            sc = bpy.data.scenes.get(scene_name)
            if sc is None:
                return None
            pr = sc.ogc3dtiles
            was_streaming = pr.is_streaming
            if was_streaming:
                bpy.ops.ogc3dtiles.stop_stream()
            pr.origin_mode = "CUSTOM"
            set_origin(pr, *lla)
            pr.origin_valid = True
            pr.origin_place = ""
            sc.cursor.location = (0.0, 0.0, 0.0)
            for window in bpy.context.window_manager.windows:      # same place on screen: the cursor is now 0
                for area in window.screen.areas:
                    if area.type == "VIEW_3D":
                        r3d = area.spaces.active.region_3d
                        r3d.view_location = r3d.view_location - cur
                    area.tag_redraw()
            print(f"[3DTiles] Scene origin: 3D cursor lat={lla[0]:.8f} lon={lla[1]:.8f} h={lla[2]:.2f} m")
            if was_streaming:
                _start_stream_in_view()
            return None

        bpy.app.timers.register(_apply, first_interval=0.05)
        self.report({"INFO"}, f"Origin at the 3D cursor: {lla[0]:.6f}, {lla[1]:.6f}, {lla[2]:.1f} m")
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
        for st in _state["streams"].values():
            _teardown_stream(st, remove_objects=False)
        context.scene.ogc3dtiles.status_text = "Stopped"
        return {"FINISHED"}


def _teardown_stream(st, remove_objects: bool):
    dm = st.get("download_mgr")
    if dm:
        dm.cancel_all()
    b = st.get("backend")
    freed = []
    if b is not None and st.get("mode") == "native":
        try:
            b.teardown()
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] stream teardown: {e}")
        try:                                         # its overlay images: nobody reads these events after this
            freed = [ev[1] for ev in b.pop_overlay_events() if ev[0] == "free"]
        except Exception:                            # noqa: BLE001
            freed = []
    st["backend"] = None
    from .. import dataset_empties
    try:
        from ..io import clear_templates, flush_render_visibility, park_eye_hidden
        clear_templates()                            # and the pool objects that waited for a tile
        flush_render_visibility()                    # the tiles that stay render as the viewport shows them
        park_eye_hidden()                            # no stream undoes Alt+H any more
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] stream teardown: {e}")
    if remove_objects:
        root = bpy.data.objects.get(st.get("root_obj") or "")
        if root is not None:                         # clipping objects outlive the root
            for o in [o for o in root.children
                      if "tile_url" not in o and not o.get("tile_bbox") and dataset_empties.PROP not in o]:
                _unparent_clip_object(o)
        dataset_empties.save(bpy.context.scene, st)
        remove_tiles([(rec.holder, rec.data) for rec in st["tiles"].values()],
                     extra_objects=[root, *dataset_empties.empties(st)])
        doomed = [im for im in (bpy.data.images.get(n) for n in freed) if im is not None and im.users == 0]
        if doomed:                                   # overlay rasters stayed in memory after every restart
            bpy.data.batch_remove(doomed)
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
        st = _state["streams"].get(it.uid) if it.uid else None
        root = bpy.data.objects.get(st.get("root_obj") or "") if st is not None and it.kind == "PLANE" else None
        basis = root.matrix_basis.copy() if root is not None else None
        try:
            moved = (height_match.match(props, _state["streams"], terrain=it) if on_terrain
                     else height_match.match(props, _state["streams"], datasets=[it]))
        except RuntimeError as e:
            self.report({"WARNING"}, str(e))
            return {"CANCELLED"}
        if not moved:
            self.report({"WARNING"}, "No tile of a dataset is shown: Start streaming and wait for the tiles")
            return {"CANCELLED"}
        if root is not None:                         # an Image Plane: its Height (the root's Z driver) takes the move
            root.matrix_basis = basis
            dz = next((d for _n, d in moved if d is not None), None)
            if dz is not None:
                it.plane_height += dz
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
        from ..io import pool_clear
        pool_clear(everything=True)                  # pool objects a saved file brought back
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
        n += remove_tiles([(o.name, []) for o in left] + [("", data)])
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
IDLE_AFTER_S = 0.5          # no button, wheel or key for this long: nobody is working, steps may build for longer
# Not input: the mouse moving. Measured over Rome with the mouse moving all along and the view at rest: counting
# its moves as input built 8 % fewer tiles (4,954 against 5,365) for a wait of 133 ms instead of 150 (median),
# 433 instead of 481 (p90), when a click comes; a click, a wheel turn or a key still brings the short steps back
_NO_INPUT = {"NONE", "WINDOW_DEACTIVATE", "INBETWEEN_MOUSEMOVE", "MOUSEMOVE"}


class OGC3D_OT_ModalStream(Operator):
    bl_idname = "ogc3dtiles.modal_stream"
    bl_label = "3D Tiles Modal Stream"
    INTERVAL = 0.05
    REDRAW_S = 0.5      # at most one redraw asked for every REDRAW_S while tiles are built: Blender redraws
                        # by itself while the view moves; still, the fill was 15 to 25 % faster than redrawing every tick
    _timer = None
    _drawn = 0.0
    _owed = False
    _status = None
    _last = None        # the last step: (its start, its duration, it changed tiles), see budget.blender_ms

    def modal(self, context, event):
        props = context.scene.ogc3dtiles
        if not props.is_streaming:
            self._finish(context)
            return {"FINISHED"}
        if event.type == "TIMER" and bpy.app.is_job_running("RENDER"):
            return {"PASS_THROUGH"}     # F12: _render_handoff_tick streams for the frame; nothing changes while it renders
        if not event.type.startswith("TIMER") and event.type not in _NO_INPUT:
            _state["input_t"] = time.monotonic()     # someone is at the mouse or the keys: steps stay short
        if event.type == "TIMER":
            t0 = time.perf_counter()
            last = self._last
            if last is not None and last[2]:         # what Blender took after the last step that changed tiles
                _state["blender_ms"] = budget.blender_ms(t0 - last[0], last[1], self.INTERVAL,
                                                         _state.get("blender_ms"))
            try:
                changed = stream_tick(context)
            except Exception as e:                   # noqa: BLE001
                import traceback
                traceback.print_exc()
                props.status_text = f"tick error: {e}"
                changed = True
            self._last = (t0, time.perf_counter() - t0, changed)
            now = time.monotonic()
            if changed or self._owed:
                self._owed = now - self._drawn < self.REDRAW_S
                changed = not self._owed
                if changed:
                    self._drawn = now
            status = (props.status_text, _state.get("status"))
            status_moved = status != self._status
            self._status = status
            if not changed and not status_moved:
                return {"PASS_THROUGH"}           # nothing new: no redraw at all (the sidebar was redrawn 20x a second)
            for area in context.screen.areas:
                if area.type != "VIEW_3D":
                    continue
                if changed:
                    area.tag_redraw()
                else:
                    for r in area.regions:        # sidebar status only
                        if r.type == "UI":
                            r.tag_redraw()
        return {"PASS_THROUGH"}

    def invoke(self, context, event):
        props = context.scene.ogc3dtiles
        props.is_streaming = True
        props.status_text = "Streaming…"
        _state["status"] = None
        _state["blender_ms"] = 0.0
        self._timer = context.window_manager.event_timer_add(self.INTERVAL, window=context.window)
        context.window_manager.modal_handler_add(self)
        MODAL_RUNNING[0] = True
        return {"RUNNING_MODAL"}

    def _finish(self, context):
        MODAL_RUNNING[0] = False
        _state.pop("blender_ms", None)      # steps driven without the window (renders, scripts): the plain budget
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None


def stream_tick(context) -> bool:
    """One streaming step for every stream. Module-level so it can be driven
    without a window (``blender -b``)."""
    scene = context.scene
    props = scene.ogc3dtiles
    now = time.monotonic()
    from .. import camera as _camera
    from .. import globe_nav
    from .. import io as _io
    # a render waits for these tiles (or there is no window): Disable in Renders is written with each change
    _io.RENDER_NOW[0] = bool(bpy.app.background or _camera.RENDER_CAMERA[0] is not None
                             or _state.get("render_req") is not None)
    if _state.pop("undone", False):
        _after_undo(scene, props)                    # before anything reads an object the undo replaced
    _io.REBUILD_DUE[0] = False
    _state.pop("tick_lla", None)
    _io.POINT_MODS_FOLLOW[0] = _io.points_follow_view(props)
    if _io.RENDER_NOW[0] and _io.render_visibility_pending():
        _io.flush_render_visibility()
    from .. import scene_georef
    if scene_georef.tick(scene, props, _state["streams"]) == "restart":
        _restart_streams()                           # new GeoScene keys move the origin
        return True
    globe_nav.sync_origin(scene)                     # an origin moved by a search or the fields: the Globe follows
    changed = _sync_streams(scene, props, now)
    _update_view(scene, props)
    loaded = pending = visible = 0
    for st in _state["streams"].values():
        if st.get("datasets"):
            from .. import dataset_empties
            dataset_empties.save(scene, st, now)       # the Empties the user moved, kept on the tileset's entry
        if st["backend"] is None:
            continue
        if st.get("paused"):
            loaded += len(st["tiles"])
            continue
        if st["mode"] == "native":
            if not st.get("titled"):
                _apply_title(props, st)
            _tick_clip(scene, props, st, now)
            if st.get("plane"):
                from . import plane
                item = next((it for it in props.tilesets if it.uid == st["key"]), None)
                if item is not None:
                    plane.tick(props, st, item, now, _apply_excluders)
            changed |= _tick_native(scene, props, st, now)
        else:
            changed |= _tick_python(scene, props, st, now)
        loaded += len(st["tiles"])
        pending += st.get("pending", 0)
        visible += len(st["render_keys"])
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
    # kept in _state, not in scene properties: a scene property write tags the
    # scene for update and restarts the Cycles viewport render every tick
    _tick_cap(props, now, pending)
    _state["status"] = f"Visible {visible}  Loaded {loaded}  Queue {pending}"   # per tileset: on its entry
    _state["status_counts"] = (visible, loaded, pending)
    failed = [st["error"] for st in _state["streams"].values() if st.get("backend") is None and st.get("error")]
    if failed and len(failed) == len(_state["streams"]):     # nothing streams: say why instead of three zeros
        _state["status"] = failed[0].split(", retrying")[0][:80]
        _state["status_counts"] = None
    _state["counts"] = (loaded, pending)
    _state["pending_total"] = pending
    _state["last_tick_t"] = now
    if changed:
        _state["last_change_t"] = now
    # Disable in Renders, kept back while tiles stream (io, "tile visibility"): written when this step rebuilds
    # Blender's relations anyway, or once nothing has changed for RENDER_SETTLE_S
    if _io.REBUILD_DUE[0]:
        _io.pool_park()                              # waiting pool objects beyond the ready ones: out of the depsgraph
    if _io.render_visibility_pending() and (
            _io.REBUILD_DUE[0] or now - _state.get("last_change_t", now) >= RENDER_SETTLE_S
            or now - _io.RENDER_PENDING_SINCE[0] >= RENDER_MAX_AGE_S):
        _io.flush_render_visibility()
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
RENDER_SETTLE_S = 1.0       # no tile shown, hidden or built for this long: Disable in Renders catches up
RENDER_MAX_AGE_S = 5.0          # an F12 with the render wait off sees Disable in Renders at most this stale
AUDIT_PERIOD_S = 2.0        # hidden tiles shown by Alt+H are hidden again this often
POOL_SLOT_MS = 1.5          # about what one pool object takes to make (over Rome, 1,000 to 2,500 tiles loaded)


def _elements(holder_name) -> int:
    holder = bpy.data.objects.get(holder_name)
    total = 0
    from ..io import tile_family
    for obj in (tile_family(holder) if holder is not None else ()):
        data = obj.data
        if obj.type == "MESH":
            total += len(data.vertices)
        elif obj.type == "POINTCLOUD":
            total += len(data.points)
    return total


def _tick_cap(props, now, pending) -> None:
    """Max points / vertices: coarsen every stream while the visible tiles hold
    more than the cap, give detail back once the view is loaded and under it."""
    cap = float(getattr(props, "max_elements_m", 0.0)) * 1e6
    factor = _state.get("cap_factor", 1.0)
    if cap <= 0 and factor == 1.0:
        return
    if now - _state.get("cap_t", 0.0) < CAP_PERIOD_S:
        return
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
    if new != factor:
        _state["cap_factor"] = new
        for st in _state["streams"].values():
            _push_sse(st, st["max_sse"])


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
        # a globe, an ion asset or an Image Plane has no URL of its own
        want = bool(item.enabled and (item.url.strip() or item.kind in ("GLOBE", "ION", "PLANE") and item_url(item)))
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
            if want and (st["url"] != stream_url(item)
                         or now - _state["start_failed"].get(key, 0) > START_RETRY_S):
                _state["streams"].pop(key, None)
                st = _start_item(scene, props, item)
                changed = True
            continue
        if st["url"] != stream_url(item):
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
    if bpy.app.is_job_running("RENDER"):
        # F12 / Ctrl+F12: the sizes are the render camera's (io._render_pre). Writing the viewport's into the
        # node groups while Cycles reads them crashed Blender (stopped stream, 5.3) and slowed frames 2x
        return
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


def _build_budget_ms(props, navigating: bool) -> float:
    """Tile building time for this step (tileset.budget): the Imports / tick budget; the small one while the
    view moves; and, with *Longer steps while idle*, as long as Blender took after the last steps while
    nobody is at the mouse or the keys."""
    full = max(4.0, 12.0 * props.imports_per_tick)
    own = _state.get("blender_ms") if getattr(props, "idle_batches", True) else None
    idle = own is not None and time.monotonic() - _state.get("input_t", 0.0) > IDLE_AFTER_S
    return budget.build_budget_ms(full, float(getattr(props, "nav_build_ms", 0.0)), navigating, idle, own or 0.0)


def _view_for(st):
    cam = _state["camera_adapter"]
    return cam.get_view_state(tile_object(st["root_obj"] or ""), frame=st.get("frame"))


def _apply_visibility(st, render_keys, keep_ids, now) -> bool:
    changed = unpark = False
    for k, rec in st["tiles"].items():
        vis = k in render_keys
        if vis or (rec.tile is not None and id(rec.tile) in keep_ids):
            rec.last_wanted = now
        if vis != rec.visible:
            set_tile_visible(rec.holder, vis)
            rec.visible = vis
            changed = True
            st.setdefault("vis_changed", set()).add(k)
            if vis:
                unpark |= rec.parked
                rec.parked = False
            else:
                rec.hidden_t = now
    st["render_keys"] = render_keys
    if unpark:
        _unpark_tiles(st, now)
    return changed


# ── parking ──────────────────────────────────────────────────────────────────
# A tile hidden by the eye stays in Blender's dependency graph, and every update of it goes through every
# object in it (about 14 us each over Rome, where a third of the loaded tiles are hidden: 12 of the 47 ms of
# an update). So a tile hidden for PARK_AFTER_S gets hide_viewport on top, which takes it out, in a step that
# rebuilds Blender's relations anyway (a hide_viewport write is such a rebuild). Shown again, it costs a
# rebuild: when one parked tile comes back, the view is moving back to tiles it had left, and all the parked
# tiles of the tileset come back with it, in that one rebuild. They are parked again PARK_AFTER_S later.
PARK_AFTER_S = 15.0         # 0: tiles are never parked


def _park_tiles(st, now) -> int:
    if PARK_AFTER_S <= 0 or now - st.get("unparked_t", 0.0) < PARK_AFTER_S:
        return 0
    n = 0
    for rec in st["tiles"].values():
        if rec.visible or rec.parked or now - rec.hidden_t < PARK_AFTER_S:
            continue
        o = tile_object(rec.holder)
        if o is not None and not o.hide_viewport and eye_ok(o):
            o.hide_viewport = True
            rec.parked = True
            n += 1
    st["parked_n"] = st.get("parked_n", 0) + n
    return n


def _unpark_tiles(st, now) -> int:
    n = 0
    for rec in st["tiles"].values():
        if rec.parked:
            rec.parked = False
            o = tile_object(rec.holder)
            if o is not None and o.hide_viewport and not rec.visible:
                o.hide_viewport = False             # the eye still hides it
                n += 1
    st["unparked_t"] = now
    st["unparked_n"] = st.get("unparked_n", 0) + n
    return n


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
    victims = sorted((rec.last_wanted, k) for k, rec in tiles.items()
                     if not rec.visible and now - rec.last_wanted > EVICT_GRACE_S)
    batch = []
    for _t, k in victims[:over]:
        rec = tiles.pop(k)
        batch.append((rec.holder, rec.data))
        if rec.tile is not None:
            rec.tile.state = TileState.UNLOADED
    remove_tiles(batch)
    return bool(batch)


def _root_and_coll(scene, st):
    root = tile_object(st["root_obj"] or "")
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

    # 2. budgeted imports
    imported = 0
    enu = _enu_from_ecef(props, st)
    root_obj, coll = _root_and_coll(scene, st)
    per_tick = 1 if (getattr(props, "nav_build_ms", 0.0) > 0 and _navigating(st, now))         else max(1, props.imports_per_tick)
    while st["ready"] and imported < per_tick:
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


def _build_native_tile(scene, props, st, rt) -> bool:
    """Create the Blender object for a native ReadyTile. Returns True on success."""
    import numpy as np
    from .. import io as _io
    from ..tileset.native_backend import enu_matrix, tile_ecef_matrix

    profile = _io.BUILD_PROFILE
    lap = _Prof() if profile is not None else _no_prof
    n_profiled = len(profile) if profile is not None else 0
    root_obj, coll = _root_and_coll(scene, st)
    lap("around: root and collection by name")
    old = st["tiles"].pop(rt.key, None)
    if old is not None:
        # same content loaded a second time: without this the first object is
        # orphaned and stays visible over the finer tiles
        remove_tiles(pool_recycle([(old.holder, old.data)], scene))
    frame = st.get("frame")
    if not frame:                                    # the scene origin, read once per step and not per tile
        frame = _state.get("tick_lla")               # (three properties and the exact store: 0.03 ms)
        if frame is None:
            frame = _state["tick_lla"] = _frame(props, st)
    # the holder in ECEF (kept on the record for globe navigation), and in the scene: ENU_from_ECEF times it.
    # The ECEF one used to be solved back out of the scene one for every tile; it now comes from the load
    # thread with the payload's offset in it (native_mesh.tile_matrices): one product is left here
    payload = rt.mesh_payload
    pre = payload.get("tile_ecef") if payload is not None and not payload.get("voxel_grid") else None
    if pre is not None:
        in_ecef = None
        m = enu_matrix(frame) @ pre
    else:
        in_ecef = tile_ecef_matrix(rt.transform_ecef, rt.rtc, rt.up_axis)
        m = enu_matrix(frame) @ in_ecef
    ecef = None
    lap("around: tile matrix (numpy)")
    t_imp = time.perf_counter()
    if rt.mesh_payload is not None:
        # build_tile_from_payload folds payload["offset"] into the matrix (float64)
        if rt.mesh_payload.get("voxel_grid"):
            builder = build_voxel_lookup if props.voxel_display == "PROJECT" else build_voxel_volume
        else:
            builder = build_tile_from_payload
            if pre is not None:
                ecef = pre
            else:
                ecef = in_ecef
                off = rt.mesh_payload.get("offset")
                if off:                             # as apply_payload_offset does to the scene matrix
                    shift = np.eye(4)
                    shift[:3, 3] = off
                    ecef = in_ecef @ shift
        if builder is build_tile_from_payload:
            under = None                            # in a tileset of tilesets: the dataset Empty of the tile, made
            ds = getattr(st["backend"], "tile_dataset", {}).get(rt.key) \
                if getattr(_markers_item(props, st), "dataset_empties", False) else None
            if ds is not None:                      # now, so that a pool object under it can take the tile
                from .. import dataset_empties
                under = dataset_empties.home(scene, st, root_obj, coll, ds, frame)
            r = builder(rt.mesh_payload, rt.key, scene, root_obj, m.tolist(), hidden=True, coll=coll, under=under,
                        offset_applied=pre is not None)
        else:
            r = builder(rt.mesh_payload, rt.key, scene, root_obj, m.tolist(), hidden=True, coll=coll)
    else:
        ecef = in_ecef
        r = import_glb_file(rt.glb_path, rt.key, scene, root_obj, m.tolist(), hidden=True, coll=coll)
    st["import_s"] = st.get("import_s", 0.0) + (time.perf_counter() - t_imp)
    st["import_n"] = st.get("import_n", 0) + 1
    if profile is not None:
        lap.t = time.perf_counter()                 # the build has its own laps
    if r:
        live = st.setdefault("live", {})
        live[rt.key] = live.get(rt.key, 0) + 1
        st.setdefault("rts", {})[rt.key] = rt        # what it was built from: to build it again after an undo
        rec = st["tiles"][rt.key] = _Rec(r[0], r[1])
        if ecef is not None:
            rec.ecef = ecef
            box = getattr(st["backend"], "tile_boxes", {}).get(rt.key)
            if box is not None and rt.mesh_payload is not None and rt.mesh_payload.get("points") \
                    and not rt.mesh_payload.get("splats"):    # (a splat tile has no Points modifier to take it)
                from ..io import set_octree_box
                inv = rt.mesh_payload.get("tile_ecef_inv")    # ECEF to the tile's own space: from the load thread
                if inv is None or pre is None:
                    inv = np.linalg.inv(rec.ecef)
                set_octree_box(r[0], inv[:3, :3] @ box[0] + inv[:3, 3], box[1] @ inv[:3, :3].T)
                masks = st.get("octree")
                if masks is not None:                         # built again under shown children
                    st.setdefault("vis_changed", set()).update(masks.children.get(rt.key, ()))
        lap("around: record, ECEF matrix (numpy solve)")
        st["dirty"] = True
        ds = getattr(st["backend"], "tile_dataset", {}).get(rt.key) if getattr(_markers_item(props, st), "dataset_empties", False) else None
        if ds is not None:
            from .. import dataset_empties
            dataset_empties.adopt(scene, st, root_obj, coll, r[0], ds, frame)
        lap("around: dataset Empty")
        try:
            from .. import blend, color_correct
            built = tile_object(r[0])
            # a tile from the pool has the materials of a tile these two calls already dressed, made for the
            # same checkboxes and modes (its pool key): they would only find their nodes in place
            if built is None or _io.POOL_KEY not in built:
                color_correct.new_tile(props, st, built)
                lap("around: color_correct.new_tile")
                blend.new_tile(built)
                lap("around: blend.new_tile")
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] color correction: {e}")
        info = getattr(st["backend"], "tile_info", {}).get(rt.key)
        if info:
            from ..io import set_tile_info
            set_tile_info(r[0], info, scene)
        lap("around: set_tile_info")
        if st.get("slots"):                          # before the template is kept: its overlays' nodes are in it
            try:
                built = tile_object(r[0])
                if built is not None and built.type == "MESH" and _io.POOL_KEY not in built:
                    from .. import color_correct, overlays as ovl
                    alpha_for = _overlay_alpha_lookup(props)
                    made = []
                    for mat in built.data.materials:
                        if mat is not None and mat.get(_io.TEMPLATE_KEY):
                            made += ovl.ensure_slots(mat, st["slots"], alpha_for)
                    if made:
                        rec.data.extend(made)
                        color_correct.new_tile(props, st, built)
            except Exception as e:                   # noqa: BLE001
                print(f"[3DTiles] overlay slots: {e}")
            lap("around: overlay slots")
        if st.get("plane"):                          # an Image Plane: see-through where no overlay has imagery
            try:
                built = tile_object(r[0])
                if built is not None and _io.POOL_KEY not in built:
                    from .plane import dress_tile
                    dress_tile(built)
            except Exception as e:                   # noqa: BLE001
                print(f"[3DTiles] Image Plane material: {e}")
            lap("around: plane alpha")
        try:                                         # before the overlays: they are the tile's own
            from ..io import keep_templates
            built = tile_object(r[0])
            if built is not None and built.type == "MESH" and built.data is not None:
                keep_templates(built.data.materials)
        except Exception as e:                       # noqa: BLE001
            print(f"[3DTiles] material template: {e}")
        lap("around: keep_templates")
        if profile is not None and len(profile) > n_profiled:
            lap.into(profile[-1])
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


class _Prof:
    """Times of the calls around a tile's build, for its io.BUILD_PROFILE record (measurements)."""
    __slots__ = ("t", "laps")

    def __init__(self):
        self.t = time.perf_counter()
        self.laps = []

    def __call__(self, name):
        t = time.perf_counter()
        self.laps.append((name, (t - self.t) * 1e3))
        self.t = t

    def into(self, rec):
        for name, ms in self.laps:
            rec[name] = rec.get(name, 0.0) + ms


def _no_prof(_name):
    pass


def _overlay_slots(props, st) -> None:
    """The tileset's raster overlays as [(uid, order)], and on its root (io.SLOTS_PROP): tile materials get
    their nodes from the template (overlays, "overlay slots"). A change empties the pool."""
    from .. import io as _io
    from .. import overlays as ovl
    order = _overlay_order_lookup(props)
    slots = [(s["uid"], order(s["uid"])) for s in (st.get("overlays") or []) if not ovl.is_clip_uid(s["uid"])]
    st["slots"] = slots
    root = tile_object(st.get("root_obj") or "")
    text = ",".join(f"{uid}:{o}" for uid, o in slots)
    if root is not None and root.get(_io.SLOTS_PROP, "") != text:
        root[_io.SLOTS_PROP] = text
        _io.pool_clear()                             # made for the overlays of before


def _stream_scene():
    """The scene that streams, looked up each time: an undo gives the file another Scene object."""
    return bpy.data.scenes.get(_state.get("scene") or "") or bpy.context.scene


def _make_native_builder(st):
    """Callback for CesiumNativeBackend.on_main_thread_ready: build immediately when the scene origin is
    known and this step builds (see "gathering"), otherwise let the backend queue the tile."""
    def cb(rt):
        if not _state["origin_set"] or not st.get("frame_set") or st.get("hold"):
            return False
        scene = _stream_scene()
        return _build_native_tile(scene, scene.ogc3dtiles, st, rt)
    return cb


# ── undo ─────────────────────────────────────────────────────────────────────
# Ctrl+Z gives the file the objects of an earlier moment: the tiles built since are gone, the tiles unloaded
# since are back, pool objects that became tiles wait in the pool again, and every Python reference to a
# datablock is dead (the Scene the stream was started with, for one: each step then failed with
# "StructRNA of type Scene has been removed", for good). The stream is not part of the file: after an undo or
# a redo it goes on, and the next step puts its tiles back as it has them. cesium-native still holds what each
# tile was built from, so a tile that is gone is built again from that, without a download; tiles the stream
# no longer has are deleted; visibility is written again. A tileset with raster overlays starts again instead
# (its overlay images are gone with the undo, and only cesium-native could hand them over again).
def _undo_post(*_args):
    if not _state.get("streams"):
        return
    _state["undone"] = True
    try:                                             # an undo to before Start must not stop the stream
        if MODAL_RUNNING[0] and any(st.get("backend") is not None for st in _state["streams"].values()):
            sc = _stream_scene()
            if sc is not None and not sc.ogc3dtiles.is_streaming:
                sc.ogc3dtiles.is_streaming = True
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] undo: {e}")


_undo_post._bpy_persistent = True


def _after_undo(scene, props) -> None:
    from .. import io as _io
    _io._forget_objects()
    _io._render_pending.clear()
    _state["camera_adapter"] = CesiumCameraAdapter(scene)
    _state["scene"] = scene.name
    _io.clear_templates()                            # and the waiting pool objects
    _io.pool_clear(everything=True)                  # ... and the ones the undo brought back
    for key, st in list(_state["streams"].items()):
        if st.get("backend") is None or st.get("mode") != "native":
            continue
        ok = False
        try:
            ok = not st.get("overlays") and _put_tiles_back(scene, props, st)
        except Exception as e:                       # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"[3DTiles] undo, {st.get('name')}: {e}")
        if not ok:                                   # started again by _sync_streams, from the disk cache
            _state["streams"].pop(key, None)
            _teardown_stream(st, remove_objects=True)
    print(f"[3DTiles] undo: {len(_state['streams'])} stream(s) go on")


def _put_tiles_back(scene, props, st) -> bool:
    """After an undo: every record gets its object back (built again from what cesium-native holds when it is
    gone), objects without a record go. False when a tile cannot be built again."""
    from .. import io as _io
    objs = bpy.data.objects
    root, _coll = _root_and_coll(scene, st)
    rts, live = st.get("rts") or {}, st.setdefault("live", {})
    holders = set()
    for key, rec in list(st["tiles"].items()):
        o = objs.get(rec.holder)
        if o is None or _io.POOL_PROP in o or o.get("tile_url", key) != key:
            rt = rts.get(key)
            if rt is None:
                return False
            n = live.get(key, 1)
            st["tiles"].pop(key)
            if not _build_native_tile(scene, props, st, rt):
                return False
            live[key] = n                            # built again, not loaded again
            new = st["tiles"][key]
            new.last_wanted = rec.last_wanted
            if rec.visible:
                set_tile_visible(new.holder, True)
                new.visible = True
            rec = new
        else:
            set_tile_visible(rec.holder, rec.visible)
            rec.parked = bool(o.hide_viewport) and not rec.visible
        holders.add(rec.holder)
    stale = []
    for o in objs:                                   # tiles of this tileset the stream has no more
        if "tile_url" not in o or o.name in holders:
            continue
        p = o.parent
        for _ in range(4):
            if p is None or p == root:
                break
            p = p.parent
        if p == root and (o.parent is None or o.parent.name not in holders):
            stale.append((o.name, _io.tile_data_names(o)))
    if stale:
        remove_tiles(stale)
    st["last_sig"] = None                            # a selection, and its visibility, at the next step
    st["dirty"] = True
    return True


# ── gathering ────────────────────────────────────────────────────────────────
# After every step that builds, shows or hides a tile, Blender updates its dependency graph and redraws the
# viewport: 50 and 150 ms over Rome with 1,800 tiles in Material Preview, whatever the step changed. And
# cesium-native starts the next downloads only when it is asked for a selection, once per step. So tiles that
# finish loading are gathered (the backend queues them: nothing changes in Blender, the step takes a few ms
# and comes 10 times a second), then built, shown and hidden together every Gather tiles for ms.
#   One update of Blender's dependency graph per step is Ben Dyson's idea: his fork lists it among its changes
# (https://github.com/BenDyson-Arch/blender_ogc3dtiles/tree/experimental, issue 6 on jo-chemla's repository,
# "one depsgraph update per tick"). The gathering here is the part of it that was ported: the tiles of several
# steps built, shown and hidden in one, 150 ms apart while the view moves. Counted since (performance page,
# "Round 8"): a step that changes something is followed by exactly one evaluation, and none is forced inside it.
#   Order within the step that builds: the gathered tiles; then the tiles cesium-native unloaded meanwhile
# (after the builds: a tile unloaded and loaded again must lose its old object, not its new one); then the
# overlay events; then a selection, and its visibility. cesium-native takes a gathered tile for shown as soon
# as it has handed it over: when the budget ends before the gathered tiles are all built, the step shows and
# removes nothing and asks for no selection, and the next step goes on building, so no tile is hidden before
# the ones that replace it exist.
GATHER_NAV_S = 0.15         # while the view moves: batches at most this far apart
GATHER_MIN_TILES = 24       # a stream's first tiles are built as they come


def _gather_s(props, st, now, navigating: bool) -> float:
    """Seconds between the steps that build this stream's tiles; 0: every step."""
    from .. import io as _io
    if bpy.app.background or _io.RENDER_NOW[0] or len(st["tiles"]) < GATHER_MIN_TILES:
        return 0.0                       # a render waits for these tiles, or the first image
    return GATHER_NAV_S if navigating else max(0.0, float(getattr(props, "gather_ms", 0.0)) / 1000.0)


def _build_gathered(scene, props, st, backend, budget_ms: float) -> bool:
    """Build the tiles the backend queued, for at most ``budget_ms``. True when none is left."""
    queue = backend.pop_ready()
    if not queue:
        return True
    t0 = time.perf_counter()
    done = 0
    for rt in queue:
        try:
            _build_native_tile(scene, props, st, rt)
        except Exception as e:                       # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"[3DTiles] tile build failed for {rt.key}: {e}")
        done += 1
        if (time.perf_counter() - t0) * 1e3 >= budget_ms:
            break
    if done < len(queue):
        (backend.push_back_all if hasattr(backend, "push_back_all") else
         lambda rest: [backend.push_back_ready(rt) for rt in reversed(rest)])(queue[done:])
        return False
    return True


# ---------------------------------------------------------- native
def _tick_native(scene, props, st, now) -> bool:
    backend, tiles = st["backend"], st["tiles"]
    changed = False
    ms = 48.0
    navigating = _navigating(st, now)
    if hasattr(backend, "set_main_thread_budget") and _state["origin_set"]:
        # one budget for the tick, shared by the tilesets that have tiles waiting to be built: each used to
        # get the whole of it, and two tilesets loading at once took Blender for twice as long
        busy = sum(1 for x in _state["streams"].values() if x.get("main_wait", 0) > 0)
        ms = max(4.0, _build_budget_ms(props, navigating) / max(1, busy))
        backend.set_main_thread_budget(ms)
        from .. import io as _io                    # pool objects made at once when none waits: about a step's worth
        # never few (each batch is a rebuild), never more than half the step's worth: the batches of 128 of a
        # long idle step made steps of 0.4 to 0.8 s (the 1 % longest)
        _io.POOL_BATCH[0] = int(min(96, max(32, ms / (2.0 * POOL_SLOT_MS))))
    _overlay_slots(props, st)
    # gathering: does this step build, show and hide, or only ask cesium-native for the next tiles?
    gather = _gather_s(props, st, now, navigating)
    build = gather <= 0 or st.get("draining") or now - st.get("built_t", 0.0) >= gather
    st["hold"] = not build or bool(st.get("draining"))
    backend.tick()      # dispatches cesium-native main-thread work → builds tiles via callback

    if not st.get("frame_set"):
        c = backend.root_center_ecef()
        if c is None:
            st["pending"] = 0
            if getattr(backend, "root_error", None):
                # the tileset's first request failed (a refused key, a wrong address, a server that is down):
                # say so on its entry and start it again after START_RETRY_S, as a start that failed
                from .. import online
                st["error"] = online.load_error_text(backend.root_error) + f", retrying every {START_RETRY_S:.0f} s"
                try:
                    backend.teardown()
                except Exception as e:               # noqa: BLE001
                    print(f"[3DTiles] stream teardown: {e}")
                st["backend"] = None
                _state["start_failed"][st["key"]] = time.monotonic()
                return True
            return False
        if _origin_waits(props, st, c, backend.root_radius_m(), now):
            st["pending"] = 0
            return False
        st["frame"] = _decide_origin(props, c, backend.root_radius_m())
        st["frame_set"] = True
        _state.pop("tick_lla", None)                 # the origin may just have been set
        try:                                        # Scene Origin > Dataset lists every tileset, not only datasets
            from .. import dataset_empties
            dataset_empties.note_tileset(st.get("name") or "", st.get("url") or "", c, backend.root_radius_m())
        except Exception:                           # noqa: BLE001
            pass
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

    held = hasattr(backend, "ready_count")
    if build and st.get("frame_set") and _state["origin_set"]:
        t_b = time.perf_counter()
        n_tiles = len(tiles)
        from ..tileset.native_backend import main_turn
        with main_turn():                           # the load threads stand aside while these are built
            drained = _build_gathered(scene, props, st, backend, ms)
        if len(tiles) != n_tiles or st.pop("dirty", False):
            changed = True
        st["draining"] = not drained
        st["hold"] = not drained                    # this step's own arrivals: built at once when none waits
        if drained:
            st["built_t"] = now
            if hasattr(backend, "set_main_thread_budget"):      # what is left of the step's budget
                backend.set_main_thread_budget(max(4.0, ms - (time.perf_counter() - t_b) * 1e3))
    if st.get("hold"):
        # nothing is shown, hidden or removed in this step: only a selection, when no gathered tile waits to
        # be built (cesium-native would hand over more, faster than they are built)
        if not st.get("draining"):
            changed |= _select(scene, props, st, now, backend, apply=False)
        elif held:
            st["pending"] = max(int(st.get("pending", 0)), backend.ready_count())
        return changed

    batch = []
    live = st.setdefault("live", {})
    freed_now = backend.pop_freed()
    if freed_now or st.get("unload_times"):         # for the hint under the cache setting (budget.cache_too_small)
        from ..tileset.budget import note_unloads
        note_unloads(st.setdefault("unload_times", []), now, len(freed_now))
        if not st.get("cache_hint_shown"):
            _open_cache_on_hint(props, st, now)
    for key in freed_now:
        # a tile freed and loaded again in the same update is rebuilt (inside
        # backend.tick) before we get here: this free is for the object that
        # _build_native_tile already replaced, the record is the new one
        n = live.get(key, 0) - 1
        if n > 0:
            live[key] = n
            continue
        live.pop(key, None)
        st.get("rts", {}).pop(key, None)
        rec = tiles.pop(key, None)
        if rec is not None:
            batch.append((rec.holder, rec.data))
            if st.get("octree") is not None:
                st["octree"].unlink(key)
                st.setdefault("vis_changed", set()).add(key)
        st.get("pending_overlays", {}).pop(key, None)
    if batch:
        remove_tiles(pool_recycle(batch, scene))
        changed = True
    if _process_overlay_events(scene, props, st):
        changed = True
    if now - st.get("audit_t", 0.0) >= AUDIT_PERIOD_S:
        st["audit_t"] = now
        from ..io import audit_hidden
        if audit_hidden([rec.holder for rec in tiles.values() if not rec.visible]):
            changed = True

    if st.pop("dirty", False):
        changed = True
    changed |= _select(scene, props, st, now, backend, apply=True, changed=changed)
    from .. import io as _io
    if _io.REBUILD_DUE[0] and _io.FAST.get("eye") is not False and addon_pref("tile_pool", True):
        _park_tiles(st, now)                        # this step rebuilds Blender's relations anyway
    return changed


def _select(scene, props, st, now, backend, apply: bool, changed: bool = False) -> bool:
    """Ask cesium-native for a selection when one is due (it finishes loaded tiles and starts the next
    downloads only then). ``apply``: show and hide the tiles as it says; else the tiles it finishes are
    queued, and nothing changes in Blender (see "gathering")."""
    view = _view_for(st)
    if view is None:
        return False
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
    # cesium-native finishes loaded tiles and starts the next downloads only inside update_view: with tiles
    # pending and a still view, a tick that built nothing left them waiting up to SELECTION_MAX_AGE_S
    changed_here = False
    need = (view.signature != st["last_sig"] or changed or off_sig != st.get("offsets_sig", ())
            or now - st["last_sel_t"] > SELECTION_MAX_AGE_S or (apply and st.get("unapplied"))
            or (st.get("pending", 0) > 0 and now - st["last_sel_t"] > PENDING_SEL_S))
    if need:
        st["offsets_sig"] = off_sig
        res = backend.update_view(view.position, view.direction, view.up,
                                  view.viewport_width, view.viewport_height,
                                  view.fov_x, view.fov_y, dt=now - st["last_sel_t"],
                                  ortho=view.ortho_extents, faces=view.faces, offsets=offsets,
                                  extra=view.extra, hidden=hidden, shift=view.shift)
        if apply:
            changed_here = _apply_visibility(st, set(res.to_render), set(), now)
            _octree_links(st, backend)
            _octree_update(st)
        st["unapplied"] = not apply                 # a selection Blender does not show yet
        st["stats"] = res.stats
        st["last_sig"] = view.signature
        st["last_sel_t"] = now
    s = st["stats"]
    waiting = backend.ready_count() if hasattr(backend, "ready_count") else 0
    st["pending"] = int(s.get("worker_queue", 0)) + int(s.get("main_queue", 0)) + waiting
    st["main_wait"] = int(s.get("main_queue", 0)) + waiting
    return changed_here


# ── Helpers ───────────────────────────────────────────────────────────────────

def _short_label(url: str) -> str:
    base = url.split("?", 1)[0].rstrip("/")
    parts = [p for p in base.split("/") if p]
    if parts and parts[-1].lower().endswith(".json") and len(parts) >= 2:
        if len(parts) >= 3 and parts[-3] == "s":        # /s/<token>/<asset>.json
            return parts[-1][:-5][:40]
        return parts[-2][:40]
    return (parts[-1] if parts else "tileset")[:40]


def auto_named(name: str, url: str) -> bool:
    """The entry still has the name the add-on gave it (from its URL, or "tileset <n>"), not one typed in."""
    n = (name or "").strip()
    return not n or n == _short_label(url) or bool(re.fullmatch(r"tileset \d+", n))


def _apply_title(props, st) -> None:
    """Name an entry after its tileset's own name (tileset.json metadata, feature_meta.tileset_title) once its
    root tileset.json is read, if the entry still has the name made from its URL. The root Empty and the
    collection follow. Checked each tick until the root tileset.json is in, before the first tiles are built in
    most cases (the tile templates are keyed by the root's name)."""
    item = next((it for it in props.tilesets if it.uid == st["key"]), None)
    if item is None or item.kind != "TILESET":
        st["titled"] = True
        return
    from ..tileset.feature_meta import TILESET_METADATA
    title = TILESET_METADATA.title_of(st.get("url") or "")
    if not title:
        st["titled_tries"] = st.get("titled_tries", 0) + 1
        if st["titled_tries"] > 600:                 # no name in its tileset.json: stop asking
            st["titled"] = True
        return
    st["titled"] = True
    if title == item.name or not auto_named(item.name, item.url.strip()):
        return
    root = bpy.data.objects.get(st.get("root_obj") or "")
    coll = bpy.data.collections.get(st.get("coll") or "")
    if bpy.data.objects.get(_root_name(title)) or bpy.data.collections.get(_coll_name(title)):
        return                                       # taken (another entry, an earlier run): keep the URL's name
    if root is not None:
        root.name = _root_name(title)
        st["root_obj"] = root.name
    if coll is not None:
        coll.name = _coll_name(title)
        st["coll"] = coll.name
    st["name"] = title
    item.name = title


def _root_name(name: str) -> str:
    return ("3D Tiles · " + name)[:60]


def _coll_name(name: str) -> str:
    from ..io import TILESET_COLL_PREFIX
    return (TILESET_COLL_PREFIX + name)[:60]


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
            else:                                    # visible / loaded / queued, as wide as it needs
                sub = row.row(align=True)
                sub.alignment = "RIGHT"
                sub.label(text=f"{len(st['render_keys'])}/{len(st['tiles'])}/{st.get('pending', 0)}")
        elif st is not None and st.get("error"):
            row.label(text="", icon="ERROR")
        lc = _layer_collection(context.view_layer.layer_collection, st["coll"]) \
            if st and st.get("coll") else None
        if lc is not None:       # same eye as the outliner (per view layer)
            row.prop(lc, "hide_viewport", text="", emboss=False)


class _OGC3DSidebar:
    """Every section is its own sidebar panel (boxed, collapsible, and
    re-orderable by its drag handle, like the Object Properties tabs)."""
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3D Tiles"

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, "ogc3dtiles")


class OGC3D_PT_StreamPanel(_OGC3DSidebar, Panel):
    """Status and the buttons that act on every tileset: first in the tab, foldable."""
    bl_label = "OGC 3D Tiles"
    bl_idname = "OGC3D_PT_stream"
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return True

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

        from .. import online
        if not online.allowed():
            col = layout.column(align=True)
            col.alert = True
            col.label(text="Online access is off: local files only", icon="INTERNET_OFFLINE")
            col.operator("ogc3dtiles.allow_online_access", icon="INTERNET")
        ok, status = _cesium_status
        if not ok:              # the backend choice itself is in the add-on preferences
            col = layout.column(align=True)
            col.alert = True    # Blender's red error tint
            col.label(text=f"cesium-native-python: {status}", icon="ERROR")
            from .. import addon_prefs as _ap
            if _ap.wheel_install:
                col.operator("ogc3dtiles.install_cesium_wheel", icon="IMPORT",
                             text="Install cesium-native-python library")

        box = layout.box()
        icon = "RADIOBUT_ON" if props.is_streaming else "RADIOBUT_OFF"
        counts = _state.get("status_counts") if props.is_streaming and _state.get("status") else None
        if counts:                  # three cells, no icon: four-digit counts fit the sidebar's width
            sp = box.split(factor=0.32)
            sp.label(text=f"Visible {counts[0]}")
            sp = sp.split(factor=0.53)
            sp.label(text=f"Loaded {counts[1]}")
            sp.label(text=f"Queue {counts[2]}")
        else:
            box.label(text=(_state.get("status") if props.is_streaming and _state.get("status")
                            else props.status_text), icon=icon)
        # the hint of LOD / Streaming > Cache, shown here too: that panel can be folded, and Blender has no
        # Python call to open a registered panel. One comparison per stream unless a cache is full.
        if _state["streams"] and _cache_hint(props) and not _python_backend_in_use(context):
            row = box.row()
            row.alert = True
            row.label(text="Cache full: LOD / Streaming", icon="ERROR")     # (longer is cut in a narrow sidebar)
        col = layout.column(align=True)
        big = col.row(align=True)
        big.scale_y = 2.0           # the main action, on its own line, twice as tall
        if not props.is_streaming:
            big.operator("ogc3dtiles.start_stream", icon="PLAY", text="Start")
        else:
            big.operator("ogc3dtiles.stop_stream", icon="PAUSE", text="Stop")
        row = col.row(align=True)
        row.operator("ogc3dtiles.clear_tiles", icon="TRASH", text="Clear All Tiles")
        row.operator("ogc3dtiles.freeze_tiles", icon="FREEZE", text="Freeze")
        layout.prop(props, "max_screen_space_error", text="Max SSE (live)")    # also in LOD / Streaming
        if any(o.type == "MESH" and "tile_url" not in o and o.users_collection
               and any(c.name == "Frozen tiles" for c in o.users_collection) for o in context.selected_objects):
            layout.operator("ogc3dtiles.export_frozen", icon="EXPORT")


class OGC3D_PT_MainPanel(_OGC3DSidebar, Panel):
    bl_label = "Tilesets"
    bl_idname = "OGC3D_PT_main"
    bl_order = 1
    bl_ui_units_x = 17                  # as a popover (a shortcut, wm.call_panel): wide enough for its labels

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, "ogc3dtiles")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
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
        if 0 <= props.active_tileset < len(props.tilesets):
            it = props.tilesets[props.active_tileset]
            st = _state["streams"].get(it.uid) if it.uid else None
            from .. import blend
            background = blend.is_background(it, st)
            b = layout.box()                         # foldable like the boxes under it, with nothing to switch on
            _fold_label(b.row(align=True), it, "show_properties", "Properties", "PROPERTIES")
            if it.show_properties:
                _draw_properties(b, it, st)
            # per tileset, each in its own box so they read as things to switch on
            # imagery first on what is only there to carry it (a plane, a globe, a terrain)
            for box in (("overlays", "clipping") if it.kind in ("PLANE", "GLOBE", "TERRAIN")
                        else ("clipping", "overlays")):
                b = layout.box()
                if box == "clipping":
                    body = _fold_header(b, it, "use_clipping", "show_clipping",
                                        f"Clipping ({len(it.clip_polygons)})" if it.clip_polygons else "Clipping",
                                        "SHADING_BBOX")
                    if body is not None:
                        _draw_clipping(body, it, st, props)
                else:                   # raster overlays draped on this tileset (cesium-native backend)
                    body = _fold_header(b, it, "use_overlays", "show_overlays",
                                        f"Raster overlays ({len(it.overlays)})" if it.overlays else "Raster overlays",
                                        "TEXTURE")
                    if body is not None:
                        _draw_overlays(body, it, st)
            body = _fold_header(layout.box(), it, "use_color", "show_color", "Color correction", "FCURVE")
            if body is not None:
                _draw_color(body, it, st, props)
            n_ds = len(st.get("datasets") or ()) if st is not None else 0
            from ..tileset.feature_meta import TILESET_METADATA
            n_all = len(TILESET_METADATA.datasets_of(st.get("url") or "")) if st is not None else 0
            if it.kind == "AGGREGATE" or n_ds or n_all:      # only a tileset of tilesets has datasets to mark
                b = layout.box()        # the tileset's own settings
                b = _fold_header(b, it, "dataset_empties", "show_markers",
                                 f"Markers - datasets locations ({n_ds})" if n_ds else "Markers - datasets locations",
                                 "PINNED")
                if b is not None:
                    b.prop(it, "dataset_marker_px", text="Dot radius (px)")
                    from .. import dataset_footprints
                    n_fp = dataset_footprints.count(props, st) if st is not None else 0
                    row = b.row()
                    row.active = n_fp > 0 or st is None
                    row.prop(it, "dataset_footprints", text=f"Footprints ({n_fp})" if n_fp else "Footprints")
                    if it.dataset_footprints and st is not None and st.get("backend") is not None and n_all:
                        # why no outline shows: the set gives none, or only loaded datasets have an Empty to draw at
                        n_with = sum(1 for r in TILESET_METADATA.datasets_of(st.get("url") or "") if r.get("footprint"))
                        if not n_with:
                            b.label(text="This set gives no footprints", icon="INFO")
                        elif n_with > n_fp and not it.dataset_markers:
                            b.label(text=f"{n_fp} of {n_with} outlines: tick the box below for all", icon="INFO")
                    act = getattr(bpy.context, "active_object", None)
                    if act is not None and act.get("ogc3dtiles_dataset") and act.parent is not None \
                            and st is not None and act.parent.name == st.get("root_obj"):
                        row = b.row(align=True)      # the dataset whose Empty is active: its tileset's address
                        row.label(text=act.name[:40], icon="EMPTY_AXIS")
                        row.operator("ogc3dtiles.dataset_url_copy", text="Copy URL", icon="COPYDOWN")
                    b.prop(it, "dataset_markers",
                           text=f"Also the {n_all - n_ds} datasets not loaded yet (beta)" if n_all > n_ds
                           else "Also the datasets not loaded yet (beta)")
                    if st is None or st.get("backend") is None:
                        b.label(text="Start streaming: markers appear with the tiles", icon="INFO")
            if blend.enabled() and (it.use_blend or background):
                body = _fold_header(layout.box(), it, "use_blend", "show_blend", "Terrain blending (beta)", "MOD_OCEAN")
                if body is not None:
                    _draw_blend(body, it, st, props)
            elif blend.enabled():                    # a dataset: the box is on the terrain it blends into
                host = next((t for t in props.tilesets if t.use_blend and t != it), None)
                if host is not None:
                    layout.label(text=f"Blends into {host.name[:32]}", icon="MOD_OCEAN")
        elif not props.tilesets:           # nothing to set up yet: say how to add an entry
            row = layout.row(align=True)                 # the two buttons' own icons, inline
            row.alignment = "LEFT"
            row.label(text="Add a tileset first:", icon="ERROR")
            row.label(text="", icon="ADD")
            row.label(text="or")
            row.label(text="", icon="BOOKMARKS")
        else:
            layout.label(text="Select an entry of the list", icon="INFO")


def _draw_properties(b, it, st) -> None:
    """What the tileset is: its type and address, its own Max SSE, its root."""
    row = b.row(align=True)
    row.prop(it, "kind", text="Type")
    if it.notes:                                     # the library's notes (licence, credit, where to look)
        row.operator("ogc3dtiles.entry_notes", text="", icon="INFO")
    if it.kind == "GLOBE":
        pass                                         # a bare WGS84 ellipsoid: nothing to set but its overlays
    elif it.kind == "PLANE":                         # (what users save is its overlays: no Save to Library)
        from .plane import draw
        draw(b, it, st)
    elif it.kind == "AGGREGATE":
        row = b.row(align=True)
        row.prop(it, "url", text="Set")
        row.operator("ogc3dtiles.tileset_browse", text="", icon="FILEBROWSER")
        row.operator("ogc3dtiles.library_save", text="", icon="BOOKMARKS")
        b.prop(it, "agg_params")
        b.prop(it, "agg_forward", text="Pass Stream Settings to Members")
        row = b.row(align=True)
        row.enabled = it.agg_forward
        row.prop(it, "agg_compression", text="Compression")
        row = b.row(align=True)
        row.enabled = it.agg_forward
        row.prop(it, "agg_lean", text="Lean Tiles (Buildings)")
        from .. import aggregate, aggregate_counts
        from .extras import _agg_server, want_count
        value = it.url.strip()
        server = _agg_server()
        if value.startswith("//") and not value.startswith("///"):
            value = bpy.path.abspath(value)          # as item_url sends it
        c = aggregate_counts.get(server, value, it.agg_params)
        if c is None or not c.get("formats"):
            want_count(value, it.agg_params)         # asked once a session, off the draw
        count = aggregate_counts.describe(c)
        if count:                                    # as the server said, this session (no request here)
            col = b.column(align=True)
            col.scale_y = 0.8
            head, _, rest = count.partition(": ")
            col.label(text=head + (":" if rest else ""), icon="OUTLINER_COLLECTION")
            if rest:
                col.label(text="    " + rest)
        if value and not aggregate.is_set_name(value):
            b.label(text="Manifest file: sent to the 3dtiled server on Start", icon="INFO")
        elif not value:
            b.label(text="A set name (opendata), or a manifest file", icon="INFO")
    elif it.kind == "ION":
        b.prop(it, "ion_asset_id", text="Asset id")
        b.prop(it, "ion_token", text="Ion Token")
        b.operator("ogc3dtiles.library_save", icon="BOOKMARKS")
    else:
        row = b.row(align=True)
        row.prop(it, "url", text="URL")
        row.operator("ogc3dtiles.tileset_browse", text="", icon="FILEBROWSER")
        row.operator("ogc3dtiles.library_save", text="", icon="BOOKMARKS")
        if _is_ion_url(it.url.strip()):          # entries from older versions
            b.prop(it, "ion_token", text="Ion Token")
        if it.kind == "TERRAIN":
            b.label(text="layer.json URL. Worldwide: set a Custom origin", icon="WORLD")
    from .extras import draw_entry_tools
    draw_entry_tools(b, it)
    row = b.row(align=True)
    row.prop(it, "use_own_sse", text="")
    sub = row.row(align=True)
    sub.enabled = it.use_own_sse
    sub.prop(it, "max_sse", text="Tileset Max SSE")
    if st is not None:
        if st.get("error"):
            b.label(text=st["error"][:60], icon="ERROR")
    from .. import blend
    background = blend.is_background(it, st)
    if st is not None and st.get("backend") is not None and not background and not it.use_blend \
            and it.kind != "PLANE":                  # (a plane's button is next to its Height)
        b.operator("ogc3dtiles.match_heights", icon="TRIA_DOWN_BAR")


def _fold_label(row, it, show: str, text: str, icon: str = "NONE") -> None:
    """The name of a box and its arrow: a click on either folds or unfolds it, as on a Blender panel header."""
    left = row.row(align=True)
    left.alignment = "LEFT"
    left.prop(it, show, text=text, icon=icon, emboss=False, toggle=True)
    right = row.row(align=True)
    right.alignment = "RIGHT"
    right.prop(it, show, text="", icon="TRIA_DOWN" if getattr(it, show) else "TRIA_LEFT", emboss=False)


def _fold_header(b, it, use: str, show: str, text: str, icon: str = "NONE"):
    """The first row of a box: its checkbox, its icon and name, and an arrow that folds it, ticked or not, as a
    Blender panel with a checkbox in its header. Returns the layout to draw the content in, greyed while the
    box is unticked; None when folded."""
    row = b.row(align=True)
    row.prop(it, use, text="")
    _fold_label(row, it, show, text, icon)
    if not getattr(it, show):
        return None
    col = b.column()
    col.active = bool(getattr(it, use))
    return col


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
        b.label(text="Applies while streaming", icon="INFO")


def _draw_overlays(b, it, st) -> None:
    """Overlay list + the selected overlay's fields, inside the tileset box."""
    b.prop(it, "overlay_opacity", text="Opacity", slider=True)
    b.prop(it, "overlay_detail_px", text="Raster detail px")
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
        if ov.kind == "GEOJSON":
            row = ob.row(align=True)
            row.prop(ov, "url", text="File / URL")
            row.operator("ogc3dtiles.overlay_browse", text="", icon="FILEBROWSER")
            # the two swatches on one row, each under its own name: a colour with an opacity shows it as a
            # checkerboard in the right half of its swatch (Blender's drawing of a colour that has alpha)
            row = ob.row()                           # not aligned: a gap keeps the two swatches apart
            col = row.column(align=True)
            col.label(text="Fill")
            col.prop(ov, "geojson_color", text="")
            col = row.column(align=True)
            col.label(text="Stroke")
            col.prop(ov, "geojson_stroke", text="")
            ob.prop(ov, "line_width", text="Line width")
        if ov.kind == "ION":
            ob.prop(ov, "url", text="Asset id")
        if ov.kind in ("ION", "BING", "GOOGLE"):
            ob.prop(ov, "key", text="Key / token")
        if ov.kind in ("WMTS", "WMS", "BING", "GOOGLE"):
            ob.prop(ov, "layer", text={"WMTS": "Layer", "WMS": "Layers", "BING": "Style",
                                       "GOOGLE": "Map type"}[ov.kind])
        if ov.kind == "WMTS":
            ob.prop(ov, "style", text="Style")
            ob.prop(ov, "matrix_set", text="Matrix set")
        if ov.kind in ("WMTS", "WMS"):
            ob.prop(ov, "image_format", text="Format")
        if ov.kind in ("URL", "TMS", "WMTS", "WMS"):
            r = ob.row(align=True)
            r.prop(ov, "min_level", text="Min level")
            r.prop(ov, "max_level", text="Max level")
        ob.prop(ov, "alpha", text="Opacity", slider=True)
        # ov.water (a water surface where the overlay shows) works but has no control here yet: see water.py
        from ..io import addon_pref
        if addon_pref("beta_scatter", False):      # beta: Scatter on colours
            from .. import scatter as _scatter
            _scatter.draw(ob, ov)
        if st is not None and st.get("mode") == "python":
            ob.label(text="Overlays need the cesium-native backend", icon="INFO")
        elif st is not None:
            ob.label(text="Changes apply live", icon="INFO")


def _draw_view_source(layout, props) -> None:
    """Which view selects the tiles; the same rows in LOD / Streaming and Render."""
    layout.prop(props, "view_source", text="Stream for")
    if props.view_source == "OBJECT":
        layout.prop(props, "view_camera", text="Camera")
        if props.view_camera is None:
            layout.label(text="No camera chosen: the 3D viewport is used", icon="INFO")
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
    b.prop(props, "blend_auto", text="Distances from the dataset's size")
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
    if root is not None:                             # the button by the height it changes, its name in the tooltip
        row = b.row(align=True)
        row.prop(root, "location", index=2, text="Height offset")
        row.operator("ogc3dtiles.match_heights", icon="TRIA_DOWN_BAR", text="")
    else:
        b.operator("ogc3dtiles.match_heights", icon="TRIA_DOWN_BAR", text="Match Dataset Heights to Terrain")
    if not it.use_blend:
        b.label(text="Tick it to fade datasets into it", icon="INFO")
    elif st is None:
        b.label(text="Applies while streaming", icon="INFO")
    elif blend._state["info"]:
        b.label(text="Coverage " + blend._state["info"], icon="IMAGE_DATA")
    else:
        b.label(text="No other tileset shown to blend", icon="INFO")


def _draw_clipping(b, it, st, props) -> None:
    row = b.row(align=True)             # the mode first, then the list, then the two switches
    row.prop(it, "clip_mode", text="")
    from .. import clip_nodes
    volumes = clip_nodes._current_volumes(it.uid) if it.uid else None
    _group_button(row, volumes.name if volumes is not None else "")
    row = b.row()
    row.template_list("OGC3D_UL_ClipPolygons", "", it, "clip_polygons", it, "active_clip", rows=2)
    col = row.column(align=True)
    col.operator("ogc3dtiles.clip_add", icon="ADD", text="")
    col.operator("ogc3dtiles.clip_remove", icon="REMOVE", text="")
    if st is not None and st.get("mode") == "python":
        b.label(text="Very dense clip-polygons on meshes need the cesium-native backend", icon="INFO")
    elif not it.clip_polygons:
        b.label(text="+ adds the selected meshes / curves (cubes as boxes)", icon="INFO")
    b.prop(it, "clip_geometry")
    row = b.row(align=True)             # every tileset: the viewport's Alt+B region, in the materials too
    row.prop(props, "clip_materials", text="Clip to viewport region (Alt+B)")
    _group_button(row, "OGC3D Clip")
    if props.clip_materials:
        from ..camera import find_view3d
        r3d, _ = find_view3d()
        if r3d is not None and r3d.use_clip_planes:
            b.label(text="Region active (Alt+B clears it)", icon="MOD_BOOLEAN")


class OGC3D_PT_OriginPanel(_OGC3DSidebar, Panel):
    bl_label = "Scene Origin"
    bl_idname = "OGC3D_PT_origin"
    bl_order = 1

    def draw_header(self, context):
        self.layout.label(text="", icon="ORIENTATION_GLOBAL")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        _draw_scene_georef(layout, context, props)
        layout.prop(props, "origin_mode", text="Mode")
        if props.origin_mode == "SEARCH":
            row = layout.row(align=True)
            row.prop(props, "place_query", text="", icon="VIEWZOOM")
            row.operator("ogc3dtiles.place_search", text="", icon="FILE_REFRESH")
            if _places:
                box = layout.box()
                col = box.column(align=True)
                for i, pl in enumerate(_places):
                    op = col.operator("ogc3dtiles.place_pick", text=pl["label"],
                                      icon="PINNED" if pl["label"] == props.origin_place else "UNPINNED")
                    op.index = i
                    if pl.get("label_en"):           # the name in English under one in another script
                        op = col.operator("ogc3dtiles.place_pick", text=pl["label_en"], icon="BLANK1")
                        op.index = i
            if props.place_status:
                layout.label(text=props.place_status, icon="INFO")
            if props.origin_place:
                layout.label(text=props.origin_place, icon="WORLD")
        if props.origin_mode == "DATASET":
            layout.prop(props, "origin_dataset", text="", icon="EMPTY_SINGLE_ARROW")
            if props.place_status:
                layout.label(text=props.place_status, icon="INFO")
            _draw_pending(layout, context.scene, True)
        col = layout.column()
        col.enabled = props.origin_mode == "CUSTOM"
        col.prop(props, "origin_lat", text="Latitude °")
        col.prop(props, "origin_lon", text="Longitude °")
        col.prop(props, "origin_height", text="Height m")
        col.prop(props, "origin_entry_in", text="Paste In")
        if props.origin_entry_in == "EPSG":
            col.prop(props, "origin_epsg", text="EPSG")
        from ..tileset.props import entry_projection
        proj, _crs = entry_projection(props)
        col.prop(props, "origin_text", text="",
                 placeholder="Paste easting, northing[, height]" if proj is not None
                 else "Paste lat, lon, height (exact)")
        if props.origin_text_status:
            col.label(text=props.origin_text_status, icon="INFO")
        _draw_pending(col, context.scene, False)
        row = layout.row()
        if props.origin_valid and is_local_origin(props):
            row.label(text="Local tileset (not georeferenced)", icon="CHECKMARK")
        else:
            row.label(text="Origin set" if props.origin_valid else "Origin not set yet",
                      icon="CHECKMARK" if props.origin_valid else "INFO")
        row.operator("ogc3dtiles.origin_reset", text="", icon="FILE_REFRESH")
        if props.origin_valid and not is_local_origin(props):
            layout.operator("ogc3dtiles.origin_from_cursor", icon="PIVOT_CURSOR")
            layout.operator("ogc3dtiles.sun_from_origin", icon="LIGHT_SUN")
        _draw_write_georef(layout, context, props)


def _draw_scene_georef(layout, context, props) -> None:
    """BlenderGIS / GeoTools georeference (scene_georef): shown when the scene has one, with the
    checkbox that follows it and one line saying where it comes from and whether it is used."""
    from .. import scene_georef
    scene = context.scene
    found = scene_georef.detect(scene)
    if found is None:               # Write Scene Georeference is drawn at the panel's foot
        return
    box = layout.box()
    box.prop(props, "use_scene_georef")
    what, problem = scene_georef.status(scene, props)
    col = box.column(align=True)
    col.active = props.use_scene_georef and not problem
    col.label(text=what, icon="ERROR" if problem and props.use_scene_georef else "WORLD")
    if problem and props.use_scene_georef:
        col.label(text=problem)
    elif props.use_scene_georef:
        for line in scene_georef.details(scene, props):
            col.label(text=line)


def _draw_write_georef(layout, context, props) -> None:
    """Write Scene Georeference, while the scene has none (scene_georef.adopt)."""
    from .. import scene_georef
    scene = context.scene
    if scene_georef.detect(scene) is not None:
        return
    layout.prop(props, "write_scene_georef")
    why = scene_georef.note(scene) if props.write_scene_georef else ""
    if why:
        layout.label(text="Not written: " + why, icon="INFO")


def _draw_pending(layout, scene, dataset: bool) -> None:
    """Move Origin Here… for coordinates or a dataset held until the move is confirmed."""
    p = origin_change.pending(scene)
    if p is None or bool(p.get("dataset")) != dataset:
        return
    row = layout.row(align=True)
    row.operator("ogc3dtiles.origin_apply", text="Move Origin Here…", icon="CHECKMARK")
    row.operator("ogc3dtiles.origin_cancel", text="", icon="X")


class OGC3D_PT_LodPanel(_OGC3DSidebar, Panel):
    bl_label = "LOD / Streaming"
    bl_idname = "OGC3D_PT_lod"
    bl_order = 2

    def draw_header(self, context):
        self.layout.label(text="", icon="DRIVER_DISTANCE")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        _draw_view_source(layout, props)
        col = layout.column(align=True)
        col.label(text="Settings")
        col.prop(props, "max_screen_space_error", text="Max SSE (live)")
        col.prop(props, "max_concurrent_requests", text="Concurrent Requests")
        col = layout.column(align=True)
        col.prop(props, "tile_bounds", text="Tile bounds")
        if props.tile_bounds != "OFF":
            row = col.row(align=True)
            row.prop(props, "tile_bounds_random", text="", icon="COLOR")
            if not props.tile_bounds_random:
                row.prop(props, "tile_bounds_color", text="")
            row.prop(props, "tile_bounds_width", text="Width")
            row.prop(props, "tile_bounds_depth", text="", icon="HIDE_ON")
        n_out = 0 if _python_backend_in_use(context) else _cache_hint(props)
        wm = context.window_manager
        if hasattr(wm, "ogc3d_lod_cache_open"):      # open state on a property: the hint can open it
            sub_h, sub = layout.panel_prop(wm, "ogc3d_lod_cache_open")
        else:
            sub_h, sub = layout.panel("ogc3d_lod_cache", default_closed=True)
        sub_h.label(text="Cache", icon="ERROR" if n_out else "NONE")
        if sub:
            if _python_backend_in_use(context):     # the pure Python traversal only
                sub.prop(props, "max_loaded_tiles", text="Max Tiles / tileset")
                row = sub.row(align=True)
                row.prop(props, "foveated_cone", text="Foveation cone")
                row.prop(props, "foveated_relaxation", text="Edge SSE relax")
                sub.prop(props, "detail_falloff", text="Detail Falloff m")
                sub.prop(props, "load_distance", text="Max Distance m")
            else:
                sub.prop(props, "native_cache_mb", text="cesium-native cache MB")
                if n_out:
                    col = sub.column(align=True)
                    col.label(text=f"Cache full: {n_out} tiles unloaded in 10 s", icon="INFO")
                    col.label(text="as they left the view. A bigger cache keeps")
                    col.label(text="them: more memory (RAM), slower updates.")
            row = sub.row(align=True)
            row.prop(props, "use_disk_cache", text="Disk cache")
            row.operator("ogc3dtiles.clear_cache", icon="TRASH", text="")
        # how much tile building the viewport loop does per tick: viewport only, renders wait for every tile
        perf_h, perf = layout.panel("ogc3d_lod_viewport_perf", default_closed=True)
        perf_h.label(text="Viewport Performance")
        if perf:
            col = perf.column(align=True)
            col.prop(props, "imports_per_tick", text="Imports / tick")
            col.prop(props, "nav_build_ms", text="Build ms while navigating")
            col.prop(props, "gather_ms", text="Gather tiles for ms")
            perf.prop(props, "idle_batches")
            col.prop(props, "max_elements_m", text="Max points / vertices (M, beta)")
            perf.prop(props, "tile_shaders")
            ad = context.preferences.addons.get(__package__.rpartition(".")[0])
            if ad is not None and hasattr(ad.preferences, "material_templates"):
                perf.prop(ad.preferences, "material_templates")     # an add-on preference: every scene
            if ad is not None and hasattr(ad.preferences, "decoded_textures"):
                perf.prop(ad.preferences, "decoded_textures", text="Decoded textures (more memory)")
            if props.max_elements_m > 0 and props.is_streaming:
                perf.label(text=f"Shown: {_state.get('cap_total', 0) / 1e6:.2f} M   "
                                f"SSE x{_state.get('cap_factor', 1.0):.2f}", icon="INFO")
        # counted only while this section is open, at most once a second
        st_h, st_b = layout.panel("ogc3d_lod_stats", default_closed=True)
        st_h.label(text="Statistics")
        if st_b:
            _draw_stats(st_b)


def _open_cache_on_hint(props, st, now) -> None:
    """The first time a stream's cache is found too small, its sub-panel opens to show the hint, once per stream:
    closed again, it stays closed (its header keeps a warning icon while the hint holds)."""
    from ..tileset.budget import cache_too_small
    used = (st.get("stats") or {}).get("bytes") or 0
    if not cache_too_small(used, st.get("cache_mb", props.native_cache_mb), st.get("unload_times") or [], now):
        return
    st["cache_hint_shown"] = True
    try:
        bpy.context.window_manager.ogc3d_lod_cache_open = True
    except (AttributeError, TypeError):
        pass


def _cache_hint(props) -> int:
    """Tiles unloaded in the last 10 s by a stream whose cesium-native cache is full, or 0 (budget.cache_too_small)."""
    from ..tileset.budget import cache_too_small
    now = time.monotonic()
    worst = 0
    for st in _state["streams"].values():
        used = (st.get("stats") or {}).get("bytes") or 0
        worst = max(worst, cache_too_small(used, st.get("cache_mb", props.native_cache_mb), st.get("unload_times") or [], now))
    return worst


STATS_PERIOD_S = 1.0


def _fmt_count(n: int) -> str:
    return f"{n / 1e6:.2f} M" if n >= 1e6 else (f"{n / 1e3:.1f} k" if n >= 1e4 else str(n))


def _tile_counts(o):
    """(faces, vertices, points, {image name: pixels}) of one tile object, or None when it is gone."""
    if o is None:
        return None
    faces = verts = pts = 0
    imgs, mats = {}, set()
    for m in ([o] if o.type == "MESH" else [c for c in o.children if c.type == "MESH"]):
        me = m.data
        if me is None:
            continue
        if m.modifiers.get("Points") is not None or not len(me.polygons):
            pts += len(me.vertices)
        else:
            faces += len(me.polygons)
            verts += len(me.vertices)
        for mat in me.materials:
            if mat is None or mat.name in mats or mat.node_tree is None:
                continue
            mats.add(mat.name)
            for n in mat.node_tree.nodes:
                im = getattr(n, "image", None) if n.type == "TEX_IMAGE" else None
                if im is not None and im.name not in imgs:
                    w, h = im.size
                    imgs[im.name] = w * h
    return faces, verts, pts, imgs


def tile_stats() -> list:
    """[{name, shown, loaded, queued, faces, verts, pts, tex, px}]: the total first, then one per running
    stream, over the tiles shown. The tiles' own meshes and the images their materials sample: what Geometry
    Nodes make of them (discs, splats, scatter) is not counted. An image shared by tiles (an overlay) counts once."""
    import time
    now = time.monotonic()
    memo = _state.get("stats")
    if isinstance(memo, tuple) and now - memo[0] < STATS_PERIOD_S:
        return memo[1]
    keys = ("shown", "loaded", "queued", "faces", "verts", "pts")
    rows, all_imgs = [], {}
    for st in list(_state["streams"].values()):
        row = dict.fromkeys(keys, 0)
        row["name"] = st.get("name", "?")
        row["loaded"] = len(st.get("tiles", {}))
        row["queued"] = 0 if st.get("paused") else int(st.get("pending", 0))
        imgs = {}
        for rec in list(st.get("tiles", {}).values()):
            if not getattr(rec, "visible", False):
                continue
            # a tile's counts do not change once it is built: kept on its record (reading 1,500 tiles' meshes,
            # materials and image sizes took 23 ms a second with the section open; overlay rasters attached
            # later are counted with the next tiles that show them)
            got = getattr(rec, "stats", None)
            if got is None:
                got = _tile_counts(tile_object(getattr(rec, "holder", "") or ""))
                if got is None:
                    continue
                try:
                    rec.stats = got
                except AttributeError:               # a record of another kind (the Python backend's)
                    pass
            row["shown"] += 1
            row["faces"] += got[0]
            row["verts"] += got[1]
            row["pts"] += got[2]
            imgs.update(got[3])
        row["tex"], row["px"] = len(imgs), sum(imgs.values())
        all_imgs.update(imgs)
        rows.append(row)
    if rows:
        tot = {k: sum(r[k] for r in rows) for k in keys}
        tot.update(name="Total", tex=len(all_imgs), px=sum(all_imgs.values()))
        rows.insert(0, tot)
    _state["stats"] = (now, rows)
    return rows


def _fmt_short(n: float) -> str:
    """A table cell, four characters at most: 9876, 12k, 999k, 3.4M, 12M."""
    if n < 1e4:
        return str(int(n))
    for div, unit in ((1e6, "M"), (1e3, "k")):
        if n >= div:
            v = n / div
            return f"{v:.1f}{unit}" if v < 10 else f"{v:.0f}{unit}"
    return str(int(n))


# one row per tileset (the total first), one column per count, in two blocks under each other: the tile counts,
# a double rule, then what the shown tiles hold. Seven numbers and a name in one row do not fit the sidebar at its
# usual width (each cell kept two digits). Columns headed by an icon, or a short text: (icon, text, cell)
STATS_TILES = (("HIDE_OFF", "", lambda r: _fmt_short(r["shown"])),
               ("CHECKMARK", "", lambda r: _fmt_short(r["loaded"])),
               ("SORTTIME", "", lambda r: _fmt_short(r["queued"])))
STATS_DATA = (("VERTEXSEL", "", lambda r: _fmt_short(r["verts"] + r["pts"])),
              ("MOD_TRIANGULATE", "", lambda r: _fmt_short(r["faces"])),
              ("IMAGE_DATA", "", lambda r: _fmt_short(r["tex"])),
              ("NONE", "Mpx", lambda r: f"{r['px'] / 1e6:.1f}" if r["px"] < 1e8 else _fmt_short(r["px"] / 1e6)))


def _stats_row(col, name: str, items, r) -> None:
    sp = col.split(factor=0.34, align=True)
    sp.label(text=name)
    grid = sp.grid_flow(row_major=True, columns=4, even_columns=True, align=True)
    for icon, text, cell in items:          # columns of one width, the numbers to their right
        c = grid.row()
        c.alignment = "RIGHT"
        if r is None:
            c.label(text=text, icon=icon)
        else:
            c.label(text=cell(r))
    for _ in range(4 - len(items)):         # the tile counts take the same columns as the four below
        grid.label(text="")


def _stats_block(col, items, rows) -> None:
    _stats_row(col, "", items, None)
    for i, r in enumerate(rows):
        _stats_row(col, r["name"], items, r)
        if i == 0 and len(rows) > 1:
            col.separator(factor=0.3, type="LINE")      # under the total


def _draw_stats(layout) -> None:
    """A table: a row per tileset, the total first when there are several. Tiles shown / loaded / queued,
    then the vertices (points included), triangles, textures and megapixels of the tiles shown."""
    rows = tile_stats()
    if not rows:
        layout.label(text="Start streaming to count the tiles", icon="INFO")
        return
    rows = rows[1:] if len(rows) == 2 else rows                      # one stream: its row is the total
    _stats_block(layout.column(align=True), STATS_TILES, rows)
    for _ in range(2):                                               # the double rule between the two blocks
        layout.column().separator(factor=0.15, type="LINE")          # (one column each: side by side they merge)
    _stats_block(layout.column(align=True), STATS_DATA, rows)


class OGC3D_PT_DisplayPanel(_OGC3DSidebar, Panel):
    bl_label = "Nodes: Geometry"
    bl_idname = "OGC3D_PT_display"
    bl_order = 3

    def draw_header(self, context):
        self.layout.label(text="", icon="OUTLINER_DATA_POINTCLOUD")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        from .. import node_rows
        node_rows.draw(layout, props, "tile_geometry", "Shared geometry nodes", "GEOMETRY")
        layout.operator_menu_enum("ogc3dtiles.geometry_demo", "demo", text="Demo graphs",
                                  icon="GEOMETRY_NODES")
        layout.prop(props, "hide_relation_lines", text="Hide relation lines")
        # point clouds: display type, sizing, adaptive size; folded, these rows are the longest of the panel
        ph, pl = layout.panel("ogc3d_points", default_closed=True)
        ph.label(text="Point Clouds", icon="OUTLINER_OB_POINTCLOUD")
        if pl is not None:
            row = pl.row(align=True)
            row.prop(props, "point_display", text="Points")
            op = row.operator("ogc3dtiles.open_nodes", text="", icon="NODETREE")
            op.kind = "POINTS"
            pl.prop(props, "point_radius_mode", text="Radius")
            if props.point_radius_mode == "UNIFORM":
                pl.prop(props, "point_radius", text="Radius m")
            elif props.point_radius_mode == "ADAPTIVE":
                pl.prop(props, "point_scale", text="Point scale")
                row = pl.row(align=True)
                row.prop(props, "point_adapt_min_px", text="Min px")
                row.prop(props, "point_adapt_max_px", text="Max px")
            elif props.point_radius_mode == "SCREEN":
                row = pl.row(align=True)
                row.prop(props, "point_px", text="Pixels")
                row.prop(props, "point_px_min_m", text="Min m")
                row.prop(props, "point_px_max_m", text="Max m")
            else:
                pl.prop(props, "point_scale", text="Point scale")
            if props.point_radius_mode in {"ADAPTIVE", "AUTO"}:
                pl.prop(props, "point_adaptive")
            if props.point_display == "MESH":
                pl.label(text="Solid mode: Shading → Color → Attribute", icon="INFO")
            elif props.point_display == "DISCS":
                pl.label(text="Discs follow glTF normals, else face the view", icon="INFO")
        if any(o.get("splats") for o in bpy.data.objects):
            from ..io import SPLATS_NODEGROUP, splats_supported
            row = layout.row(align=True)
            row.label(text=("Gaussian splat tiles: native 3DGS point clouds" if splats_supported()
                            else "Splat tiles shown as points (Blender 5.3+ renders splats)"),
                      icon="OUTLINER_OB_POINTCLOUD" if splats_supported() else "INFO")
            _group_button(row, SPLATS_NODEGROUP)


class OGC3D_PT_MaterialsPanel(_OGC3DSidebar, Panel):
    bl_label = "Nodes: Material"
    bl_idname = "OGC3D_PT_materials"
    bl_order = 4

    def draw_header(self, context):
        self.layout.label(text="", icon="MATERIAL")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        from .. import materials as _materials
        _materials.draw_panel(layout, props)


class OGC3D_PT_MetadataPanel(_OGC3DSidebar, Panel):
    bl_label = "Nodes: Metadata"
    bl_idname = "OGC3D_PT_metadata"
    bl_order = 5
    bl_ui_units_x = 17

    def draw_header(self, context):
        self.layout.label(text="", icon="PRESET")

    def draw(self, context):
        from .. import materials as _materials
        _materials.draw_metadata_panel(self.layout, context.scene.ogc3dtiles)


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


class OGC3D_PT_CompositorPanel(_OGC3DSidebar, Panel):
    bl_label = "Nodes: Compositing"
    bl_idname = "OGC3D_PT_compositor"
    bl_order = 6

    def draw_header(self, context):
        self.layout.label(text="", icon="NODE_COMPOSITING")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        from .. import compositor as _compositor
        _compositor.draw_panel(layout, props)


class OGC3D_PT_RenderPanel(_OGC3DSidebar, Panel):
    bl_label = "Render"
    bl_idname = "OGC3D_PT_render"
    bl_order = 7
    bl_options = {"DEFAULT_CLOSED"}

    def draw_header(self, context):
        self.layout.label(text="", icon="RENDER_ANIMATION")

    def draw(self, context):
        layout = self.layout
        props = context.scene.ogc3dtiles
        _draw_view_source(layout, props)
        col = layout.column(align=True)
        col.prop(props, "render_warmup_s", text="Warm-up s (first frame)")
        col.prop(props, "render_settle_s", text="Settle s (every frame)")
        col.prop(props, "render_max_wait_s", text="Max wait s")
        layout.prop(props, "render_converge_cli")
        layout.operator("ogc3dtiles.render_converged", icon="RENDER_ANIMATION",
                      text="Render converged animation")
        prog = _state.get("render_progress")
        if prog:
            layout.label(text=prog, icon="INFO")
        from .. import render_report
        capped = render_report.lines()
        if capped:                                   # frames rendered before their tiles had loaded
            col = layout.column(align=True)
            col.alert = True
            col.label(text=capped[0], icon="ERROR")
            col.label(text=capped[1], icon="BLANK1")
        layout.label(text="Output: scene Output path, per frame", icon="FILE_FOLDER")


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
        from .. import render_report
        render_report.reset()
        _state["render_op"] = True                   # its per-frame renders keep the list (_render_begin)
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
        if not converged:                            # Max wait: rendered as is, and said so
            from .. import render_report
            render_report.note(frame, _state.get("pending_total"))
            print(_max_wait_text(frame, props))
        path = scene.render.frame_path(frame=frame)
        scene.render.filepath = path
        _state["render_progress"] = f"frame {frame}: rendering"
        try:
            from ..io import flush_render_visibility
            flush_render_visibility()                # Disable in Renders as the viewport shows the tiles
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
            from .. import render_report
            capped = render_report.summary()
            if capped:
                self.report({"WARNING"}, f"Rendered {self._done} frames. {capped}")
            else:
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
        _state["render_op"] = False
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
                and any(m is not None and getattr(m, "use_nodes", True) for m in o.data.materials)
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


class OGC3D_PT_CoordPanel(_OGC3DSidebar, Panel):
    bl_label = "Coordinate Info"
    bl_idname = "OGC3D_PT_coord"
    bl_order = 9
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        col = box.column(align=True)
        col.label(text="ENU ↔ Blender XYZ:  E→X  N→Y  U→Z")
        col.label(text="Tile Empty = ENU·T_tile·RTC (Y-up)")
        scene = context.scene
        if not hasattr(scene, "ogc3dtiles"):
            return
        props = scene.ogc3dtiles
        cursor = scene.cursor.location
        try:
            from ..tileset.traversal import blender_to_ecef
            lat, lon, h = origin_lla(props)
            x, y, z = blender_to_ecef(tuple(cursor), lat, lon, h)
            clat, clon, ch = ecef_to_geodetic(x, y, z)
            layout.separator()
            layout.label(text=f"Origin: {lat:.5f}°, {lon:.5f}°, {h:.1f}m")
            layout.label(text=f"Cursor: {clat:.6f}°, {clon:.6f}°, {ch:.1f}m")
            layout.label(text=f"ECEF: {x:.0f}  {y:.0f}  {z:.0f}")
        except Exception:
            pass


# ── Registration ──────────────────────────────────────────────────────────────
_classes = [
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
    OGC3D_OT_AllowOnlineAccess,
    OGC3D_OT_StartStream,
    OGC3D_OT_StopStream,
    OGC3D_OT_OriginFromCursor,
    OGC3D_OT_OriginReset,
    *origin_change.classes,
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
    OGC3D_PT_StreamPanel,
    OGC3D_PT_MainPanel,
    OGC3D_PT_OriginPanel,
    OGC3D_PT_LodPanel,
    OGC3D_PT_DisplayPanel,
    OGC3D_PT_MaterialsPanel,
    OGC3D_PT_MetadataPanel,
    OGC3D_PT_PhasesPanel,
    phases.OGC3D_OT_PhasesBuild,
    phases.OGC3D_OT_PhaseFromStrokes,
    OGC3D_PT_CompositorPanel,
    OGC3D_PT_RenderPanel,
    OGC3D_PT_CoordPanel,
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
    from . import plane
    for cls in plane.classes:
        bpy.utils.register_class(cls)
    from . import extras
    extras.register()
    bpy.types.WindowManager.ogc3d_lod_cache_open = bpy.props.BoolProperty(
        name="Cache", default=False, options={"SKIP_SAVE"},
        description="Open the Cache section (it opens by itself when the cesium-native cache is too small)")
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
    if _render_begin not in bpy.app.handlers.render_init:
        bpy.app.handlers.render_init.append(_render_begin)
    for h in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _undo_post not in h:
            h.append(_undo_post)
    if not bpy.app.background and not bpy.app.timers.is_registered(_render_handoff_tick):
        bpy.app.timers.register(_render_handoff_tick, first_interval=1.0, persistent=True)


def unregister():
    if hasattr(bpy.types.WindowManager, "ogc3d_lod_cache_open"):
        del bpy.types.WindowManager.ogc3d_lod_cache_open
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
    if _render_begin in bpy.app.handlers.render_init:
        bpy.app.handlers.render_init.remove(_render_begin)
    for h in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _undo_post in h:
            h.remove(_undo_post)
    if bpy.app.timers.is_registered(_render_handoff_tick):
        bpy.app.timers.unregister(_render_handoff_tick)
    for st in _state["streams"].values():
        dm = st.get("download_mgr")
        if dm:
            try:
                dm.shutdown()
            except Exception:
                pass
    from . import extras
    extras.unregister()
    from . import plane
    for cls in reversed(plane.classes):
        bpy.utils.unregister_class(cls)
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
