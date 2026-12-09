"""ui/viewport_status.py — streaming progress in the 3D viewport's top-left, like Cycles' samples.

While a stream runs, lines under Blender's own info text (view name, object info, the grid unit of
an axis view, the render engine's text, the Performance and Statistics overlays) say what the
streams are doing:

    3D Tiles · Loading 38 / 120 tiles · 2 tilesets
    3D Tiles · Cache 312 / 1024 MB

then ``3D Tiles · 120 tiles · 2 tilesets`` once nothing is pending. The second line is
cesium-native's tile data in memory against the cache sizes the streams run with; the Python
backend has no such figure.

The streaming tick makes the text (``update``, from counts it keeps anyway); the draw callback
only places and draws it. The viewports are redrawn when the text changes, at most every
REDRAW_S. Hidden with the viewport's overlays or its Text Info overlay, as Blender's own text.

Position, size and colours follow ``view3d_draw_region_info`` (editors/space_view3d/
view3d_draw.cc): the default font at the UI style's widget size times the UI scale; lines
``widget points x UI scale x 1.6`` apart (VIEW3D_OVERLAY_LINEHEIGHT); the first line 0.1 widget
unit under the top of the region's visible rectangle, 0.5 widget unit from its left
(ED_region_visible_rect: toolbar, headers and sidebar overlapping the region are left out). The
lines Blender drew above are counted from the settings it reads; the engine's text and the
Statistics rows are close approximations (Python cannot read where Blender's text stopped)."""
from __future__ import annotations

import time

REDRAW_S = 0.5
_text: list = []                 # the lines to draw, made by update()
_handle = [None]
_redraw = {"t": 0.0, "shown": ()}


def status_lines(loaded: int, pending: int, tilesets: int, paused: int = 0,
                 cache_bytes: int | None = None, cache_mb: int = 0) -> list:
    """The viewport's lines for these counts (no bpy). ``cache_bytes`` None: no cache line."""
    sets = f"{tilesets} tileset" + ("" if tilesets == 1 else "s")
    if pending:
        main = f"3D Tiles · Loading {loaded} / {loaded + pending} tiles · {sets}"
    else:
        main = f"3D Tiles · {loaded} tiles · {sets}"
    if paused:
        main += f" · {paused} paused"
    lines = [main]
    if cache_bytes is not None and cache_mb > 0:
        lines.append(f"3D Tiles · Cache {cache_bytes / 1048576:.0f} / {cache_mb} MB")
    return lines


def update(props, streams, loaded: int, pending: int) -> None:
    """End of a streaming tick: the text from the counts the tick has just made."""
    running = [st for st in streams.values() if st.get("backend") is not None]
    native = [st for st in running if st.get("mode") == "native"]
    cache = None
    if native:
        cache = sum(int((st.get("stats") or {}).get("bytes") or 0) for st in native)
    _text[:] = status_lines(
        loaded, pending, len(running), sum(1 for st in running if st.get("paused")),
        cache, sum(int(st.get("cache_mb", props.native_cache_mb)) for st in native))
    now = time.monotonic()
    shown = tuple(_text)
    if shown != _redraw["shown"] and now - _redraw["t"] >= REDRAW_S:
        _redraw.update(t=now, shown=shown)
        redraw_viewports()


def clear() -> None:
    """Streaming stopped: the lines go at the next redraw, asked for here."""
    had = bool(_text)
    _text.clear()
    _redraw.update(t=0.0, shown=())
    if had:
        try:
            redraw_viewports()
        except Exception:  # noqa: BLE001 — no window manager while Blender quits
            pass


# ── where Blender's info text ends ────────────────────────────────────────────


def _scale(context):
    """(UI scale factor, widget points, widget unit in px, line height in px) as UI_SCALE_FAC,
    U.widget_unit and VIEW3D_OVERLAY_LINEHEIGHT."""
    system = context.preferences.system
    sf = float(system.dpi or 72) / 72.0
    pixel = int(round(system.pixel_size or 1.0))
    widget_unit = int(round(18.0 * sf)) + 2 * pixel
    try:
        points = float(context.preferences.ui_styles[0].widget.points)
    except Exception:  # noqa: BLE001
        points = 11.0
    return sf, points, widget_unit, points * sf * 1.6


def visible_rect(area, region) -> tuple:
    """(xmin, ymin, xmax, ymax) in region pixels, without the regions that overlap it (toolbar,
    headers, sidebar with Region Overlap), as ED_region_visible_rect."""
    xmin, ymin, xmax, ymax = 0, 0, region.width, region.height
    for r in area.regions:
        if r == region or r.type == "WINDOW" or r.width <= 1 or r.height <= 1:
            continue
        x0, y0 = r.x - region.x, r.y - region.y
        x1, y1 = x0 + r.width, y0 + r.height
        if x1 <= 0 or x0 >= region.width or y1 <= 0 or y0 >= region.height:
            continue  # beside the region, not over it
        if r.alignment == "LEFT":
            xmin = max(xmin, x1)
        elif r.alignment == "RIGHT":
            xmax = min(xmax, x0)
        elif r.alignment == "TOP":
            ymax = min(ymax, y0)
        elif r.alignment == "BOTTOM":
            ymin = max(ymin, y1)
    return xmin, ymin, xmax, ymax


_PAINT = {"SCULPT", "VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT"}
_EDIT_ROWS = {"MESH": 4, "ARMATURE": 2, "POINTCLOUD": 1, "CURVE": 2, "SURFACE": 2, "CURVES": 2,
              "FONT": 0}


def _stats_rows(context) -> int:
    """Rows of the Statistics overlay (ED_info_draw_stats), from the active object and its mode.
    Whether anything is selected is read from the active object alone: walking the selection
    would cost as much as the tiles there are."""
    ob = context.view_layer.objects.active
    mode = ob.mode if ob is not None else "OBJECT"
    if ob is None or not ob.select_get():
        return 5 if len(context.view_layer.objects) else 1  # Objects, and the scene's totals
    rows = 1  # Objects n / m
    if ob.type == "GREASEPENCIL":
        return rows + 4
    if mode == "EDIT":
        return rows + _EDIT_ROWS.get(ob.type, 1)
    if mode in _PAINT:
        return rows + 2
    if mode in ("SCULPT_CURVES", "POSE") or ob.type == "LIGHT":
        return rows + 1
    if mode == "OBJECT" and ob.type in ("MESH", "FONT"):
        return rows + 4
    return rows


def text_origin(context, area, region, space) -> tuple:
    """(x, y) of the top of the first line under Blender's info text, and the line step."""
    sf, _points, widget_unit, lh = _scale(context)
    xmin, _ymin, _xmax, ymax = visible_rect(area, region)
    x = int(xmin + 0.5 * widget_unit)
    y = int(ymax - 0.1 * widget_unit)
    view = context.preferences.view
    overlay = space.overlay
    rv3d = region.data
    screen = context.screen
    if (view.show_playback_fps and screen is not None and screen.is_animation_playing
            and not getattr(screen, "is_scrubbing", False)):
        y = int(y - lh)
    elif view.show_view_name:
        y = int(y - lh)
    if view.show_object_info:
        y = int(y - lh)
    if ((overlay.show_floor or overlay.show_axis_x or overlay.show_axis_y or overlay.show_axis_z)
            and rv3d is not None and not rv3d.is_perspective and rv3d.is_orthographic_side_view):
        y = int(y - lh)  # the grid unit of an axis view
    step = int(lh)       # the lines below take it as an int, as Blender does
    engine = context.scene.render.engine
    if space.shading.type == "RENDERED" and not (engine.startswith("BLENDER_EEVEE")
                                                 or engine == "BLENDER_WORKBENCH"):
        y -= step        # the engine's text (Cycles' "Sample 12/1024")
    if getattr(overlay, "show_performance", False):
        y -= step * 4    # a gap, then Evaluation, Synchronization, Total
    if overlay.show_stats:
        y = int(y - 0.6 * step)
        y -= step * _stats_rows(context)
    return x, y, step


def _colors(context, space) -> tuple:
    """(text, outline) as ED_view3d_text_colors_get."""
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

    if sum((a - b) ** 2 for a, b in zip(text, bg, strict=False)) ** 0.5 < 0.5:
        k = 0.33 if gray(text) > 0.5 else 3.0
        text = [min(max(c * k, 0.0), 1.0) for c in text]
    return text, ([0.0, 0.0, 0.0] if gray(text) > 0.4 else [1.0, 1.0, 1.0])


# ── drawing ───────────────────────────────────────────────────────────────────


def _draw():
    if not _text:
        return
    import bpy  # noqa: PLC0415
    try:
        context = bpy.context
        space, area, region = context.space_data, context.area, context.region
        if space is None or space.type != "VIEW_3D" or region is None:
            return
        overlay = space.overlay
        if not overlay.show_overlays or not overlay.show_text:
            return
        if not context.scene.ogc3dtiles.is_streaming:
            return
        windows = [r for r in area.regions if r.type == "WINDOW"]
        if len(windows) > 1 and region != min(windows, key=lambda r: (r.x, -r.y)):
            return  # quad view: the top-left one only, as Blender's text
        import blf  # noqa: PLC0415
        sf, points, _wu, _lh = _scale(context)
        x, y, step = text_origin(context, area, region, space)
        text, outline = _colors(context, space)
        font = 0
        blf.size(font, points * sf)
        blf.enable(font, blf.SHADOW)
        blf.shadow(font, 6, *outline, 0.8)  # 6: an outline, as Blender's info text
        blf.shadow_offset(font, 0, 0)
        blf.color(font, *text, 1.0)
        for line in _text:
            y -= step
            blf.position(font, x, y, 0)
            blf.draw(font, line)
        blf.disable(font, blf.SHADOW)
    except Exception as e:  # noqa: BLE001 — never break the viewport's drawing
        print(f"[3DTiles] viewport status: {e}")


def redraw_viewports() -> None:
    import bpy  # noqa: PLC0415
    wm = bpy.context.window_manager
    for win in wm.windows if wm is not None else ():
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def register():
    import bpy  # noqa: PLC0415
    if _handle[0] is None:
        _handle[0] = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_PIXEL")


def unregister():
    import bpy  # noqa: PLC0415
    if _handle[0] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle[0], "WINDOW")
        _handle[0] = None
    clear()
