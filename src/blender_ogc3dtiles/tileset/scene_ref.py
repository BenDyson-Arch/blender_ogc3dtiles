"""The scene's one georeference: when the add-on writes it, and what the confirmation says. No bpy.

The scene has one reference, kept in BlenderGIS's GeoScene keys on the Scene: ``SRID``, ``crs
x``, ``crs y`` (the reference) plus ``latitude`` / ``longitude`` (the same origin in degrees).
Every tool follows it when it is there; this add-on does too (``scene_georef``: Location's *Use
Scene Georeference*).

Rules (decided with the user):

- never a half reference: ``latitude`` / ``longitude`` are only written together with ``SRID``,
  ``crs x`` and ``crs y``, all five at once (``write``). ``latitude`` / ``longitude`` alone make
  BlenderGIS mark the scene broken;
- when the add-on sets its own origin (Centre on First Tileset, Search for a Place, Enter
  Coordinates, a dataset) and the scene has no reference, it writes a full one (``decide``):
  ``SRID`` the WGS 84 UTM zone holding the origin (``utm_epsg``, Norway and Svalbard exceptions
  included), ``crs x`` / ``crs y`` the origin projected into it, ``latitude`` / ``longitude`` the
  origin;
- writing over existing keys (a complete reference, part of one, or ``latitude`` / ``longitude``
  left by an older version) needs the user's confirmation (``allowed``); without it nothing is
  written, and ``Decision.why`` says so. The add-on (``scene_georef.may_write``) only ever replaces
  the reference it wrote itself, and writes a first one without asking: the keys move nothing;
- replacing a reference keeps its ``SRID`` when the new origin lies in that CRS's area of use,
  else the UTM zone.

Heights are not part of the keys: in the GeoScene frame Z is absolute height (taken as the
ellipsoidal height until the vertical datum step, see ``georef.geoscene_z``)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

SRID_KEY, X_KEY, Y_KEY, LAT_KEY, LON_KEY = "SRID", "crs x", "crs y", "latitude", "longitude"
REF_KEYS = (SRID_KEY, X_KEY, Y_KEY)
ALL_KEYS = REF_KEYS + (LAT_KEY, LON_KEY)
MARK_KEY = "ogc3dtiles_reference"  # "SRID|crs x|crs y" as this add-on wrote them last

UTM_SOUTH, UTM_NORTH = -80.0, 84.0
SAME_M = 1e-3  # a reference this close to the one there is the same one
EARTH_R = 6371008.8  # mean radius, for the distance the dialog states


class OutsideUTM(ValueError):
    """A latitude the UTM grid does not cover (the polar caps, UPS)."""


# ── the UTM zone
# ───────────────────────────────────────────────────────────────────────────────────────────────
def utm_zone(lat: float, lon: float) -> int:
    """The UTM zone (1..60) holding (lat, lon), with the grid's exceptions: zone 32 widened over
    south-west Norway (56..64° N, 3..12° E) and zones 31, 33, 35, 37 over Svalbard (72..84° N,
    0..42° E). OutsideUTM beyond 80° S .. 84° N."""
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon)) or not UTM_SOUTH <= lat <= UTM_NORTH:
        raise OutsideUTM(f"latitude {lat:g} is outside the UTM grid (80° S to 84° N)")
    lon = (lon + 180.0) % 360.0 - 180.0 if not -180.0 <= lon <= 180.0 else lon
    zone = min(int((lon + 180.0) // 6.0) + 1, 60)
    if 56.0 <= lat < 64.0 and 3.0 <= lon < 12.0:
        return 32
    if 72.0 <= lat <= UTM_NORTH and 0.0 <= lon < 42.0:
        return 31 if lon < 9.0 else 33 if lon < 21.0 else 35 if lon < 33.0 else 37
    return zone


def utm_epsg(lat: float, lon: float) -> str:
    """The WGS 84 UTM CRS holding (lat, lon): ``EPSG:326zz`` north of the equator, ``EPSG:327zz``
    south."""
    zone = utm_zone(lat, lon)
    return f"EPSG:{(32600 if lat >= 0.0 else 32700) + zone}"


def utm_code_zone(srid: str) -> tuple[int, bool] | None:
    """(zone, north) of a WGS 84 UTM ``EPSG:326zz`` / ``327zz`` code, else None."""
    text = str(srid or "").strip().upper()
    if not text.startswith("EPSG:") or not text[5:].isdigit():
        return None
    code = int(text[5:])
    if 32601 <= code <= 32660:
        return code - 32600, True
    if 32701 <= code <= 32760:
        return code - 32700, False
    return None


# ── what the scene has
# ─────────────────────────────────────────────────────────────────────────────────────────
def state(keys: Mapping) -> str:
    """ "complete" (SRID, crs x and crs y), "partial" (some of them), "latlon" (only latitude /
    longitude: a half reference, as another tool may leave) or "none"."""
    try:
        ref = [k in keys for k in REF_KEYS]
        ll = any(k in keys for k in (LAT_KEY, LON_KEY))
    except TypeError:
        return "none"
    if all(ref):
        return "complete"
    if any(ref):
        return "partial"
    return "latlon" if ll else "none"


@dataclass(frozen=True)
class Reference:
    """A full reference, as written: all five keys."""

    srid: str
    x: float
    y: float
    lat: float
    lon: float

    def as_keys(self) -> dict:
        return {
            SRID_KEY: self.srid,
            X_KEY: float(self.x),
            Y_KEY: float(self.y),
            LAT_KEY: float(self.lat),
            LON_KEY: float(self.lon),
        }

    @property
    def mark(self) -> str:
        return mark_text(self.srid, self.x, self.y)


def mark_text(srid, x, y) -> str:
    return f"{srid}|{float(x)!r}|{float(y)!r}"


def written_by_us(keys: Mapping) -> bool:
    """The complete reference on the scene is the one this add-on wrote last (nobody changed it
    since)."""
    try:
        if state(keys) != "complete" or MARK_KEY not in keys:
            return False
        return str(keys[MARK_KEY]) == mark_text(
            str(keys[SRID_KEY]), float(keys[X_KEY]), float(keys[Y_KEY])
        )
    except (TypeError, ValueError, KeyError):
        return False


def write(keys, ref: Reference) -> None:
    """Write the five keys, and the mark saying this add-on wrote them. Everything is checked
    before the first key is set, so a failure leaves the scene as it was: never a half
    reference."""
    values = ref.as_keys()
    if not str(values[SRID_KEY]).strip():
        raise ValueError("no SRID")
    for k in (X_KEY, Y_KEY, LAT_KEY, LON_KEY):
        if not math.isfinite(values[k]):
            raise ValueError(f"{k} is not a number")
    if not (-90.0 <= ref.lat <= 90.0 and -180.0 <= ref.lon <= 180.0):
        raise ValueError("latitude / longitude out of range")
    for k in ALL_KEYS:
        keys[k] = values[k]
    keys[MARK_KEY] = ref.mark


# ── the decision
# ───────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Decision:
    """``write``: the reference to write, else None. ``why``: why nothing is written ("" when it
    is, or when the scene already holds that reference: ``same``). ``replaces``: keys already
    there are overwritten. ``needs_confirm``: only the user's confirmation stands in the way."""

    write: Reference | None
    why: str = ""
    replaces: bool = False
    same: bool = False
    needs_confirm: bool = False
    old_srid: str = ""


def _number(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and not isinstance(v, bool) else None


def decide(
    keys: Mapping,
    lat: float,
    lon: float,
    *,
    allowed: bool,
    project: Callable[[str, float, float], tuple[float, float]],
    contains: Callable[[str, float, float], bool] | None = None,
    parse: Callable[[object], str] | None = None,
) -> Decision:
    """What to write when the add-on sets its own origin at (lat, lon).

    ``allowed``: the user confirmed, or nothing is at stake (no keys, no other objects).
    ``project(srid, lat, lon)`` -> (x, y), raising for a CRS it can't do (no pyproj, no
    BlenderGIS: the reason is its message). ``contains(srid, lat, lon)``: the point is in the
    CRS's area of use, to keep an existing SRID. ``parse``: the SRID as a CRS
    (``georef.parse_srid``), raising for one that can't be used."""
    lat, lon = float(lat), float(lon)
    st = state(keys)
    existing = st != "none"
    old = ""
    if st == "complete":
        try:
            old = parse(keys[SRID_KEY]) if parse is not None else str(keys[SRID_KEY])
        except Exception:  # noqa: BLE001 — an SRID nobody can read
            old = ""
    candidates = []
    if old and (contains is None or contains(old, lat, lon)):
        candidates.append(old)
    try:
        candidates.append(utm_epsg(lat, lon))
    except OutsideUTM as e:
        if not candidates:
            return Decision(None, str(e), replaces=existing, old_srid=old)
    ref, errors = None, []
    for srid in dict.fromkeys(candidates):
        try:
            x, y = project(srid, lat, lon)
        # noqa: BLE001 — GeorefError and the libraries' own
        except Exception as e:
            errors.append(str(e))
            continue
        if math.isfinite(x) and math.isfinite(y):
            ref = Reference(srid, float(x), float(y), lat, lon)
            break
        errors.append(f"the origin is outside {srid}")
    if ref is None:
        return Decision(None, errors[-1] if errors else "no CRS", replaces=existing, old_srid=old)
    if st == "complete" and old == ref.srid:
        x0, y0 = _number(keys[X_KEY]), _number(keys[Y_KEY])
        if x0 is not None and y0 is not None and math.hypot(x0 - ref.x, y0 - ref.y) <= SAME_M:
            return Decision(None, "", same=True, old_srid=old)
    if not allowed:
        why = (
            "the scene already has a georeference: replacing it needs your confirmation"
            if existing
            else "the scene has other objects: writing a georeference needs your confirmation"
        )
        return Decision(None, why, replaces=existing, needs_confirm=True, old_srid=old)
    return Decision(ref, "", replaces=existing, old_srid=old)


# ── the confirmation
# ───────────────────────────────────────────────────────────────────────────────────────────
def distance(a, b) -> tuple[float, float]:
    """(horizontal, vertical) metres from origin ``a`` to ``b`` (lat, lon, h): great circle on
    the mean sphere (plenty for a dialog), and the change of height."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    s = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    h = 2.0 * EARTH_R * math.asin(min(1.0, math.sqrt(s)))
    return h, float(b[2]) - float(a[2])


def length_text(m: float) -> str:
    m = abs(float(m))
    if m < 1.0:
        return "less than 1 m"
    if m < 1000.0:
        return f"{m:.0f} m"
    if m < 10000.0:
        return f"{m / 1000.0:.1f} km"
    return f"{m / 1000.0:,.0f} km".replace(",", " ")


def move_text(horizontal_m: float, vertical_m: float = 0.0) -> str:
    """ "12 km", "350 m and 120 m down", "120 m up" (height only)."""
    v = abs(float(vertical_m))
    if horizontal_m < 1.0 and v >= 1.0:
        return f"{length_text(v)} {'up' if vertical_m > 0 else 'down'}"
    text = length_text(horizontal_m)
    if v >= 1.0:
        text += f" and {length_text(v)} {'up' if vertical_m > 0 else 'down'}"
    return text


def confirm_lines(
    *,
    move: tuple[float, float] | None,
    when: str = "",
    tiles: bool = False,
    reference: bool = True,
    new_srid: str = "",
    old_srid: str = "",
) -> list:
    """The confirmation, in plain words, a line each (no tool named: other tools are "other tools").

    ``move``: (horizontal, vertical) metres, or None when the new origin is not known yet
    (``when`` says where it goes: "to the centre of the first tileset, at the next Start").
    ``tiles``: streamed tiles are on screen. ``reference``: the scene's georeference is (or
    becomes) the one other tools follow. ``new_srid`` / ``old_srid``: the CRS it is written in,
    and the one it replaces."""
    if move is None:
        lines = [
            f"The scene origin moves {when}." if when else "The scene origin moves.",
            "Objects keep their Blender coordinates, so existing models move with it relative to "
            "the Earth.",
        ]
    else:
        lines = [
            f"The scene origin moves {move_text(*move)} on the Earth.",
            "Objects keep their Blender coordinates, so existing models move by the same distance "
            "relative to the Earth.",
        ]
    if tiles:
        lines.append("Streamed tiles reload at the new origin.")
    if new_srid:
        lines.append(
            f"The scene's georeference is written in {new_srid}"
            + (f" (was {old_srid})." if old_srid and old_srid != new_srid else ".")
        )
    if reference:
        lines.append(
            "Other tools that use the scene's georeference will follow it, so data they placed "
            "before, "
            "and tilesets published from this scene, may no longer line up."
        )
    return lines
