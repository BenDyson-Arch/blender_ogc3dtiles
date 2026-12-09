"""Tileset roots placed in BlenderGIS's GeoScene frame (issue 6, step 1): the Blender side of
``tileset/georef.py``.

With the GeoScene keys (``SRID``, ``crs x``, ``crs y``) on the scene and *Use Scene Georeference*
ticked:

- ``start``: Start puts the scene origin at the geodetic position of (crs x, crs y), on the
  ellipsoid, whatever the origin mode, so every tileset is placed from that point and the
  curvature error is smallest there;
- ``place_root``: once a stream knows its root bounding volume, its root Empty gets the fitted
  transform (rotation about Z, horizontal scale, translation; ``georef.fit_root``). It is
  computed once and stays while tiles stream in: they are children of the root, placed in the ENU
  frame as before;
- ``tick``: on every streaming tick, the keys and the box are compared with those the fits were
  made from. New keys move the origin, so the streams restart there (as after a place search);
  the box unticked takes the fits off, ticked again puts them back;
- ``detect``: which georeference the scene already has, if any (BlenderGIS's GeoScene keys, a
  GeoTools project: its CRS, or its Anchor point when there are no keys). Location offers it as
  the default choice;
- ``status`` / ``details``: one line, and the details behind it, for Location (no UI code here);
- ``scene_crs`` / ``crs_projection``: the CRS the origin is shown and entered in, through the
  same projection helpers as the fits.

The scene has one reference (``tileset/scene_ref.py`` has the rules). When the add-on sets its
own origin (Location's other choices) on a scene without one, ``adopt`` writes a full one by
itself, all five keys, in the origin's UTM zone, and from then on the add-on follows it like any
other. Writing the keys moves nothing, so a first reference does not ask, other objects or not. A
reference set by anything else is never written over (``may_write``); the add-on's own earlier one
is replaced with the move that replaces it, which asks first (``confirmation``: the dialog's
lines; ``origin_change`` has the operators). ``latitude`` / ``longitude`` are never written alone.

A GeoTools Anchor project (``scene.geotools``: placement mode ANCHOR, ``anchor_lat`` /
``anchor_lon`` / ``anchor_height`` as the text of a float64), on a scene without GeoScene keys,
puts the scene origin at its anchor and nothing else: no fit, and its heading and scene offset
are not applied. While the add-on follows a reference nothing is written to the GeoScene keys,
and GeoTools' properties are never written.

A tileset that is not georeferenced (its own local frame) gets no fit. Without pyproj, or
BlenderGIS able to reproject the CRS offline, there is no sync: plain ENU, as without the keys,
and the status line says why.

Persistence rule. A root's local matrix reads as U @ F. F is the fit the add-on wrote last; it is
recorded on the root itself (``ROOT_KEY``, 16 doubles), so it survives saving, reopening and
undo. U is everything else: a move, turn or scale made by hand, Match Height. A new fit replaces
F and keeps U; unticking the box leaves U alone. The add-on never overwrites a transform made by
hand: it only swaps its own factor. A root without the record (one just made, or one whose record
was deleted) has U = its whole transform, and gets the fit on top."""

from __future__ import annotations

import importlib
import math
import sys
from dataclasses import dataclass
from types import SimpleNamespace

import bpy
import numpy as np

from .tileset import georef, scene_ref
from .tileset.origin import is_local, origin_lla, set_origin

ROOT_KEY = "ogc3dtiles_georef_fit"

# the keys and box the fits were made from, and what came of them; ``preview`` is the same for the
# panel while nothing streams
_live = {"sig": None, "geo": None, "why": ""}
_preview = {"sig": None, "geo": None, "why": ""}
_projections: dict = {}


def signature(scene, props) -> tuple:
    """What the fits depend on, cheap to read on every tick."""
    return (
        (bool(props.use_scene_georef),)
        + tuple(_plain(scene.get(k)) for k in georef.GEOSCENE_KEYS)
        + _geotools_signature(scene)
    )


# ── what the scene already has
# ─────────────────────────────────────────────────────────────────────────────────
GEOTOOLS_ANCHOR = ("anchor_lat", "anchor_lon", "anchor_height")
GEOTOOLS_EXTRA = ("heading", "scene_offset_x", "scene_offset_y", "scene_offset_z")
OURS = "this add-on"


@dataclass(frozen=True)
class Found:
    """A georeference found on the scene. ``kind``: "crs" (GeoScene keys) or "anchor" (a GeoTools
    anchor point, ``lla``). ``source``: "BlenderGIS" or "GeoTools". ``problem``: why it can't
    be used, else ""."""

    kind: str
    source: str
    crs: str = ""
    lla: tuple | None = None
    note: str = ""
    problem: str = ""


def _geotools(scene):
    """GeoTools' project of the scene (``scene.geotools``), when that add-on is enabled."""
    try:
        return getattr(scene, "geotools", None)
    # noqa: BLE001 — a scene being freed, a broken add-on
    except Exception:
        return None


def _geotools_signature(scene) -> tuple:
    gt = _geotools(scene)
    if gt is None:
        return ()
    return (str(getattr(gt, "placement_mode", "")),) + tuple(
        str(getattr(gt, a, "")) for a in GEOTOOLS_ANCHOR
    )


def _float_text(value) -> float | None:
    """GeoTools keeps its numbers as the text of a float64 (``repr``): the float, or None."""
    try:
        v = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def detect(scene) -> Found | None:
    """The georeference the scene already has, in this order:

    1. any of BlenderGIS's GeoScene keys (``SRID``, ``crs x``, ``crs y``): a CRS georeference.
    Its source is
       this add-on (``OURS``) when they are the ones it wrote last; GeoTools keeps a CRS project
       in the same keys, so else its source is GeoTools when ``scene.geotools`` is a CRS project
       (placement mode SOURCE_CRS), else BlenderGIS. Incomplete or unreadable keys are still
       found, with the problem, since they are someone else's and are never overwritten;
    2. else a GeoTools Anchor project: its anchor latitude, longitude and height; 3. else nothing
    (a GeoTools Local project, or a CRS one whose CRS the keys can't hold, has no place to use).

    ``latitude`` / ``longitude`` alone are not a georeference (half of one, as older versions of
    this add-on wrote): they count as keys already there when the add-on writes
    (``scene_ref.state``), nothing more."""
    gt = _geotools(scene)
    mode = str(getattr(gt, "placement_mode", "") or "") if gt is not None else ""
    if georef.has_keys(scene):
        source = (
            OURS
            if scene_ref.written_by_us(scene)
            else "GeoTools"
            if mode == "SOURCE_CRS"
            else "BlenderGIS"
        )
        try:
            keys = georef.read_keys(scene)
        except georef.GeorefError as e:
            return Found("crs", source, _plain(scene.get(georef.SRID_KEY)) or "", problem=str(e))
        if keys is None:
            return Found(
                "crs",
                source,
                str(scene.get(georef.SRID_KEY, "") or ""),
                problem="incomplete: SRID, crs x and crs y are needed",
            )
        return Found("crs", source, keys.srid)
    if mode == "ANCHOR":
        lat, lon, h = (_float_text(getattr(gt, a, None)) for a in GEOTOOLS_ANCHOR)
        if lat is None or lon is None or h is None:
            return Found(
                "anchor",
                "GeoTools",
                problem="the anchor's latitude, longitude or height is not a number",
            )
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return Found("anchor", "GeoTools", problem="the anchor is outside -90..90, -180..180")
        moved = any((_float_text(getattr(gt, a, 0)) or 0.0) != 0.0 for a in GEOTOOLS_EXTRA)
        return Found(
            "anchor",
            "GeoTools",
            lla=(lat, lon, h),
            note="its heading and scene offset are not applied" if moved else "",
        )
    return None


def scene_crs(scene) -> str:
    """The projected CRS the scene works in, for showing and entering the origin: the GeoScene
    SRID, else a GeoTools CRS project's own CRS. "" when there is none (or it can't be read)."""
    found = detect(scene)
    if found is not None and found.kind == "crs" and found.crs and not found.problem:
        return found.crs
    gt = _geotools(scene)
    if gt is not None and str(getattr(gt, "placement_mode", "")) == "SOURCE_CRS":
        return str(getattr(gt, "crs", "") or "").strip()
    return ""


_crs_failures: dict = {}


def crs_projection(crs: str):
    """(Projection, "") for showing and entering coordinates in ``crs``, or (None, why): pyproj,
    else BlenderGIS's offline maths (WGS84 UTM, Web Mercator), never its web service."""
    crs = (crs or "").strip()
    if not crs:
        return None, "no CRS"
    if crs.isdigit():
        crs = f"EPSG:{crs}"
    try:
        return _projection(crs), ""
    except georef.GeorefError as e:
        _crs_failures[crs] = str(e)
        return None, str(e)


def to_crs(proj, lat: float, lon: float) -> tuple[float, float]:
    x, y = proj.forward(np.array([lon], np.float64), np.array([lat], np.float64))
    return float(x[0]), float(y[0])


def from_crs(proj, e: float, n: float) -> tuple[float, float]:
    """(lat, lon) of easting / northing ``e``, ``n``. GeorefError outside the CRS."""
    lon, lat = proj.inverse(np.array([e], np.float64), np.array([n], np.float64))
    lat, lon = float(lat[0]), float(lon[0])
    if not (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    ):
        raise georef.GeorefError(f"E {e:g}, N {n:g} is outside {proj.srid}")
    return lat, lon


def _plain(v):
    return v if isinstance(v, (str, int, float, type(None))) else str(v)


# ── the projection
# ─────────────────────────────────────────────────────────────────────────────────────────────
def blendergis():
    """BlenderGIS's ``core`` modules (reproj, srs, settings, checkdeps) when that add-on is
    enabled, else None."""
    for key in bpy.context.preferences.addons.keys():
        mod = sys.modules.get(key)
        name = (getattr(mod, "bl_info", None) or {}).get("name", "")
        if name != "BlenderGIS" and not key.rpartition(".")[2].lower().startswith("blendergis"):
            continue
        try:
            core = key + ".core"
            return SimpleNamespace(
                reproj=importlib.import_module(core + ".proj.reproj"),
                srs=importlib.import_module(core + ".proj.srs"),
                settings=importlib.import_module(core + ".settings").settings,
                checkdeps=importlib.import_module(core + ".checkdeps"),
            )
        # noqa: BLE001 — another add-on of that name, or a broken one
        except Exception as e:
            print(f"[3DTiles] BlenderGIS found as {key} but its reprojection is not usable: {e}")
    return None


def _projection(srid: str) -> georef.Projection:
    proj = _projections.get(srid)
    if proj is None:
        bgis = None if georef._import_pyproj() is not None else blendergis()  # pyproj first
        proj = _projections[srid] = georef.select_projection(srid, bgis)
    return proj


class _Geo(SimpleNamespace):
    """found (Found), keys (GeoKeys) and proj (Projection) for a CRS (None for an anchor), origin
    (lat, lon, h)."""


def _evaluate(scene, props):
    """(_Geo, "") when the sync is on, else (None, why)."""
    if not props.use_scene_georef:
        return None, "not used: the tilesets are placed by the Scene Origin mode"
    found = detect(scene)
    if found is None:
        return None, "no georeference on the scene"
    if found.problem:
        return None, found.problem
    if found.kind == "anchor":
        return _Geo(found=found, keys=None, proj=None, origin=found.lla), ""
    try:
        keys = georef.read_keys(scene)
        proj = _projection(keys.srid)
        return _Geo(found=found, keys=keys, proj=proj, origin=georef.georef_origin(keys, proj)), ""
    except georef.GeorefError as e:
        return None, str(e)


def _same_place(a, b) -> bool:
    return (
        a is not None
        and b is not None
        and abs(a[0] - b[0]) < 1e-9
        and abs(a[1] - b[1]) < 1e-9
        and abs(a[2] - b[2]) < 1e-4
    )


# ── Start
# ──────────────────────────────────────────────────────────────────────────────────────────────────
def start(scene, props, decided: bool = False) -> bool:
    """At Start, before any tileset: True when the scene origin was put at the GeoScene origin.
    ``decided``: the Location choice has already set the origin (Enter Coordinates, a picked
    place or dataset, Keep): it is written as the scene's reference when it may be
    (``adopt``), and followed from then on."""
    sig = signature(scene, props)
    geo, why = _evaluate(scene, props)
    _live.update(sig=sig, geo=geo, why=why)
    if geo is None:
        if detect(scene) is not None:
            print(f"[3DTiles] Scene georeference: not used ({why})")
        if decided and props.origin_valid and not is_local(origin_lla(props)):
            lat, lon, _h = origin_lla(props)
            return bool(adopt(scene, props, lat, lon))
        return False
    lat, lon, h = geo.origin
    set_origin(props, lat, lon, h)
    props.origin_valid = True
    if geo.keys is None:
        print(
            f"[3DTiles] Scene origin from the GeoTools anchor: lat={lat:.8f} lon={lon:.8f} "
            f"h={h:.3f} m"
            + (f" ({geo.found.note})" if geo.found.note else "")
        )
        return True
    k = geo.keys
    print(
        f"[3DTiles] Scene origin from GeoScene {k.srid} ({k.x:.3f}, {k.y:.3f}): lat={lat:.8f} "
        f"lon={lon:.8f} "
        f"h={h:.1f} m, {geo.proj.backend}"
    )
    if k.lat is not None and k.lon is not None:
        x, y = geo.proj.forward(np.array([k.lon]), np.array([k.lat]))
        d = math.hypot(float(x[0]) - k.x, float(y[0]) - k.y)
        if d > 1.0:
            print(
                f"[3DTiles] GeoScene latitude / longitude are {d:.1f} m from crs x / crs y: crs x "
                "/ y are used"
            )
    return True


def pins_origin(scene) -> bool:
    """The scene origin belongs to the GeoScene while the tilesets are fitted to it (no Globe
    re-anchoring)."""
    return _live["geo"] is not None and signature(scene, scene.ogc3dtiles) == _live["sig"]


# ── the roots
# ──────────────────────────────────────────────────────────────────────────────────────────────────
def _recorded(root):
    try:
        v = [float(x) for x in root[ROOT_KEY]]
    except Exception:  # noqa: BLE001 — no record, or not 16 numbers
        return None
    return np.asarray(v, np.float64).reshape(4, 4) if len(v) == 16 else None


def set_root_fit(root, fit) -> None:
    """Swap the fit on ``root`` for ``fit`` (a georef.Fit, or None to take it off); see the
    persistence rule."""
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
    # tiles built next in this tick read the root's world matrix
    bpy.context.view_layer.update()


def _apply(scene, props, st) -> None:
    root = bpy.data.objects.get(st.get("root_obj") or "")
    geo = _live["geo"]
    fit = None
    if (
        geo is not None
        and geo.keys is not None
        and st.get("frame") is None
        and st.get("georef_volume") is not None
    ):
        try:
            fit = georef.fit_root(origin_lla(props), geo.keys, geo.proj, st["georef_volume"])
        except georef.GeorefError as e:
            st["georef_error"] = str(e)
            print(f"[3DTiles] GeoScene fit for {st.get('name')}: {e}")
        else:
            st.pop("georef_error", None)
            print(
                f"[3DTiles] GeoScene fit for {st.get('name')}: rotation {fit.rotation_deg:+.5f} "
                "deg, scale "
                f"{fit.scale:.7f}, offset ({fit.matrix[0][3]:.4f}, {fit.matrix[1][3]:.4f}, "
                f"{fit.matrix[2][3]:.4f}); residual rms {fit.rms_m * 1e3:.2f} mm, max "
                f"{fit.max_m * 1e3:.2f} mm "
                f"over {fit.samples} points {fit.radius_m:.0f} m around, at h={fit.height_m:.1f} m"
            )
    st["georef_fit"] = fit
    if root is not None:
        set_root_fit(root, fit)
    st["last_sig"] = None  # the root moved: select again


def place_root(scene, props, st, volume) -> None:
    """A stream knows its root volume (and its frame): fit its root Empty, when the sync is on."""
    st["georef_volume"] = volume
    if (
        _live["geo"] is not None
        or st.get("root_obj")
        and _recorded(bpy.data.objects.get(st["root_obj"]))
    ):
        _apply(scene, props, st)


def _refresh(scene, props, streams, can_restart: bool) -> str:
    """Keys or box changed: "restart" when the origin has to move, else the fits are redone
    ("refit")."""
    geo, why = _evaluate(scene, props)
    _live.update(sig=signature(scene, props), geo=geo, why=why)
    if geo is not None and not _same_place(origin_lla(props), geo.origin):
        if can_restart:
            return "restart"
        _live.update(geo=None,
                     why="the scene georeference's origin moved: applies at the next Start")
    for st in streams.values():
        _apply(scene, props, st)
    return "refit"


def tick(scene, props, streams) -> str:
    """Every streaming tick: "" when nothing changed, "refit", or "restart" (the caller restarts
    the streams)."""
    if signature(scene, props) != _live["sig"]:
        out = _refresh(scene, props, streams, can_restart=True)
        print(f"[3DTiles] GeoScene changed: {out}" + (f" ({_live['why']})" if _live["why"] else ""))
        return out
    # a root made again (deleted by hand) gets its fit back
    if _live["geo"] is not None:
        for st in streams.values():
            root = bpy.data.objects.get(st.get("root_obj") or "")
            if st.get("georef_fit") is not None and root is not None and ROOT_KEY not in root:
                _apply(scene, props, st)
    return ""


def on_toggle(scene) -> None:
    """The box was clicked. While streaming, the next tick takes it; otherwise the roots that
    stay on screen take the fit off, or get it back when the origin is still the GeoScene's."""
    props = scene.ogc3dtiles
    if props.is_streaming:
        return
    from . import ui

    _refresh(scene, props, ui._state["streams"], can_restart=False)


# ── for Location
# ───────────────────────────────────────────────────────────────────────────────────────────────
def _current(scene, props):
    """(geo, why) as the tilesets are placed now (while streaming) or would be at the next Start."""
    sig = signature(scene, props)
    if props.is_streaming and sig == _live["sig"]:
        return _live["geo"], _live["why"]
    if sig != _preview["sig"]:
        geo, why = _evaluate(scene, props)
        _preview.update(sig=sig, geo=geo, why=why)
    return _preview["geo"], _preview["why"]


def _fit(scene, props):
    """The fit of the selected tileset, else of any stream, while it matches the keys."""
    from . import ui

    if signature(scene, props) != _live["sig"]:
        return None, ""
    streams = ui._state["streams"]
    item = (
        props.tilesets[props.active_tileset]
        if 0 <= props.active_tileset < len(props.tilesets)
        else None
    )
    order = ([streams.get(item.uid)] if item is not None else []) + list(streams.values())
    for st in order:
        if st is not None and st.get("georef_error"):
            return None, st["georef_error"]
        if st is not None and st.get("georef_fit") is not None:
            return st["georef_fit"], ""
    return None, ""


def status(scene, props):
    """(text, problem): one line saying where the georeference comes from, and why it can't be
    used ("" when it can). The rotation, scale and library are in ``details``."""
    found = detect(scene)
    if found is None:
        return "", "no georeference on the scene"
    what = (
        f"{found.crs} · {source_label(found)}"
        if found.kind == "crs"
        else f"{found.source} anchor · {found.lla[0]:.5f}°, {found.lla[1]:.5f}°"
        if found.lla
        else f"{found.source} anchor"
    )
    if found.problem:
        return what, found.problem
    geo, why = _current(scene, props)
    if geo is None:
        return what, why
    fit, err = _fit(scene, props)
    return what, (f"no fit: {err}" if err else "")


def source_label(found) -> str:
    """ "BlenderGIS", "GeoTools", or "from this add-on" for a reference it wrote."""
    return "from this add-on" if found.source == OURS else found.source


def details(scene, props) -> list:
    """Lines behind the status: the CRS origin, the fit (rotation, scale, residual) and the
    library used."""
    found = detect(scene)
    if found is None:
        return []
    lines = [
        f"Set by {found.source}" + (" (GeoTools anchor point)" if found.kind == "anchor" else "")
    ]
    if found.note:
        lines.append(found.note[:1].upper() + found.note[1:])
    if found.problem:
        return lines + ["Not used: " + found.problem]
    geo, why = _current(scene, props)
    if geo is None:
        return lines + [why[:1].upper() + why[1:]]
    lat, lon, h = geo.origin
    if geo.keys is not None:
        e, n = (f"{v:,.2f}".replace(",", " ") for v in (geo.keys.x, geo.keys.y))
        lines.append(f"Origin: {geo.keys.srid} · E {e} · N {n}")
    lines.append(f"Origin: {lat:.7f}°, {lon:.7f}°, {h:.2f} m (ellipsoid)")
    if geo.keys is not None:
        fit, err = _fit(scene, props)
        if err:
            lines.append("No fit: " + err)
        elif fit is not None:
            lines.append(f"Rotation {fit.rotation_deg:+.4f}°, scale {fit.scale:.7f}")
        else:
            lines.append("Rotation and scale are fitted at Start")
        lines.append(f"Projection: {geo.proj.backend}")
    return lines


# ── the add-on's own origin, written as the scene's reference
# ────────────────────────────────────────────────── scene name -> True: the user confirmed a write
# still to come (Start, Centre on First)
_allowed: dict = {}
# scene name -> why the last origin the add-on set was not written as the reference
_notes: dict = {}


def note(scene) -> str:
    """Why the origin the add-on set last is not the scene's reference ("" when it is, or none
    was set)."""
    return _notes.get(scene.name, "")


def allow_write(scene, on: bool = True) -> None:
    """The user confirmed: the next origin the add-on sets may be written over what the scene
    has."""
    if on:
        _allowed[scene.name] = True
    else:
        _allowed.pop(scene.name, None)


def _addon_objects(scene) -> set:
    names = set()
    try:
        from .io import COLLECTION_NAME

        coll = bpy.data.collections.get(COLLECTION_NAME)
        if coll is not None:
            names.update(o.name for o in coll.all_objects)
    # noqa: BLE001 — no io (tests), a collection being freed
    except Exception:
        pass
    for o in scene.objects:
        if o.get("ogc3dtiles_globe") or o.get("ogc3dtiles_root"):
            names.add(o.name)
    return names


def _default_cube(o) -> bool:
    """Blender's startup cube, untouched: no model of anyone's."""
    try:
        return (
            o.type == "MESH"
            and o.name == "Cube"
            and o.parent is None
            and len(o.data.vertices) == 8
            and all(abs(v) < 1e-6 for v in o.location)
            and all(abs(v) < 1e-6 for v in o.rotation_euler)
            and all(abs(v - 1.0) < 1e-6 for v in o.scale)
            and all(abs(v - 2.0) < 1e-4 for v in o.dimensions)
        )
    except Exception:  # noqa: BLE001
        return False


_NOT_MODELS = {"CAMERA", "LIGHT", "LIGHT_PROBE", "SPEAKER"}


def other_objects(scene) -> list:
    """Names of the scene's objects that are not this add-on's (tiles, roots, the Globe), a
    camera, a light or the untouched startup cube: models that keep their Blender coordinates
    when the origin moves."""
    ours = _addon_objects(scene)
    return [
        o.name
        for o in scene.objects
        if o.name not in ours and o.type not in _NOT_MODELS and not _default_cube(o)
    ]


def tiles_loaded(scene) -> bool:
    try:
        from . import ui

        if scene.ogc3dtiles.is_streaming or any(
            st.get("tiles") for st in ui._state["streams"].values()
        ):
            return True
        from .io import COLLECTION_NAME

        coll = bpy.data.collections.get(COLLECTION_NAME)
        return coll is not None and any(o.type != "EMPTY" for o in coll.all_objects)
    except Exception:  # noqa: BLE001
        return False


def has_reference(scene) -> bool:
    """Any reference keys (complete, partial, latitude / longitude alone) or a GeoTools anchor."""
    return scene_ref.state(scene) != "none" or detect(scene) is not None


def stakes(scene, tiles: bool = True) -> list:
    """What an origin change would disturb: "tiles" (streamed tiles on screen), "objects" (other
    models), "reference" (the scene already has one). Empty: nothing at stake, no
    confirmation."""
    out = []
    if tiles and tiles_loaded(scene):
        out.append("tiles")
    if other_objects(scene):
        out.append("objects")
    if has_reference(scene):
        out.append("reference")
    return out


def own_reference(scene) -> bool:
    """The scene's reference keys are the ones this add-on wrote last (nobody changed them
    since)."""
    return scene_ref.written_by_us(scene)


def may_write(scene) -> tuple:
    """(True, "") when the add-on may write the scene's reference: it can compute one, and the
    scene has none, or only the one the add-on wrote itself. A reference set by anything else
    (BlenderGIS, GeoTools, keys typed by hand, a GeoTools anchor, latitude / longitude alone) is
    never written over."""
    ok, why = can_write()
    if not ok:
        return False, why
    if has_reference(scene) and not own_reference(scene):
        return False, "the scene's georeference was set by something else: it is left as it is"
    return True, ""


def can_write() -> tuple:
    """(True, "") when a reference can be computed: pyproj, or BlenderGIS's offline maths (WGS 84
    UTM)."""
    if georef._import_pyproj() is not None or blendergis() is not None:
        return True, ""
    return False, "pyproj is not installed, and no other projection library is available offline"


def _project(srid: str, lat: float, lon: float) -> tuple:
    return to_crs(_projection(srid), lat, lon)


def _contains(srid: str, lat: float, lon: float) -> bool:
    """(lat, lon) is in the area of use of ``srid``: a reference being replaced keeps its CRS
    there."""
    z = scene_ref.utm_code_zone(srid)
    if z is not None:
        zone, north = z
        cm = zone * 6.0 - 183.0
        return (
            (lat >= 0.0) == north
            and abs((lon - cm + 180.0) % 360.0 - 180.0) <= 4.0
            and scene_ref.UTM_SOUTH <= lat <= scene_ref.UTM_NORTH
        )
    pyproj = georef._import_pyproj()
    if pyproj is None:
        return False
    try:
        aou = pyproj.CRS.from_user_input(srid).area_of_use
    except Exception:  # noqa: BLE001
        return False
    if aou is None:
        return False
    w, s, e, n = aou.bounds
    if not s <= lat <= n:
        return False
    return w <= lon <= e if w <= e else (lon >= w or lon <= e)


def decide(scene, lat: float, lon: float, allowed: bool) -> scene_ref.Decision:
    ok, why = can_write()
    if not ok:
        return scene_ref.Decision(None, why)
    return scene_ref.decide(
        scene,
        lat,
        lon,
        allowed=allowed,
        project=_project,
        contains=_contains,
        parse=georef.parse_srid,
    )


def reference_origin(scene):
    """(lat, lon, h) of the scene's reference, whether the add-on follows it or not; None without
    a usable one."""
    found = detect(scene)
    if found is None or found.problem:
        return None
    if found.kind == "anchor":
        return found.lla
    try:
        keys = georef.read_keys(scene)
        return georef.georef_origin(keys, _projection(keys.srid))
    except georef.GeorefError:
        return None


def current_origin(scene, props):
    """Where the scene is on the Earth now, for the distance a change moves it: its reference,
    else the add-on's own origin; None when neither places it."""
    ref = reference_origin(scene)
    if ref is not None:
        return ref
    lla = origin_lla(props)
    return lla if props.origin_valid and not is_local(lla) else None


def adopt(scene, props, lat: float, lon: float, confirmed: bool = False) -> str:
    """The add-on has set its own origin at (lat, lon): write it as the scene's full reference,
    and follow that from then on (scene origin at its crs x / crs y on the ellipsoid, tilesets
    fitted). Always, when the scene has no reference: writing the keys moves nothing.

    Returns "written", "same" (the scene already holds that reference) or "" (nothing written:
    ``note`` says why). A reference set by anything else is never written over (``may_write``).
    The add-on's own earlier one is replaced when ``confirmed``, when a confirmation is pending
    (``allow_write``), or when nothing is at stake."""
    name = scene.name
    if is_local((lat, lon, 0.0)):
        return ""
    ok, why = may_write(scene)
    if not ok:
        _notes[name] = why
        return ""
    own = own_reference(scene)
    allowed = (not own) or confirmed or _allowed.get(name, False) or not stakes(scene, tiles=False)
    d = decide(scene, lat, lon, allowed)
    if d.write is None and not d.same:
        _notes[name] = d.why
        print(f"[3DTiles] Scene georeference not written: {d.why}")
        return ""
    if d.write is not None:
        scene_ref.write(scene, d.write)
        _allowed.pop(name, None)
        r = d.write
        print(
            f"[3DTiles] Scene georeference written: SRID {r.srid}, crs x {r.x:.3f}, crs y "
            f"{r.y:.3f}, "
            f"lat {r.lat:.8f}, lon {r.lon:.8f}"
            + (f" (replaces {d.old_srid or 'the keys there'})" if d.replaces else "")
        )
    _notes.pop(name, None)
    _follow(scene, props)
    return "written" if d.write is not None else "same"


def _follow(scene, props) -> None:
    """Location follows the scene's reference: the origin goes to it and the tilesets get their
    fits."""
    keys = georef.read_keys(scene)
    lat, lon, h = georef.georef_origin(keys, _projection(keys.srid))
    set_origin(props, lat, lon, h)
    props.origin_valid = True
    if not props.use_scene_georef:
        props.use_scene_georef = True
    from . import ui

    _refresh(scene, props, ui._state["streams"], can_restart=False)


def confirmation(
    scene,
    props,
    target=None,
    *,
    write: bool = True,
    when: str = "",
    tiles: bool = True,
    start=None,
):
    """(title, lines) of the dialog an origin change needs first, or None when nothing is at
    stake or nothing moves. ``target``: the new origin (lat, lon, h), None when it is not
    known yet (``when`` says where it goes). A first origin (nothing to move from) does not ask,
    even when it writes the scene's reference: writing the keys moves nothing. ``write``: the
    change writes the scene's reference (Location's own choices), else it only moves to the
    reference (Use Scene Georeference).
    ``tiles``: count streamed tiles (Start reloads them anyway). ``start``: where the origin
    moves from, when not ``current_origin`` (the add-on's own origin, going back to the
    reference)."""
    at = stakes(scene, tiles=tiles)
    if not at:
        return None
    will_write, new_srid, old_srid = False, "", ""
    if write and may_write(scene)[0]:
        if target is None:
            will_write = True
        elif not is_local(target):
            d = decide(scene, target[0], target[1], True)
            will_write, new_srid, old_srid = (
                d.write is not None,
                (d.write.srid if d.write else ""),
                d.old_srid,
            )
            if d.same:
                target = (target[0], target[1], 0.0)
    if will_write and target is not None:
        # GeoScene Z is absolute: the origin sits on the ellipsoid
        target = (target[0], target[1], 0.0)
    reference = will_write or has_reference(scene)
    tiles_on = "tiles" in at
    cur = start if start is not None else current_origin(scene, props)
    if target is not None and cur is not None:
        h, v = scene_ref.distance(cur, target)
        if h < 1.0 and abs(v) < 1.0 and not will_write:
            return None
        return "Move the Scene Origin?", scene_ref.confirm_lines(
            move=(h, v), tiles=tiles_on, reference=reference, new_srid=new_srid, old_srid=old_srid
        )
    if cur is None:
        # a first origin: nothing moves, and writing the scene's reference with it moves nothing
        # either (objects keep their Blender coordinates), so it does not ask
        return None
    return "Move the Scene Origin?", scene_ref.confirm_lines(
        move=None, when=when, tiles=tiles_on, reference=reference
    )


def start_decided(props) -> bool:
    """Start finds the origin already set by the Location choice (no centring on a tileset)."""
    return props.origin_mode == "CUSTOM" or (
        props.origin_mode in ("SEARCH", "DATASET") and props.origin_valid
    )


def start_confirmation(scene, props):
    """The dialog Start needs before it may write the scene's reference, or None."""
    if (props.location_choice == "GEOREF" or _allowed.get(scene.name)
            or not may_write(scene)[0]):
        return None
    if start_decided(props):
        lla = origin_lla(props)
        if is_local(lla):
            return None
        d = decide(scene, lla[0], lla[1], True)
        if d.write is None:
            return None
        return confirmation(scene, props, lla, tiles=False)
    return confirmation(
        scene,
        props,
        None,
        when="to the centre of the first tileset when it loads",
        tiles=False,
    )
