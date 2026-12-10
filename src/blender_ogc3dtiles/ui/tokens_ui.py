"""Tokens and keys in the sidebar: where an entry's token comes from, its Token Override, and
the two buttons that take a token out of the .blend (``tokens.py``).

*Copy to Preferences* puts a token of the file (an entry's or an overlay's override, the
scene's from an older version, the ``key=`` of a Google URL) into the add-on preferences.
*Remove from File* then takes it out of the .blend; it is offered only while the preferences
hold the same token, so nothing is lost. Neither runs on its own: the file keeps what it has
until you click."""
from __future__ import annotations

import bpy
from bpy.props import EnumProperty
from bpy.types import Operator

from .. import tokens

SOURCES = [
    ("ITEM_ION", "Entry's ion token", "The selected entry's Token Override"),
    ("SCENE_ION", "File's ion token", "The Cesium ion token an older version kept in this .blend"),
    ("ITEM_GOOGLE", "Key in the URL", "The key= of the selected entry's Google URL"),
    ("OVERLAY", "Overlay's token", "The selected overlay's Token Override"),
]


def _root_module() -> str:
    return __package__.rpartition(".")[0]


def _prefs(context):
    ad = context.preferences.addons.get(_root_module())
    return ad.preferences if ad is not None else None


def _active(context):
    props = context.scene.ogc3dtiles
    it = (props.tilesets[props.active_tileset]
          if 0 <= props.active_tileset < len(props.tilesets) else None)
    ov = (it.overlays[it.active_overlay]
          if it is not None and 0 <= it.active_overlay < len(it.overlays) else None)
    return props, it, ov


def _source(context, source):
    """(value in the file, preference name, how to clear it) of ``source``, or None."""
    props, it, ov = _active(context)
    if source == "SCENE_ION":
        return (props.cesium_ion_token.strip(), tokens.ION,
                lambda: setattr(props, "cesium_ion_token", ""))
    if source == "ITEM_ION" and it is not None:
        return it.ion_token.strip(), tokens.ION, lambda: setattr(it, "ion_token", "")
    if source == "ITEM_GOOGLE" and it is not None:
        return (tokens.url_key(it.url), tokens.GOOGLE,
                lambda: setattr(it, "url", tokens.strip_key(it.url)))
    if source == "OVERLAY" and ov is not None and ov.kind in tokens.PREFS:
        return ov.key.strip(), tokens.PREFS[ov.kind], lambda: setattr(ov, "key", "")
    return None


class OGC3D_OT_TokenToPrefs(Operator):
    """Copy this token into the add-on preferences (Tokens and Keys), where every file finds it. The
    .blend keeps its copy until you click Remove from File"""
    bl_idname = "ogc3dtiles.token_to_prefs"
    bl_label = "Copy to Preferences"
    bl_options = {"REGISTER", "INTERNAL"}

    source: EnumProperty(items=SOURCES, default="ITEM_ION")

    def execute(self, context):
        prefs = _prefs(context)
        found = _source(context, self.source)
        if prefs is None or found is None or not found[0]:
            self.report({"WARNING"}, "No token to copy")
            return {"CANCELLED"}
        value, name, _clear = found
        current = (getattr(prefs, name, "") or "").strip()
        if current and current != value:
            self.report({"WARNING"},
                        "The preferences already hold another token: clear it there first")
            return {"CANCELLED"}
        setattr(prefs, name, value)
        context.preferences.is_dirty = True          # saved with the preferences
        auto = context.preferences.use_preferences_save
        self.report({"INFO"}, "Copied to the preferences"
                    + ("" if auto else ": save the preferences to keep it"))
        return {"FINISHED"}


class OGC3D_OT_TokenRemove(Operator):
    """Take this token out of the .blend: the add-on preferences hold the same one, which is used
    instead"""
    bl_idname = "ogc3dtiles.token_remove"
    bl_label = "Remove from File"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    source: EnumProperty(items=SOURCES, default="ITEM_ION")

    def execute(self, context):
        found = _source(context, self.source)
        if found is None or not found[0] or found[0] != tokens.pref(found[1]):
            self.report({"WARNING"}, "Copy it to the preferences first")
            return {"CANCELLED"}
        found[2]()
        self.report({"INFO"}, "Removed from the .blend: the preferences' token is used")
        return {"FINISHED"}


def _prefs_button(row, text=""):        # beside a warning: the icon, its name in the tooltip
    op = row.operator("preferences.addon_show", text=text, icon="PREFERENCES")
    op.module = _root_module()


def _file_token_row(layout, value: str, pref_name: str, source: str, what: str) -> None:
    """A token kept in the .blend: Copy to Preferences, or Remove from File once they hold it."""
    row = layout.row(align=True)
    row.active = False
    row.label(text=what)
    if value == tokens.pref(pref_name):
        row.operator("ogc3dtiles.token_remove", text="Remove from File").source = source
    else:
        row.operator("ogc3dtiles.token_to_prefs", text="Copy to Preferences").source = source


def is_ion_entry(it) -> bool:
    url = it.url.strip()
    # ion ids in the URL field: older files
    return it.kind == "ION" or url.startswith("ion://") or url.isdigit()


def is_google_entry(it) -> bool:
    return it.kind == "TILESET" and tokens.is_google_url(it.url)


def entry_token_overridden(it) -> bool:
    """The entry carries its own token: an ion entry's Token Override, or a Google URL's key=."""
    if is_ion_entry(it):
        return bool(it.ion_token.strip())
    return is_google_entry(it) and bool(tokens.url_key(it.url))


def draw_entry_token(layout, it, props) -> None:
    """Under an ion or Google entry's address: where its token comes from when that needs
    saying (no token, or one an older version kept in the file). Its Token Override is in the
    entry's Overrides fold (``draw_entry_override``)."""
    if is_ion_entry(it):
        src = tokens.ion_token_source(it.ion_token, props.cesium_ion_token)
        if not src:
            row = layout.row(align=True)
            row.alert = True
            row.label(text="No Cesium ion token", icon="ERROR")
            _prefs_button(row)
        elif src == "file":
            _file_token_row(layout, props.cesium_ion_token.strip(), tokens.ION, "SCENE_ION",
                            "Token: this file's (older version)")
    elif is_google_entry(it):
        if not tokens.url_key(it.url) and not tokens.pref(tokens.GOOGLE):
            row = layout.row(align=True)
            row.alert = True
            row.label(text="No Google key", icon="ERROR")
            _prefs_button(row)


def draw_entry_override(box, it, props) -> None:
    """The Token Override of an ion or Google entry, in its Overrides fold (nothing for others)."""
    if not (is_ion_entry(it) or is_google_entry(it)):
        return
    box.label(text="Token Override", icon="KEY_HLT")
    if is_ion_entry(it):
        box.prop(it, "ion_token", text="Token")
        if it.ion_token.strip():
            _file_token_row(box, it.ion_token.strip(), tokens.ION, "ITEM_ION",
                            "Saved in this .blend")
        if props.cesium_ion_token.strip() and it.ion_token.strip():
            _file_token_row(box, props.cesium_ion_token.strip(), tokens.ION, "SCENE_ION",
                            "The file also holds an older token")
    else:
        key = tokens.url_key(it.url)
        if key:
            _file_token_row(box, key, tokens.GOOGLE, "ITEM_GOOGLE",
                            "The URL's key= (saved in this .blend)")
        else:
            row = box.row()
            row.active = False
            row.label(text="A key= in the URL overrides the preferences' key")


def draw_overlay_token(layout, ov) -> None:
    """An overlay of a service with a key (ion, Bing, Google): a warning when there is none, and its
    folded Token Override."""
    if ov.kind not in tokens.PREFS:
        return
    if not tokens.overlay_key(ov.kind, ov.key):
        row = layout.row(align=True)
        row.alert = True
        row.label(text={"ION": "No Cesium ion token", "BING": "No Bing key",
                        "GOOGLE": "No Google key"}[ov.kind], icon="ERROR")
        _prefs_button(row)
    from . import _fold
    box = _fold(layout, ov, "show_token", "Token Override", "KEY_HLT")
    if box is not None:
        box.prop(ov, "key", text="Token")
        if ov.key.strip():
            _file_token_row(box, ov.key.strip(), tokens.PREFS[ov.kind], "OVERLAY",
                            "Saved in this .blend")


classes = (OGC3D_OT_TokenToPrefs, OGC3D_OT_TokenRemove)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
