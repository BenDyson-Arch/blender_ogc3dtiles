"""ui/viewport_status.py — the streaming status as a line of the 3D viewport's info text.

While a stream runs, a line under Blender's own info text (the view name, the collection / object line, the
grid unit, the render engine's text, the Performance and Statistics overlays) says what 3D Tiles is doing:
``3D Tiles · Loading 38 / 120 tiles · 5 tilesets``, then ``3D Tiles · 120 tiles · 5 tilesets``. A render
that waits for tiles adds a line, errors are drawn in the theme's error colour, and the PLY / mesh tile build
timing of the experimental PLY path is a dimmer last line. Nothing is drawn when no stream runs.

Position, size and colours follow ``view3d_draw_region_info`` (editors/space_view3d/view3d_draw.cc):
* the font is the default one at the UI style's widget size times the UI scale;
* lines are ``widget points × UI scale × 1.6`` apart (VIEW3D_OVERLAY_LINEHEIGHT);
* the first line starts 0.1 widget unit under the top of the region's visible rectangle, 0.5 widget unit
  from its left (ED_region_visible_rect: the toolbar, headers and sidebar overlapping the region are left out);
* the lines Blender drew above are counted from the same settings Blender reads (Preferences > Interface >
  View Name / Object Info, the grid unit of an orthographic axis view, the engine's text in Rendered shading,
  the Performance and Statistics overlays, whose number of rows depends on the mode and the selection).
The engine's text is counted as one line in Rendered shading with an engine other than EEVEE and Workbench,
and the Statistics rows are worked out from the active object and the selection, not read: both are close
approximations of what Blender draws, not a reading of it (Python cannot get the y where Blender stopped).

Drawn in the viewport the tiles are streamed for (Stream For: 3D viewport, the largest one); with a camera,
in every 3D viewport. A timer redraws those viewports when the text changes, not at every streaming tick.
Hidden with the viewport's overlays, or its Text Info overlay, or the preference Show Status in Viewport.
"""
from __future__ import annotations

import bpy
import blf

TIMER_S = 0.25
_handle = [None]
_last = [None]


def _pref(name, default):
    from ..io import addon_pref
    return addon_pref(name, default)


def _enum_name(data, prop: str) -> str:
    value = getattr(data, prop)
    for item in data.bl_rna.properties[prop].enum_items:
        if item.identifier == value:
            return item.name
    return str(value)


def status_lines(scene) -> list:
    """[(text, kind)], kind "info", "dim" or "error"; empty when no stream runs."""
    props = getattr(scene, "ogc3dtiles", None)
    if props is None or not props.is_streaming:
        return []
    from . import _state
    streams = list(_state["streams"].values())
    running = [st for st in streams if st.get("backend") is not None]
    loaded = sum(len(st["tiles"]) for st in running)
    pending = sum(int(st.get("pending", 0) or 0) for st in running if not st.get("paused"))
    n = len(running)
    sets = f"{n} tileset" + ("" if n == 1 else "s")
    if not running:
        main = "3D Tiles · Connecting…" if not any(st.get("error") for st in streams) else "3D Tiles"
    elif pending:
        main = f"3D Tiles · Loading {loaded} / {loaded + pending} tiles · {sets}"
    else:
        main = f"3D Tiles · {loaded} tiles · {sets}"
    paused = sum(1 for st in running if st.get("paused"))
    if paused:
        main += f" · {paused} paused"
    if props.view_source != "VIEWPORT":
        main += f" · for {_enum_name(props, 'view_source')}"
    factor = float(_state.get("cap_factor", 1.0) or 1.0)
    if props.max_elements_m > 0 and factor > 1.0:
        main += f" · {factor:.2f}× coarser (points cap)"
    lines = [(main, "info")]
    from . import memory_status
    mem = memory_status()
    if mem:
        lines.append((f"3D Tiles · {mem}", "info"))
    req = _state.get("render_req")
    prog = _state.get("render_progress") or ""
    if req is not None:
        lines.append((f"3D Tiles · Render: waiting for the tiles of frame {req.get('frame', '?')}", "info"))
    elif prog and not prog.startswith(("done", "cancelled")):
        lines.append((f"3D Tiles · Render: {prog}", "info"))
    for st in streams:
        if st.get("error"):
            lines.append((f"3D Tiles · {st.get('name', '')}: {str(st['error'])[:90]}", "error"))
    if (props.status_text or "").startswith("tick error"):
        lines.append((f"3D Tiles · {props.status_text[:100]}", "error"))
    from ..io import ply_tiles
    ab = ply_tiles.stats_text()
    if ab and running and (ply_tiles.enabled() or ply_tiles.STATS["ply"][0]):
        lines.append((ab + ("  (PLY on)" if ply_tiles.enabled() else "  (PLY off)"), "dim"))
    return lines


# ── where Blender's info text ends ────────────────────────────────────────────

def _scale():
    """(UI scale factor, widget unit in px, line height in px) as UI_SCALE_FAC, U.widget_unit and
    VIEW3D_OVERLAY_LINEHEIGHT."""
    system = bpy.context.preferences.system
    sf = float(getattr(system, "dpi", 72) or 72) / 72.0
    pixel = int(round(getattr(system, "pixel_size", 1.0) or 1.0))
    widget_unit = int(round(18.0 * sf)) + 2 * pixel
    try:
        points = float(bpy.context.preferences.ui_styles[0].widget.points)
    except Exception:                                # noqa: BLE001
        points = 11.0
    return sf, points, widget_unit, points * sf * 1.6


def visible_rect(area, region) -> tuple:
    """(xmin, ymin, xmax, ymax) in region pixels, without the regions that overlap it (toolbar, headers,
    sidebar with Region Overlap), as ED_region_visible_rect."""
    xmin, ymin, xmax, ymax = 0, 0, region.width, region.height
    for r in area.regions:
        if r == region or r.type == "WINDOW" or r.width <= 1 or r.height <= 1:
            continue
        x0, y0 = r.x - region.x, r.y - region.y
        x1, y1 = x0 + r.width, y0 + r.height
        if x1 <= 0 or x0 >= region.width or y1 <= 0 or y0 >= region.height:
            continue                                 # beside the region, not over it
        if r.alignment == "LEFT":
            xmin = max(xmin, x1)
        elif r.alignment == "RIGHT":
            xmax = min(xmax, x0)
        elif r.alignment == "TOP":
            ymax = min(ymax, y0)
        elif r.alignment == "BOTTOM":
            ymin = max(ymin, y1)
    return xmin, ymin, xmax, ymax


_SCULPT_MODES = {"SCULPT", "VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT"}


def _stats_rows(context) -> int:
    """Rows of the Statistics overlay (ED_info_draw_stats), from the active object, its mode and the
    selection."""
    view_layer = context.view_layer
    ob = view_layer.objects.active
    mode = ob.mode if ob is not None else "OBJECT"
    any_selected = bool(context.selected_objects)
    if not any_selected:
        if len(view_layer.objects):
            return 5                                 # Objects, and the scene's totals
        if mode not in _SCULPT_MODES and mode != "SCULPT_CURVES":
            return 1
        rows = 0
    else:
        rows = 1                                     # Objects n / m
    if ob is None:
        return rows
    if ob.type == "GREASEPENCIL":
        return rows + 4
    if mode == "EDIT":
        return rows + {"MESH": 4, "ARMATURE": 2, "POINTCLOUD": 1, "CURVE": 2, "SURFACE": 2,
                       "CURVES": 2, "FONT": 0}.get(ob.type, 1)
    if mode in _SCULPT_MODES:
        return rows + 2
    if mode in ("SCULPT_CURVES", "POSE") or ob.type == "LIGHT":
        return rows + 1
    if mode == "OBJECT" and ob.type in ("MESH", "FONT"):
        return rows + 4
    return rows


def _engine_text_lines(context, space) -> int:
    if space.shading.type != "RENDERED":
        return 0
    engine = context.scene.render.engine
    return 0 if engine.startswith("BLENDER_EEVEE") or engine == "BLENDER_WORKBENCH" else 1


def text_origin(context, area, region, space) -> tuple:
    """(x, y) of the baseline of the first line under Blender's info text, and the line step."""
    sf, _points, widget_unit, lh = _scale()
    xmin, _ymin, _xmax, ymax = visible_rect(area, region)
    x = int(xmin + 0.5 * widget_unit)
    y = int(ymax - 0.1 * widget_unit)
    view = context.preferences.view
    overlay = space.overlay
    rv3d = region.data
    screen = context.screen
    if view.show_playback_fps and screen is not None and screen.is_animation_playing \
            and not getattr(screen, "is_scrubbing", False):
        y = int(y - lh)
    elif view.show_view_name:
        y = int(y - lh)
    if view.show_object_info:
        y = int(y - lh)
    if (overlay.show_floor or overlay.show_axis_x or overlay.show_axis_y or overlay.show_axis_z) \
            and rv3d is not None and not rv3d.is_perspective and rv3d.is_orthographic_side_view:
        y = int(y - lh)                              # the grid unit of an axis view
    step = int(lh)                                   # the lines below take it as an int, as Blender does
    y -= step * _engine_text_lines(context, space)
    if getattr(overlay, "show_performance", False):
        y -= step * 4                                # a gap, then Evaluation, Synchronization, Total
    if overlay.show_stats:
        y = int(y - 0.6 * step)
        y -= step * _stats_rows(context)
    return x, y, step


# ── colours, as ED_view3d_text_colors_get ─────────────────────────────────────

def _colors(context, space) -> tuple:
    theme = context.preferences.themes[0]
    text = list(theme.view_3d.space.text_hi)[:3]
    shading = space.shading
    if shading.background_type == "VIEWPORT":
        bg = list(shading.background_color)[:3]
    elif shading.background_type == "WORLD" and context.scene.world is not None:
        bg = list(context.scene.world.color)[:3]
    else:
        bg = list(theme.view_3d.space.gradients.high_gradient)[:3]

    def gray(c):
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    if sum((a - b) ** 2 for a, b in zip(text, bg)) ** 0.5 < 0.5:
        k = 0.33 if gray(text) > 0.5 else 3.0
        text = [min(max(c * k, 0.0), 1.0) for c in text]
    shadow = [0.0, 0.0, 0.0] if gray(text) > 0.4 else [1.0, 1.0, 1.0]
    error = list(theme.user_interface.wcol_state.error)[:3]
    return text, shadow, error


# ── drawing ───────────────────────────────────────────────────────────────────

def _streamed_here(context, area, region) -> bool:
    props = context.scene.ogc3dtiles
    windows = [r for r in area.regions if r.type == "WINDOW"]
    if len(windows) > 1 and region != min(windows, key=lambda r: (r.x, -r.y)):
        return False                                 # quad view: the top-left one only, as Blender's text
    if props.view_source == "VIEWPORT" or (props.view_source == "COLLECTION" and props.view_collection_viewport):
        from ..camera import find_view3d
        _r3d, best = find_view3d()
        return best is None or any(r == best for r in area.regions)
    return True                                      # a camera decides: every viewport shows it


def _draw():
    try:
        context = bpy.context
        space, area, region = context.space_data, context.area, context.region
        if space is None or space.type != "VIEW_3D" or region is None or region.type != "WINDOW":
            return
        overlay = space.overlay
        if not overlay.show_overlays or not overlay.show_text or not _pref("show_viewport_status", True):
            return
        lines = status_lines(context.scene)
        if not lines or not _streamed_here(context, area, region):
            return
        sf, points, _wu, _lh = _scale()
        x, y, step = text_origin(context, area, region, space)
        text, shadow, error = _colors(context, space)
        font = 0
        blf.size(font, points * sf)
        blf.enable(font, blf.SHADOW)
        blf.shadow(font, 6, *shadow, 0.8)            # 6: outline, as Blender's info text
        blf.shadow_offset(font, 0, 0)
        for s, kind in lines:
            y -= step
            if kind == "error":
                blf.color(font, *error, 1.0)
            elif kind == "dim":
                blf.color(font, *text, 0.6)
            else:
                blf.color(font, *text, 1.0)
            blf.position(font, x, y, 0)
            blf.draw(font, s)
        blf.disable(font, blf.SHADOW)
    except Exception as e:                           # noqa: BLE001 — never break the viewport's drawing
        print(f"[3DTiles] viewport status: {e}")


def redraw_viewports() -> None:
    wm = bpy.context.window_manager
    for win in (wm.windows if wm is not None else ()):
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                for r in area.regions:
                    if r.type == "WINDOW":
                        r.tag_redraw()


def _tick():
    """Redraws the 3D viewports when the status text changes (not at every streaming tick)."""
    try:
        lines = status_lines(bpy.context.scene) if _pref("show_viewport_status", True) else []
    except Exception:                                # noqa: BLE001 — no scene during file load
        return 1.0
    key = tuple(lines)
    if key != _last[0]:
        _last[0] = key
        redraw_viewports()
    return TIMER_S if lines else 1.0


def register():
    if _handle[0] is None:
        _handle[0] = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_PIXEL")
    if not bpy.app.background and not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=1.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    if _handle[0] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle[0], "WINDOW")
        _handle[0] = None
    _last[0] = None
