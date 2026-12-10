"""Changing where the scene is, with a confirmation first when something is at stake.

Every action that moves the scene origin or writes the scene's georeference goes through here or
through an ``invoke`` that asks ``scene_georef.confirmation`` first: picking a Location choice
(``LocationChoose``), a place (``ui.OGC3D_OT_PlacePick``), coordinates or a dataset (held as the
*pending* origin until ``OriginApply`` confirms it), and Start when it would write a reference
(``ui.OGC3D_OT_StartStream``). With nothing at stake (an empty scene without a reference) it just
happens, without a dialog."""
from __future__ import annotations

import textwrap

import bpy
from bpy.props import BoolProperty, EnumProperty
from bpy.types import Operator

from . import scene_georef
from .tileset.origin import is_local, origin_lla, set_origin

_pending: dict = {}         # scene name -> {"lla": (lat, lon, h), "label": str, "dataset": str}
_dialog: dict = {}          # operator idname -> lines of the dialog being shown


def pending(scene):
    """The origin entered or picked but not applied yet (it waits for Move Origin Here…), or
    None."""
    return _pending.get(scene.name)


def clear_pending(scene) -> None:
    _pending.pop(scene.name, None)


def base_origin(props):
    """What Enter Coordinates edits from: the pending origin, else the current one."""
    p = pending(props.id_data)
    return tuple(p["lla"]) if p is not None and not p.get("dataset") else origin_lla(props)


def _fmt(lla) -> str:
    return f"{lla[0]:.8f}°, {lla[1]:.8f}°, {lla[2]:.3f} m"


def enter_origin(props, lla) -> str:
    """Enter Coordinates (paste, Exact Values, easting / northing): applied at once when nothing
    is at stake, else held until Move Origin Here… confirms it. Returns the status line."""
    scene = props.id_data
    lla = tuple(float(v) for v in lla)
    if scene_georef.confirmation(scene, props, lla) is not None:
        _pending[scene.name] = {"lla": lla, "label": "", "dataset": ""}
        return f"Read: {_fmt(lla)}. Move Origin Here… applies it"
    clear_pending(scene)
    apply_origin(scene, lla, confirmed=False)
    return f"Set: {_fmt(lla)}"


def apply_origin(scene, lla, confirmed: bool) -> str:
    """Put the add-on's origin at ``lla`` and write it as the scene's reference when it may; a
    running stream restarts there. Returns what ``scene_georef.adopt`` returned."""
    from . import ui
    props = scene.ogc3dtiles
    was_streaming = props.is_streaming
    if was_streaming:
        bpy.ops.ogc3dtiles.stop_stream()
    set_origin(props, *lla)
    props.origin_valid = True
    done = scene_georef.adopt(scene, props, lla[0], lla[1], confirmed=confirmed)
    if was_streaming:
        if bpy.app.background:
            bpy.ops.ogc3dtiles.start_stream()
        else:
            bpy.app.timers.register(lambda: ui._start_stream_in_view(), first_interval=0.3)
    return done


def hold_dataset(scene, lla, name: str) -> None:
    _pending[scene.name] = {"lla": tuple(lla), "label": name, "dataset": name}


# ── the dialog
# ─────────────────────────────────────────────────────────────────────────────────────────────────
def ask(op, context, conf, confirm_text: str):
    """``invoke``: the dialog ``conf`` = (title, lines), or straight to ``execute`` when it is
    None."""
    if conf is None:
        op.confirmed = False
        return op.execute(context)
    title, lines = conf
    _dialog[op.bl_idname] = lines
    op.confirmed = True
    return context.window_manager.invoke_props_dialog(
        op, width=440, title=title, confirm_text=confirm_text
    )


def draw_dialog(op, layout) -> None:
    col = layout.column(align=True)
    for i, line in enumerate(_dialog.get(op.bl_idname, [])):
        if i:
            col.separator(factor=0.4)
        for part in textwrap.wrap(line, 70) or [""]:
            col.label(text=part)


# Scene Origin's dropdown: (choice, its name there); the descriptions are LOCATION_CHOICES'
SOURCE_NAMES = (("GEOREF", "Scene Georeference"), ("AUTO", "First Tileset"), ("SEARCH", "Place"),
                ("DATASET", "Dataset"), ("CUSTOM", "Coordinates"))
_items_kept: list = []      # Blender needs the strings of dynamic enum items kept alive


def source_items(scene) -> list:
    """The dropdown's items: Scene Georeference only while the scene has one set by something
    else (the one the add-on wrote itself shows as the source that set it)."""
    from .tileset.props import LOCATION_CHOICES
    desc = {k: d for k, _n, d, _v in LOCATION_CHOICES}
    found = (scene is not None and scene_georef.detect(scene) is not None
             and not scene_georef.own_reference(scene))
    return [(k, n, desc[k]) for k, n in SOURCE_NAMES if k != "GEOREF" or found]


def _choice_items(_self, context):
    items = source_items(getattr(context, "scene", None) if context is not None else None)
    _items_kept[:] = items
    return items


class OGC3D_OT_LocationChoose(Operator):
    """Where the scene origin comes from. A choice that would move the origin asks first"""

    bl_idname = "ogc3dtiles.location_choose"
    bl_label = "Where Is the Scene"
    bl_options = {"INTERNAL", "UNDO"}

    choice: EnumProperty(name="Scene Origin", items=_choice_items, options={"SKIP_SAVE"})
    confirmed: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, context, properties):
        from .tileset.props import LOCATION_CHOICES

        return next((d for k, _n, d, _v in LOCATION_CHOICES if k == properties.choice), cls.__doc__)

    def invoke(self, context, event):
        if _same_as_shown(context.scene, context.scene.ogc3dtiles, self.choice):
            return {"FINISHED"}
        return ask(
            self,
            context,
            choice_confirmation(context.scene, context.scene.ogc3dtiles, self.choice),
            "Move Origin",
        )

    def draw(self, context):
        draw_dialog(self, self.layout)

    def execute(self, context):
        scene = context.scene
        props = scene.ogc3dtiles
        if _same_as_shown(scene, props, self.choice):
            return {"FINISHED"}
        if self.confirmed and self.choice == "AUTO":
            # the next Start may write over the scene's reference
            scene_georef.allow_write(scene)
        props.location_choice = self.choice
        clear_pending(scene)
        return {"FINISHED"}


def _same_as_shown(scene, props, choice: str) -> bool:
    """The source the dropdown already shows while the add-on follows the georeference it wrote
    from it: picking it again changes nothing (a place, coordinates or dataset are entered under
    it). First Tileset is the exception: picked again, it re-centres at the next Start."""
    return (choice != "AUTO" and props.location_choice == "GEOREF"
            and choice == props.origin_mode and scene_georef.own_reference(scene))


def choice_confirmation(scene, props, choice: str):
    """The dialog a new Location choice needs, or None. Only choices that move the origin by
    themselves ask: Use Scene Georeference (to the reference) and Centre on First Tileset (at
    the next Start). Search, Enter Coordinates and Dataset ask when a place, coordinates or a
    dataset is picked; Keep moves nothing."""
    if choice == props.location_choice:
        return None
    if choice == "GEOREF":
        target = scene_georef.reference_origin(scene)
        own = origin_lla(props)
        own = own if props.origin_valid and not is_local(own) else None
        return scene_georef.confirmation(
            scene, props, target, write=False, when="to the scene's georeference", start=own
        )
    if choice == "AUTO":
        return scene_georef.confirmation(
            scene,
            props,
            None,
            when="to the centre of the first tileset at the next Start",
        )
    return None


class OGC3D_OT_OriginApply(Operator):
    """Move the scene origin to the coordinates or dataset entered above"""

    bl_idname = "ogc3dtiles.origin_apply"
    bl_label = "Move Origin Here"
    bl_options = {"INTERNAL", "UNDO"}

    confirmed: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return pending(context.scene) is not None

    def invoke(self, context, event):
        p = pending(context.scene)
        return ask(
            self,
            context,
            scene_georef.confirmation(context.scene, context.scene.ogc3dtiles, p["lla"]),
            "Move Origin",
        )

    def draw(self, context):
        draw_dialog(self, self.layout)

    def execute(self, context):
        scene = context.scene
        p = pending(scene)
        if p is None:
            return {"CANCELLED"}
        clear_pending(scene)
        props = scene.ogc3dtiles
        if p.get("dataset"):
            from . import ui

            ui.move_to_dataset(scene, p["lla"], p["dataset"], confirmed=True)
        else:
            apply_origin(scene, p["lla"], confirmed=True)
            props.origin_text_status = f"Set: {_fmt(p['lla'])}"
        return {"FINISHED"}


class OGC3D_OT_OriginCancel(Operator):
    """Forget the coordinates or dataset entered above: the origin stays where it is"""

    bl_idname = "ogc3dtiles.origin_cancel"
    bl_label = "Cancel"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        clear_pending(context.scene)
        props = context.scene.ogc3dtiles
        props.origin_text_status = ""
        props.place_status = ""
        return {"FINISHED"}


classes = (OGC3D_OT_LocationChoose, OGC3D_OT_OriginApply, OGC3D_OT_OriginCancel)
