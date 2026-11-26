"""Tileset roots placed in BlenderGIS's GeoScene frame (issue 6, step 1): the Blender side of ``tileset/georef.py``.

With the GeoScene keys (``SRID``, ``crs x``, ``crs y``) on the scene and *Use Scene Georeference* ticked:

- ``start``: Start puts the scene origin at the geodetic position of (crs x, crs y), on the ellipsoid, whatever
  the origin mode, so every tileset is placed from that point and the curvature error is smallest there;
- ``place_root``: once a stream knows its root bounding volume, its root Empty gets the fitted transform
  (rotation about Z, horizontal scale, translation; ``georef.fit_root``). It is computed once and stays while
  tiles stream in: they are children of the root, placed in the ENU frame as before;
- ``tick``: on every streaming tick, the keys and the box are compared with those the fits were made from.
  New keys move the origin, so the streams restart there (as after a place search); the box unticked takes the
  fits off, ticked again puts them back;
- ``draw``: the box and one status line, in Scene Origin.

A tileset that is not georeferenced (its own local frame) gets no fit. Without pyproj, or BlenderGIS able to
reproject the CRS offline, there is no sync: plain ENU, as without the keys, and the status line says why.

Persistence rule. A root's local matrix reads as U @ F. F is the fit the add-on wrote last; it is recorded on
the root itself (``ROOT_KEY``, 16 doubles), so it survives saving, reopening and undo. U is everything else:
a move, turn or scale made by hand, Match Height. A new fit replaces F and keeps U; unticking the box leaves U
alone. The add-on never overwrites a transform made by hand: it only swaps its own factor. A root without the
record (one just made, or one whose record was deleted) has U = its whole transform, and gets the fit on top.
"""
from __future__ import annotations

import importlib
import math
import sys
from types import SimpleNamespace

import bpy
import numpy as np

from .tileset import georef
from .tileset.origin import origin_lla, set_origin

ROOT_KEY = "ogc3dtiles_georef_fit"

# the keys and box the fits were made from, and what came of them; ``preview`` is the same for the panel
# while nothing streams
_live = {"sig": None, "geo": None, "why": ""}
_preview = {"sig": None, "geo": None, "why": ""}
_projections: dict = {}


def signature(scene, props) -> tuple:
    """What the fits depend on, cheap to read on every tick."""
    return (bool(props.use_scene_georef),) + tuple(_plain(scene.get(k)) for k in georef.GEOSCENE_KEYS)


def _plain(v):
    return v if isinstance(v, (str, int, float, type(None))) else str(v)


# ── the projection ─────────────────────────────────────────────────────────────────────────────────────────────
def blendergis():
    """BlenderGIS's ``core`` modules (reproj, srs, settings, checkdeps) when that add-on is enabled, else None."""
    for key in bpy.context.preferences.addons.keys():
        mod = sys.modules.get(key)
        name = (getattr(mod, "bl_info", None) or {}).get("name", "")
        if name != "BlenderGIS" and not key.rpartition(".")[2].lower().startswith("blendergis"):
            continue
        try:
            core = key + ".core"
            return SimpleNamespace(reproj=importlib.import_module(core + ".proj.reproj"),
                                   srs=importlib.import_module(core + ".proj.srs"),
                                   settings=importlib.import_module(core + ".settings").settings,
                                   checkdeps=importlib.import_module(core + ".checkdeps"))
        except Exception as e:                       # noqa: BLE001 — another add-on of that name, or a broken one
            print(f"[3DTiles] BlenderGIS found as {key} but its reprojection is not usable: {e}")
    return None


def _projection(srid: str) -> georef.Projection:
    proj = _projections.get(srid)
    if proj is None:
        proj = _projections[srid] = georef.select_projection(srid, blendergis())
    return proj


class _Geo(SimpleNamespace):
    """keys (GeoKeys), proj (Projection), origin (lat, lon, h)."""


def _evaluate(scene, props):
    """(_Geo, "") when the sync is on, else (None, why)."""
    if not props.use_scene_georef:
        return None, "unticked, plain ENU"
    try:
        keys = georef.read_keys(scene)
        if keys is None:
            return None, "no SRID, crs x and crs y on the scene"
        proj = _projection(keys.srid)
        return _Geo(keys=keys, proj=proj, origin=georef.georef_origin(keys, proj)), ""
    except georef.GeorefError as e:
        return None, str(e)


def _same_place(a, b) -> bool:
    return a is not None and b is not None and abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9 \
        and abs(a[2] - b[2]) < 1e-4


# ── Start ──────────────────────────────────────────────────────────────────────────────────────────────────────
def start(scene, props) -> bool:
    """At Start, before any tileset: True when the scene origin was put at the GeoScene origin."""
    sig = signature(scene, props)
    geo, why = _evaluate(scene, props)
    _live.update(sig=sig, geo=geo, why=why)
    if geo is None:
        if georef.has_keys(scene):
            print(f"[3DTiles] GeoScene: no sync ({why})")
        return False
    lat, lon, h = geo.origin
    set_origin(props, lat, lon, h)
    props.origin_valid = True
    k = geo.keys
    print(f"[3DTiles] Scene origin from GeoScene {k.srid} ({k.x:.3f}, {k.y:.3f}): lat={lat:.8f} lon={lon:.8f} "
          f"h={h:.1f} m, {geo.proj.backend}")
    if k.lat is not None and k.lon is not None:
        x, y = geo.proj.forward(np.array([k.lon]), np.array([k.lat]))
        d = math.hypot(float(x[0]) - k.x, float(y[0]) - k.y)
        if d > 1.0:
            print(f"[3DTiles] GeoScene latitude / longitude are {d:.1f} m from crs x / crs y: crs x / y are used")
    return True


def pins_origin(scene) -> bool:
    """The scene origin belongs to the GeoScene while the tilesets are fitted to it (no Globe re-anchoring)."""
    return _live["geo"] is not None and signature(scene, scene.ogc3dtiles) == _live["sig"]


# ── the roots ──────────────────────────────────────────────────────────────────────────────────────────────────
def _recorded(root):
    try:
        v = [float(x) for x in root[ROOT_KEY]]
    except Exception:                                # noqa: BLE001 — no record, or not 16 numbers
        return None
    return np.asarray(v, np.float64).reshape(4, 4) if len(v) == 16 else None


def set_root_fit(root, fit) -> None:
    """Swap the fit on ``root`` for ``fit`` (a georef.Fit, or None to take it off); see the persistence rule."""
    from mathutils import Matrix
    new = fit.as_array() if fit is not None else None
    old = _recorded(root)
    if old is None and new is None:
        return
    basis = [list(r) for r in root.matrix_basis]
    root.matrix_basis = Matrix(georef.compose(basis, old, new).tolist())
    if new is None:
        del root[ROOT_KEY]
    else:
        root[ROOT_KEY] = [float(v) for v in new.ravel()]
    bpy.context.view_layer.update()                  # tiles built next in this tick read the root's world matrix


def _apply(scene, props, st) -> None:
    root = bpy.data.objects.get(st.get("root_obj") or "")
    geo = _live["geo"]
    fit = None
    if geo is not None and st.get("frame") is None and st.get("georef_volume") is not None:
        try:
            fit = georef.fit_root(origin_lla(props), geo.keys, geo.proj, st["georef_volume"])
        except georef.GeorefError as e:
            st["georef_error"] = str(e)
            print(f"[3DTiles] GeoScene fit for {st.get('name')}: {e}")
        else:
            st.pop("georef_error", None)
            print(f"[3DTiles] GeoScene fit for {st.get('name')}: rotation {fit.rotation_deg:+.5f} deg, scale "
                  f"{fit.scale:.7f}, offset ({fit.matrix[0][3]:.4f}, {fit.matrix[1][3]:.4f}, "
                  f"{fit.matrix[2][3]:.4f}); residual rms {fit.rms_m * 1e3:.2f} mm, max {fit.max_m * 1e3:.2f} mm "
                  f"over {fit.samples} points {fit.radius_m:.0f} m around, at h={fit.height_m:.1f} m")
    st["georef_fit"] = fit
    if root is not None:
        set_root_fit(root, fit)
    st["last_sig"] = None                            # the root moved: select again


def place_root(scene, props, st, volume) -> None:
    """A stream knows its root volume (and its frame): fit its root Empty, when the sync is on."""
    st["georef_volume"] = volume
    if _live["geo"] is not None or st.get("root_obj") and _recorded(bpy.data.objects.get(st["root_obj"])):
        _apply(scene, props, st)


def _refresh(scene, props, streams, can_restart: bool) -> str:
    """Keys or box changed: "restart" when the origin has to move, else the fits are redone ("refit")."""
    geo, why = _evaluate(scene, props)
    _live.update(sig=signature(scene, props), geo=geo, why=why)
    if geo is not None and not _same_place(origin_lla(props), geo.origin):
        if can_restart:
            return "restart"
        _live.update(geo=None, why="the GeoScene origin moved: applies at the next Start")
    for st in streams.values():
        _apply(scene, props, st)
    return "refit"


def tick(scene, props, streams) -> str:
    """Every streaming tick: "" when nothing changed, "refit", or "restart" (the caller restarts the streams)."""
    if signature(scene, props) != _live["sig"]:
        out = _refresh(scene, props, streams, can_restart=True)
        print(f"[3DTiles] GeoScene changed: {out}" + (f" ({_live['why']})" if _live["why"] else ""))
        return out
    if _live["geo"] is not None:                     # a root made again (deleted by hand) gets its fit back
        for st in streams.values():
            root = bpy.data.objects.get(st.get("root_obj") or "")
            if st.get("georef_fit") is not None and root is not None and ROOT_KEY not in root:
                _apply(scene, props, st)
    return ""


def on_toggle(scene) -> None:
    """The box was clicked. While streaming, the next tick takes it; otherwise the roots that stay on screen
    take the fit off, or get it back when the origin is still the GeoScene's."""
    props = scene.ogc3dtiles
    if props.is_streaming:
        return
    from . import ui
    _refresh(scene, props, ui._state["streams"], can_restart=False)


# ── the panel ──────────────────────────────────────────────────────────────────────────────────────────────────
def status(scene, props):
    """(text, icon) of the status line."""
    from . import ui
    sig = signature(scene, props)
    if props.is_streaming and sig == _live["sig"]:
        geo, why = _live["geo"], _live["why"]
    else:
        if sig != _preview["sig"]:
            geo, why = _evaluate(scene, props)
            _preview.update(sig=sig, geo=geo, why=why)
        geo, why = _preview["geo"], _preview["why"]
    if geo is None:
        return (why[:1].upper() + why[1:], "CHECKBOX_DEHLT") if not props.use_scene_georef else \
            ("No sync: " + why, "ERROR")
    streams = ui._state["streams"]
    item = props.tilesets[props.active_tileset] if 0 <= props.active_tileset < len(props.tilesets) else None
    order = ([streams.get(item.uid)] if item is not None else []) + list(streams.values())
    for st in order:
        if st is not None and st.get("georef_error"):
            return "No fit: " + st["georef_error"], "ERROR"
        if st is not None and st.get("georef_fit") is not None and sig == _live["sig"]:
            return georef.describe(st["georef_fit"], geo.keys.srid, geo.proj.backend), "CHECKMARK"
    return f"{geo.keys.srid}  {geo.proj.backend}  (fitted at Start)", "INFO"


def draw(layout, scene, props) -> None:
    """The box and the status line, only when the scene has GeoScene keys."""
    if not georef.has_keys(scene):
        return
    layout.prop(props, "use_scene_georef")
    text, icon = status(scene, props)
    layout.label(text=text, icon=icon)
