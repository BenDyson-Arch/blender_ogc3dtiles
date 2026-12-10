"""Scene: the first panel of the tab, what acts on the whole scene.

At the top, Start / Stop with Freeze and Clear All Tiles (``ui._draw_stream_controls``). Then the
origin: a dropdown with where it comes from (Scene Georeference, when the scene has one, First
Tileset, Place, Dataset, Coordinates: ``origin_change.OGC3D_OT_LocationChoose``, which asks first
when the change would move something), always the chosen source's own fields under it, and Move
Origin Here… while an origin waits to be confirmed (Reset Origin is the button beside the
dropdown); then the folded *Coordinates* (the origin, the 3D cursor, its ECEF, the ENU axes), the
folded *Origin Options* (Origin at 3D Cursor, Origin to Sun Position) and the folded *Globe
Navigation (beta)* (``globe_nav.OGC3D_PT_GlobeNav``)."""
from __future__ import annotations

import bpy
from bpy.types import Panel

from .. import origin_change

_NOT_SET = {"SEARCH": "Not set: search for a place", "DATASET": "Not set: pick a dataset",
            "CUSTOM": "Not set: enter coordinates"}


def _ui():
    from .. import ui
    return ui


def origin_summary(scene, props) -> tuple[str, bool]:
    """(line, alert): where the scene origin comes from, in a few words. The panel shows it under
    the dropdown when it says more than the dropdown: not set yet, a local tileset, or a
    georeference that cannot be used (alert)."""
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
    if choice == "SEARCH" and props.origin_place:
        return props.origin_place, False
    if choice == "DATASET" and props.origin_dataset:
        return f"Dataset {props.origin_dataset}", False
    if choice == "CUSTOM":
        return "Entered coordinates", False
    return "Centred on a tileset", False


def shown_source(scene, props) -> str:
    """The source the dropdown shows. Once the add-on has written its own origin as the scene's
    georeference it follows that reference (location_choice GEOREF), but the source is still
    the one that set it (origin_mode): First Tileset, Place, Dataset or Coordinates."""
    from .. import scene_georef
    choice = props.location_choice
    if choice == "GEOREF" and props.origin_mode in dict(origin_change.SOURCE_NAMES) \
            and scene_georef.own_reference(scene):
        return props.origin_mode
    return choice


def draw_pending(layout, scene) -> None:
    """Move Origin Here… for coordinates or a dataset held until the move is confirmed."""
    if origin_change.pending(scene) is None:
        return
    row = layout.row(align=True)
    row.operator("ogc3dtiles.origin_apply", text="Move Origin Here…", icon="CHECKMARK")
    row.operator("ogc3dtiles.origin_cancel", text="", icon="X")


def _wrapped(layout, text: str, width: int = 40) -> None:
    """A status a sentence long (a search's answer, why a height was not found), on short lines."""
    import textwrap
    col = layout.column(align=True)
    for i, part in enumerate(textwrap.wrap(text, width) or [""]):
        col.label(text=part, icon="INFO" if i == 0 else "BLANK1")


def _draw_source(layout, context, props) -> None:
    """The chosen source's own fields, always shown under the dropdown."""
    from .. import scene_georef
    scene = context.scene
    choice = shown_source(scene, props)
    following_own = choice != props.location_choice      # written as the scene's georeference
    text, alert = origin_summary(scene, props)
    if choice == "GEOREF":
        # who set it, then the details; when it cannot be used, the lines saying why in red
        lines = scene_georef.details(scene, props)
        sub = layout.column(align=True)
        sub.active = False
        for line in lines[:1]:
            sub.label(text=line)
        sub = layout.column(align=True)
        sub.active = alert
        sub.alert = alert
        for line in lines[1:]:                       # red is enough: an icon would clip them
            sub.label(text=line)
        return
    if following_own:                                # where it is, and that other tools see it
        found = scene_georef.detect(scene)
        row = layout.row()
        row.active = False
        row.label(text=f"Scene georeference: {found.crs}" if found is not None and found.crs
                  else "Written as the scene's georeference")
    elif not props.origin_valid or _ui().is_local_origin(props):
        row = layout.row()                           # not set yet, or a local tileset
        row.active = False
        row.label(text=text)
    if choice == "AUTO":
        if not following_own:                        # fixed once written: Reset Origin re-centres
            layout.prop(props, "origin_reuse_km", text="Reuse Within (km)")
    elif choice == "SEARCH":
        places = _ui()._places
        # Enter in the field searches (its update); a pick closes the results
        layout.prop(props, "place_query", text="", icon="VIEWZOOM",
                    placeholder="Type a place, then Enter")
        if places:
            c = layout.box().column(align=True)
            for i, pl in enumerate(places):
                op = c.operator("ogc3dtiles.place_pick", text=pl["label"],
                                icon="PINNED" if pl["label"] == props.origin_place else "UNPINNED")
                op.index = i
                if pl.get("label_en"):               # in English under a name in another script
                    op = c.operator("ogc3dtiles.place_pick", text=pl["label_en"], icon="BLANK1")
                    op.index = i
        if props.place_status:
            _wrapped(layout, props.place_status)
    elif choice == "DATASET":
        layout.prop(props, "origin_dataset", text="", icon="EMPTY_SINGLE_ARROW",
                    placeholder="Dataset name")
        if props.place_status:
            _wrapped(layout, props.place_status)
    elif choice == "CUSTOM":
        layout.prop(props, "origin_entry_in", text="Paste In")
        if props.origin_entry_in == "EPSG":
            layout.prop(props, "origin_epsg", text="EPSG")
        from ..tileset.props import entry_projection
        proj, _crs = entry_projection(props)
        layout.prop(props, "origin_text", text="",
                    placeholder="Paste easting, northing[, height]" if proj is not None
                    else "Paste lat, lon, height (exact)")
        if props.origin_text_status:
            layout.label(text=props.origin_text_status, icon="INFO")
        col = layout.column(align=True)              # the exact values
        col.prop(props, "origin_lat", text="Latitude °")
        col.prop(props, "origin_lon", text="Longitude °")
        col.prop(props, "origin_height", text="Height m")


def _draw_options(layout, context, props) -> None:
    """The Origin Options fold, after Coordinates: Origin at 3D Cursor and Origin to Sun Position.
    (Reset Origin is the button beside the dropdown.)"""
    head, body = layout.panel("ogc3d_origin_options", default_closed=True)
    head.label(text="Origin Options", icon="PIVOT_CURSOR")
    if body is None:
        return
    placed = props.origin_valid and not _ui().is_local_origin(props)
    col = body.column(align=True)
    col.enabled = placed
    col.operator("ogc3dtiles.origin_from_cursor", icon="PIVOT_CURSOR")
    col.operator("ogc3dtiles.sun_from_origin", icon="LIGHT_SUN")


def coordinate_rows(props, cursor) -> list:
    """(name, value) rows of the Coordinates fold: the origin, the 3D cursor and its ECEF."""
    from ..tileset.origin import origin_lla
    from ..tileset.traversal import blender_to_ecef, ecef_to_geodetic
    if not props.origin_valid:
        return [("Origin", "Not set")]
    lat, lon, h = origin_lla(props)
    x, y, z = blender_to_ecef(tuple(cursor), lat, lon, h)
    clat, clon, ch = ecef_to_geodetic(x, y, z)
    return [("Origin", f"{lat:.6f}°, {lon:.6f}°"), ("", f"{h:.2f} m"),
            ("Cursor", f"{clat:.6f}°, {clon:.6f}°"), ("", f"{ch:.2f} m"),
            ("ECEF", f"{x:.0f}  {y:.0f}"), ("", f"{z:.0f}")]   # the cursor's, in metres


def _draw_coordinates(layout, context, props) -> None:
    """The Coordinates fold: what Coordinate Info showed, and why an origin was not written as the
    scene's georeference, if it was not (it is written by itself)."""
    from .. import scene_georef
    scene = context.scene
    head, body = layout.panel("ogc3d_origin_coordinates", default_closed=True)
    head.label(text="Coordinates", icon="EMPTY_AXIS")
    if body is None:
        return
    col = body.column(align=True)
    try:
        rows = coordinate_rows(props, scene.cursor.location)
    except Exception:                                # noqa: BLE001
        rows = []
    for name, value in rows:
        split = col.split(factor=0.25, align=True)
        split.label(text=name)
        split.label(text=value)
    sub = body.column(align=True)
    sub.active = False
    sub.label(text="ENU to Blender: E→X  N→Y  U→Z")
    sub.label(text="Tile Empty = ENU·T_tile·RTC (Y-up)")
    why = scene_georef.note(scene)
    if why:                                          # wrapped: the reasons are a sentence long
        import textwrap
        col = body.column(align=True)
        col.label(text="Georeference not written:", icon="INFO")
        for part in textwrap.wrap(why, 40):
            col.label(text=part, icon="BLANK1")


class OGC3D_PT_OriginPanel(Panel):
    """Scene: Start / Stop and the scene origin. Its id is Scene Origin's, so saved layouts keep
    it."""
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "3D Tiles"
    bl_label = "Scene"
    bl_idname = "OGC3D_PT_origin"
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return True

    def draw_header(self, context):
        self.layout.label(text="", icon="SCENE_DATA")

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if not hasattr(scene, "ogc3dtiles"):
            layout.label(text="Properties not registered", icon="ERROR")
            layout.operator("script.reload", text="Reload Scripts")
            return
        props = scene.ogc3dtiles
        _ui()._draw_stream_controls(layout, context)
        layout.separator()
        names = dict(origin_change.SOURCE_NAMES)
        split = layout.split(factor=0.3)
        split.label(text="Origin")
        row = split.row(align=True)
        # a dropdown like an enum field, but through LocationChoose, which asks before moving
        row.operator_menu_enum("ogc3dtiles.location_choose", "choice",
                               text=names.get(shown_source(scene, props), "First Tileset"))
        sub = row.row(align=True)
        sub.enabled = props.origin_valid
        sub.operator("ogc3dtiles.origin_reset", text="", icon="FILE_REFRESH")
        draw_pending(layout, scene)
        _draw_source(layout, context, props)
        _draw_coordinates(layout, context, props)
        _draw_options(layout, context, props)


classes = (OGC3D_PT_OriginPanel,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
