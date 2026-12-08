"""Image Plane, Blender side: its footprint excluder while it streams, its sidebar box and From view.

The maths are in ``image_plane`` (no bpy); the backend reads the plane settings from the entry's pseudo URL. The
Height is not in it: a driver on the root Empty's Z reads the entry's Height, so the plane moves without a reload.
"""
from __future__ import annotations

import threading

import bpy
from bpy.types import Operator

from .. import image_plane

FOOTPRINT_EVERY_S = 0.5             # the footprints are looked at this often while a plane streams
FROM_VIEW_MAX_M = 50_000.0          # From view: a corner above the horizon stops this far away
_EXTENTS: dict = {}                 # (document URL, layer) -> (w, s, e, n), None, or _PENDING
_PENDING = object()


def entry_rect(item):
    r = (item.plane_west, item.plane_south, item.plane_east, item.plane_north)
    return r if image_plane.rect_valid(r) else None


def entry_url(item) -> str:
    """The pseudo URL of an Image Plane entry (image_plane.plane_url)."""
    from ..tileset.origin import origin_lla
    props = getattr(item.id_data, "ogc3dtiles", None)
    origin = origin_lla(props) if props is not None else (0.0, 0.0, 0.0)
    return image_plane.plane_url(item.plane_shape, origin, 0.0, entry_rect(item))   # Height: the root's Z


HEIGHT_VAR = "plane_height"         # the variable of the root's Z driver: marks the driver as the plane's


def _height_fcurve(root):
    ad = root.animation_data
    if ad is None:
        return None
    fc = ad.drivers.find("location", index=2)
    if fc is None or fc.driver is None or HEIGHT_VAR not in fc.driver.variables:
        return None
    return fc


def sync_height(root, scene, index) -> None:
    """The root Empty of a plane stream: its Z follows the entry's Height (a driver on location Z, reading
    ``scene.ogc3dtiles.tilesets[index].plane_height``), so Height moves and animates the plane with no reload.
    The root rides the Globe through its Child Of constraint, on top of this location. ``index``: None for a
    root that no longer belongs to a plane: the driver goes and Z is back to 0."""
    if root is None:
        return
    fc = _height_fcurve(root)
    if index is None:
        if fc is not None:
            root.animation_data.drivers.remove(fc)
            root.location.z = 0.0
        return
    path = image_plane.height_driver_path(index)
    if fc is not None:
        t = fc.driver.variables[HEIGHT_VAR].targets[0]
        if t.id == scene and t.data_path == path:
            return
        root.animation_data.drivers.remove(fc)
    fc = root.driver_add("location", 2)
    for m in list(fc.modifiers):                     # driver_add puts a generator: the value as it is
        fc.modifiers.remove(m)
    drv = fc.driver
    drv.type = "SUM"
    var = drv.variables.new()
    var.name = HEIGHT_VAR
    var.type = "SINGLE_PROP"
    t = var.targets[0]
    t.id_type = "SCENE"
    t.id = scene
    t.data_path = path


def height_live(item) -> None:
    """Height edited: the root moves now. A driver whose scene property is edited is not evaluated again until
    the frame changes (Blender 5.3, the stream's root): its Z is set as well, and its animation tagged."""
    try:
        from . import _state
        st = _state["streams"].get(item.uid) if item.uid else None
        root = bpy.data.objects.get(st.get("root_obj") or "") if st else None
    except Exception:                                # noqa: BLE001
        return
    if root is None or _height_fcurve(root) is None:
        return
    root.location.z = item.plane_height
    root.update_tag(refresh={"OBJECT", "TIME"})


def sync_height_of(scene, props, st) -> None:
    """``sync_height`` for a stream: its entry's index while the stream is a plane, None otherwise."""
    root = bpy.data.objects.get(st.get("root_obj") or "")
    index = next((i for i, it in enumerate(props.tilesets) if it.uid == st.get("key")), None)         if st.get("plane") else None
    sync_height(root, scene, index)


def _fetched_extent(kind: str, url: str, layer: str):
    """A TMS's or WMTS layer's extent from the server's own description (tilemapresource.xml, capabilities),
    fetched once in a thread; None until then, and when the server does not say. cesium-native reads the same
    documents, but its tile provider's coverage cannot be read from the binding (pybind keep_alive error)."""
    doc = image_plane.tms_resource_url(url) if kind == "TMS" else image_plane.wmts_capabilities_url(url)
    key = (doc, layer if kind == "WMTS" else "")
    if key not in _EXTENTS:
        _EXTENTS[key] = _PENDING

        def fetch():
            try:
                import urllib.request
                from ..online import check
                check(doc)
                req = urllib.request.Request(doc, headers={"User-Agent": "blender_ogc3dtiles"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                _EXTENTS[key] = image_plane.tms_bbox(data) if kind == "TMS" else image_plane.wmts_layer_bbox(data, layer)
            except Exception as e:                   # noqa: BLE001
                print(f"[3DTiles] Image Plane: extent of a {kind} overlay: {e}")
                _EXTENTS[key] = None
        threading.Thread(target=fetch, daemon=True).start()
    v = _EXTENTS[key]
    return None if v is _PENDING else v


def footprint_specs(st, item) -> list:
    """The excluder that keeps the plane's tiles inside the union of its overlays' footprints (clipping's CLIP
    spec, inverted: what is outside every outline is left out), or [] when the plane is not limited."""
    from .. import overlays as ovl
    from ..tileset.native_backend import GEOJSON_BBOX
    backend = st.get("backend")
    cfg = getattr(backend, "plane", None) or {}
    rect = cfg.get("rect")
    specs = [s for s in (st.get("overlays") or []) if not ovl.is_clip_uid(s["uid"])]
    extents = {}
    for s in specs:
        if s["kind"] == "GEOJSON":
            extents[s["uid"]] = GEOJSON_BBOX.get((s.get("url") or "").strip())
        elif s["kind"] in ("TMS", "WMTS"):
            extents[s["uid"]] = _fetched_extent(s["kind"], s.get("url") or "", s.get("layer") or "")
    if specs:
        feet = image_plane.overlay_footprints([(s["uid"], s["kind"]) for s in specs], rect, extents)
    else:
        feet = [rect] if rect else None              # nothing to show yet: at least not the whole world
    st["plane_feet"] = feet
    if not feet:
        return []
    return [{"uid": f"planex_{item.uid}", "kind": "CLIP", "polygons": image_plane.footprint_polygons(feet),
             "invert": True}]


def tick(props, st, item, now, apply_excluders) -> None:
    """While a plane streams: its footprints, as the overlays report them, become its excluder."""
    if st.get("backend") is None or now - st.get("plane_t", 0.0) < FOOTPRINT_EVERY_S:
        return
    st["plane_t"] = now
    try:                                             # the entry moved in the list: the driver reads its new index
        sync_height_of(item.id_data, props, st)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] Image Plane height: {e}")
    try:
        specs = footprint_specs(st, item)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] Image Plane footprints: {e}")
        return
    if repr(specs) != repr(st.get("plane_ex_specs")):
        st["plane_ex_specs"] = specs
        apply_excluders(props, st, item)


def dress_tile(obj) -> None:
    """A plane tile built the long way: its materials get the plane alpha (and so does the template kept from
    it, which the pool's copies come from)."""
    from .. import overlays as ovl
    if obj is None or obj.type != "MESH" or obj.data is None:
        return
    for m in obj.data.materials:
        ovl.plane_alpha(m)


def area_needed(it, st) -> bool:
    """Is the Area worth showing: an enabled overlay of the plane has no extent the add-on can read
    (image_plane.needs_area). While the plane streams, the extents fetched so far count."""
    if not it.use_overlays:
        return False
    ovs = [(ov.uid, ov.kind) for ov in it.overlays if ov.enabled]
    extents = {}
    if st is not None and st.get("backend") is not None:
        from ..tileset.native_backend import GEOJSON_BBOX
        for ov in it.overlays:
            if not ov.enabled:
                continue
            if ov.kind == "GEOJSON":
                bb = GEOJSON_BBOX.get(ov.url.strip(), _PENDING)
            elif ov.kind in ("TMS", "WMTS"):
                doc = image_plane.tms_resource_url(ov.url) if ov.kind == "TMS" else image_plane.wmts_capabilities_url(ov.url)
                bb = _EXTENTS.get((doc, ov.layer if ov.kind == "WMTS" else ""), _PENDING)
            else:
                continue
            if bb is not _PENDING:
                extents[ov.uid] = bb
    return image_plane.needs_area(ovs, extents)


def draw(layout, it, st) -> None:
    """The plane's own settings, in the entry's Properties box."""
    layout.row().prop(it, "plane_shape", expand=True)
    row = layout.row(align=True)
    row.prop(it, "plane_height")
    if st is not None and st.get("backend") is not None:
        row.operator("ogc3dtiles.match_heights", text="", icon="TRIA_DOWN_BAR")
    if not area_needed(it, st):
        return
    from . import _fold_label
    box = layout.box()
    _fold_label(box.row(align=True), it, "show_plane_area", "Area, degrees", "SELECT_SET")
    if not it.show_plane_area:
        return
    col = box.column(align=True)
    row = col.row(align=True)
    row.prop(it, "plane_west", text="W")
    row.prop(it, "plane_east", text="E")
    row = col.row(align=True)
    row.prop(it, "plane_south", text="S")
    row.prop(it, "plane_north", text="N")
    row = col.row(align=True)
    row.operator("ogc3dtiles.plane_from_view", icon="HIDE_OFF")
    row.operator("ogc3dtiles.plane_rect_clear", text="", icon="X")
    feet = st.get("plane_feet") if st is not None and st.get("backend") is not None else None
    if feet:
        box.label(text=f"Tiles kept over {len(image_plane.footprint_union(feet))} area(s)", icon="INFO")


def _active_item(context):
    props = context.scene.ogc3dtiles
    if 0 <= props.active_tileset < len(props.tilesets):
        return props.tilesets[props.active_tileset]
    return None


def _window_region(context):
    """(area, WINDOW region, region_3d) of the 3D view the button was pressed in, else the first one."""
    areas = [context.area] if context.area is not None and context.area.type == "VIEW_3D" else []
    areas += [a for a in (context.screen.areas if context.screen else ()) if a.type == "VIEW_3D"]
    for a in areas:
        reg = next((r for r in a.regions if r.type == "WINDOW"), None)
        if reg is not None and a.spaces.active.region_3d is not None:
            return a, reg, a.spaces.active.region_3d
    return None, None, None


def view_footprint(context, z: float = 0.0):
    """(west, south, east, north) in degrees of the ground the 3D view sees, or None. The corners and the edge
    middles of the view meet the ground at ``z`` in the scene-origin frame (under the Globe's transform when
    it carries the tilesets); a corner above the horizon stops FROM_VIEW_MAX_M away."""
    from bpy_extras import view3d_utils
    from mathutils import Matrix
    from ..tileset.origin import origin_lla
    from ..tileset.traversal import blender_to_ecef, ecef_to_geodetic
    _a, reg, rv3d = _window_region(context)
    if reg is None:
        return None
    rv3d.update()                                    # a view changed by a script since the last redraw
    try:
        from .. import globe_nav
        g = globe_nav.globe()
        to_frame = g.matrix_world.inverted() if g is not None else Matrix.Identity(4)
    except Exception:                                # noqa: BLE001
        to_frame = Matrix.Identity(4)
    w, h = reg.width, reg.height
    hits = []
    for px, py in ((0, 0), (w, 0), (w, h), (0, h), (w / 2, 0), (w, h / 2), (w / 2, h), (0, h / 2), (w / 2, h / 2)):
        o = view3d_utils.region_2d_to_origin_3d(reg, rv3d, (px, py))
        d = view3d_utils.region_2d_to_vector_3d(reg, rv3d, (px, py))
        o_f = to_frame @ o
        d_f = to_frame.to_3x3() @ d
        hits += image_plane.ground_hits(tuple(o_f), [tuple(d_f)], z, FROM_VIEW_MAX_M)
    lla = origin_lla(context.scene.ogc3dtiles)
    lonlat = []
    for x, y in hits:
        lat, lon, _h = ecef_to_geodetic(*blender_to_ecef((x, y, z), *lla))
        lonlat.append((lon, lat))
    return image_plane.rect_of_points(lonlat)


class OGC3D_OT_PlaneFromView(Operator):
    """Fill the Image Plane's area with the ground the 3D view sees (its corners on the ground; above the
    horizon, 50 km away). The overlays without an extent of their own (URL templates, ion, Bing, Google) are
    limited to it, and the plane's tiles too"""
    bl_idname = "ogc3dtiles.plane_from_view"
    bl_label = "From View"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        it = _active_item(context)
        return it is not None and it.kind == "PLANE" and context.scene.ogc3dtiles.origin_valid

    def execute(self, context):
        it = _active_item(context)
        z = it.plane_height                          # the root's Z: either shape meets it at the origin
        r = view_footprint(context, z)
        if r is None:
            self.report({"WARNING"}, "No 3D view, or it does not see the ground")
            return {"CANCELLED"}
        it.plane_west, it.plane_south, it.plane_east, it.plane_north = r
        self.report({"INFO"}, "Image Plane area: W %.5f S %.5f E %.5f N %.5f" % r)
        return {"FINISHED"}


class OGC3D_OT_PlaneRectClear(Operator):
    """Forget the Image Plane's area: URL templates, ion, Bing and Google overlays cover the world again"""
    bl_idname = "ogc3dtiles.plane_rect_clear"
    bl_label = "Clear Area"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        it = _active_item(context)
        return it is not None and it.kind == "PLANE" and entry_rect(it) is not None

    def execute(self, context):
        it = _active_item(context)
        it.plane_west = it.plane_south = it.plane_east = it.plane_north = 0.0
        return {"FINISHED"}


classes = (OGC3D_OT_PlaneFromView, OGC3D_OT_PlaneRectClear)
