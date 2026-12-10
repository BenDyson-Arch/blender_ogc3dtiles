"""Scene Origin: first panel of the sidebar, quiet until asked.

One line says where the origin comes from (the scene's georeference, a tileset, a place, typed
coordinates, or nothing yet); its tooltip has the numbers. **Change…** opens the choices
(``tileset.props.LOCATION_CHOICES``, through ``origin_change.OGC3D_OT_LocationChoose``, which asks
first when something would move) and the fields of the one chosen. The exact latitude, longitude
and height, Origin at a Dataset, Origin at 3D Cursor, Reset Origin and Origin to Sun Position are
in the folded *Advanced* section."""
from __future__ import annotations

import bpy
from bpy.types import Operator, Panel

from .. import origin_change

EDIT_PROP = "ogc3d_origin_edit"       # WindowManager: Change… is open (not saved)
_NOT_SET = {"SEARCH": "Not set: search for a place", "DATASET": "Not set: pick a dataset",
            "CUSTOM": "Not set: enter coordinates"}


def _ui():
    from .. import ui
    return ui


def origin_summary(scene, props) -> tuple[str, bool]:
    """(line, alert): where the scene origin comes from, in a few words."""
    from .. import scene_georef
    found = scene_georef.detect(scene)
    choice = props.location_choice
    if choice == "GEOREF" and found is not None:
        _what, problem = scene_georef.status(scene, props)
        if problem:
            return f"Scene georeference not used: {problem}", True
        if found.kind == "crs" and found.crs:
            return f"Georeference · {found.crs}", False
        return "Scene georeference", False
    if not props.origin_valid:
        return _NOT_SET.get(choice, "Not set: the first tileset sets it"), False
    if _ui().is_local_origin(props):
        return "Local tileset (not georeferenced)", False
    if choice == "SEARCH" and props.origin_place:          # the numbers are in the tooltip
        return props.origin_place, False
    if choice == "DATASET" and props.origin_dataset:
        return f"Dataset {props.origin_dataset}", False
    if choice == "CUSTOM":
        return "Entered coordinates", False
    return "Centred on a tileset", False


def origin_details(scene, props) -> list:
    """The tooltip of the summary line: the origin in full, and the georeference's details."""
    from .. import scene_georef
    from ..tileset.origin import origin_lla
    lines = []
    if props.origin_valid:
        lat, lon, h = origin_lla(props)
        lines.append(f"Origin: {lat:.8f}°, {lon:.8f}°, {h:.2f} m (ellipsoid)")
    if props.location_choice == "GEOREF":
        lines += scene_georef.details(scene, props)
    elif scene_georef.note(scene):
        lines.append("Not written as the scene's georeference: " + scene_georef.note(scene))
    return lines


class OGC3D_OT_OriginInfo(Operator):
    """Where the scene origin comes from"""
    bl_idname = "ogc3dtiles.origin_info"
    bl_label = "Scene Origin"
    bl_options = {"INTERNAL"}

    @classmethod
    def description(cls, context, properties):
        try:
            lines = origin_details(context.scene, context.scene.ogc3dtiles)
            return "\n".join(lines + ["Click to change"])
        except Exception:                            # noqa: BLE001
            return cls.__doc__

    def execute(self, context):
        wm = context.window_manager
        setattr(wm, EDIT_PROP, not getattr(wm, EDIT_PROP, False))
        return {"FINISHED"}


def _choice_button(layout, props, ident: str) -> None:
    """A Location choice as a button: OGC3D_OT_LocationChoose asks first when it moves the
    origin."""
    from ..tileset.props import LOCATION_CHOICES
    name = next(n for k, n, _d, _v in LOCATION_CHOICES if k == ident)
    op = layout.operator("ogc3dtiles.location_choose", text=name,
                         depress=props.location_choice == ident)
    op.choice = ident


def draw_pending(layout, scene) -> None:
    """Move Origin Here… for coordinates or a dataset held until the move is confirmed."""
    if origin_change.pending(scene) is None:
        return
    row = layout.row(align=True)
    row.operator("ogc3dtiles.origin_apply", text="Move Origin Here…", icon="CHECKMARK")
    row.operator("ogc3dtiles.origin_cancel", text="", icon="X")


def _draw_choice(layout, context, props) -> None:
    from .. import scene_georef
    scene = context.scene
    found = scene_georef.detect(scene)
    col = layout.column(align=True)
    shown = (("GEOREF",) if found is not None else ()) + ("AUTO", "SEARCH", "CUSTOM")
    if props.location_choice not in shown:           # Origin at a Dataset, chosen under Advanced
        shown += (props.location_choice,)
    for ident in shown:
        _choice_button(col, props, ident)
    body = layout.column()
    choice = props.location_choice
    if choice == "GEOREF":
        sub = body.column(align=True)
        sub.active = False
        for line in scene_georef.details(scene, props):
            sub.label(text=line)
    elif choice == "AUTO":
        body.prop(props, "origin_reuse_km", text="Reuse Within (km)")
    elif choice == "SEARCH":
        places = _ui()._places
        row = body.row(align=True)
        row.prop(props, "place_query", text="", icon="VIEWZOOM")
        row.operator("ogc3dtiles.place_search", text="", icon="FILE_REFRESH")
        if places:
            c = body.box().column(align=True)
            for i, pl in enumerate(places):
                op = c.operator("ogc3dtiles.place_pick", text=pl["label"],
                                icon="PINNED" if pl["label"] == props.origin_place else "UNPINNED")
                op.index = i
                if pl.get("label_en"):               # in English under a name in another script
                    op = c.operator("ogc3dtiles.place_pick", text=pl["label_en"], icon="BLANK1")
                    op.index = i
        if props.place_status:
            body.label(text=props.place_status, icon="INFO")
    elif choice == "DATASET":
        body.prop(props, "origin_dataset", text="", icon="EMPTY_SINGLE_ARROW")
        if props.place_status:
            body.label(text=props.place_status, icon="INFO")
    elif choice == "CUSTOM":
        body.prop(props, "origin_entry_in", text="Paste In")
        if props.origin_entry_in == "EPSG":
            body.prop(props, "origin_epsg", text="EPSG")
        from ..tileset.props import entry_projection
        proj, _crs = entry_projection(props)
        body.prop(props, "origin_text", text="",
                  placeholder="Paste easting, northing[, height]" if proj is not None
                  else "Paste lat, lon, height (exact)")
        if props.origin_text_status:
            body.label(text=props.origin_text_status, icon="INFO")


def _draw_advanced(layout, context, props) -> None:
    from .. import scene_georef
    scene = context.scene
    head, body = layout.panel("ogc3d_origin_advanced", default_closed=True)
    head.label(text="Advanced")
    if body is None:
        return
    _choice_button(body.column(align=True), props, "DATASET")
    col = body.column(align=True)
    col.enabled = props.location_choice == "CUSTOM"     # typed only under Enter Coordinates
    col.prop(props, "origin_lat", text="Latitude °")
    col.prop(props, "origin_lon", text="Longitude °")
    col.prop(props, "origin_height", text="Height m")
    placed = props.origin_valid and not _ui().is_local_origin(props)
    col = body.column(align=True)
    sub = col.row(align=True)
    sub.enabled = placed
    sub.operator("ogc3dtiles.origin_from_cursor", icon="PIVOT_CURSOR")
    sub = col.row(align=True)
    sub.enabled = placed
    sub.operator("ogc3dtiles.sun_from_origin", icon="LIGHT_SUN")
    sub = col.row(align=True)
    sub.enabled = props.origin_valid
    sub.operator("ogc3dtiles.origin_reset", icon="FILE_REFRESH")
    why = scene_georef.note(scene)                   # the reference is written by itself
    if why:
        body.label(text="Not written as the georeference: " + why, icon="INFO")


class OGC3D_PT_OriginPanel(Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3D Tiles"
    bl_label = "Scene Origin"
    bl_idname = "OGC3D_PT_origin"
    bl_order = 1                            # under the Start / Stop strip

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, "ogc3dtiles")

    def draw_header(self, context):
        self.layout.label(text="", icon="ORIENTATION_GLOBAL")

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = scene.ogc3dtiles
        wm = context.window_manager
        text, alert = origin_summary(scene, props)
        row = layout.row(align=True)
        left = row.row(align=True)
        left.alignment = "LEFT"
        left.alert = alert
        left.operator("ogc3dtiles.origin_info", text=text, emboss=False,
                      icon="ERROR" if alert else "NONE")
        right = row.row(align=True)
        right.alignment = "RIGHT"
        right.prop(wm, EDIT_PROP, text="Change…", toggle=True)
        draw_pending(layout, scene)
        if getattr(wm, EDIT_PROP, False):
            _draw_choice(layout, context, props)
        _draw_advanced(layout, context, props)


classes = (OGC3D_OT_OriginInfo, OGC3D_PT_OriginPanel)


def register():
    bpy.types.WindowManager.ogc3d_origin_edit = bpy.props.BoolProperty(
        name="Change", default=False, options={"SKIP_SAVE"},
        description="Choose where the scene origin comes from: the scene's georeference, the first "
                    "tileset, a place or typed coordinates")
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    if hasattr(bpy.types.WindowManager, EDIT_PROP):
        delattr(bpy.types.WindowManager, EDIT_PROP)
