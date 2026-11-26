"""Exact scene origin.

The three sidebar fields (``origin_lat``, ``origin_lon``, ``origin_height``) are
``FloatProperty``, which Blender keeps in single precision: at longitude 150 the
spacing is 1.5e-5 degrees, up to 0.7 m on the ground, and the local-frame
height (-6 356 752 m) is kept to 0.5 m. So the add-on reads the origin through
``origin_lla()``: the exact doubles sit in an ID property of the scene, written
by ``set_origin()`` whenever the add-on picks an origin and by the fields'
update callback when the user edits them. The ID property only counts while it
rounds to the fields' values, so a .blend from an older version, or a field
changed by a driver, falls back to the fields.

Other tools read the origin from BlenderGIS's GeoScene keys: when the scene
has no georeference of its own (no ``SRID``, ``crs x`` or ``crs y``), every
origin the add-on sets is also written as ``latitude`` / ``longitude``
(``sync_lat_lon``). A scene that has one is BlenderGIS's: its keys are left
alone, and the origin follows them (see ``georef``).
"""
from __future__ import annotations

import re
import struct

ORIGIN_KEY = "ogc3dtiles_origin"
LAT_KEY, LON_KEY = "latitude", "longitude"          # BlenderGIS GeoScene keys
_GEOREF_KEYS = ("SRID", "crs x", "crs y")


def _f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _owner(props):
    return getattr(props, "id_data", None)


def origin_lla(props) -> tuple[float, float, float]:
    """(lat, lon, height) in double precision when the exact store matches the
    fields, else the fields themselves."""
    fields = (float(props.origin_lat), float(props.origin_lon), float(props.origin_height))
    owner = _owner(props)
    try:
        exact = tuple(float(v) for v in owner[ORIGIN_KEY])
    except Exception:
        return fields
    if len(exact) == 3 and all(_f32(e) == f for e, f in zip(exact, fields)):
        return exact
    return fields


def set_origin(props, lat: float, lon: float, height: float, sync: bool = True) -> None:
    """Set the three fields and the exact store (the fields' update callback
    runs first and is then overwritten with the exact values). ``sync``: also
    write ``latitude`` / ``longitude`` (``sync_lat_lon``)."""
    lat, lon, height = float(lat), float(lon), float(height)
    props.origin_lat, props.origin_lon, props.origin_height = lat, lon, height
    owner = _owner(props)
    if owner is not None:
        owner[ORIGIN_KEY] = [lat, lon, height]
        if sync:
            sync_lat_lon(owner, lat, lon, height)


def on_origin_edit(props, _context=None) -> None:
    """Update callback of the three fields: an edited field replaces the exact value."""
    owner = _owner(props)
    if owner is not None:
        lla = [float(props.origin_lat), float(props.origin_lon), float(props.origin_height)]
        owner[ORIGIN_KEY] = lla
        sync_lat_lon(owner, *lla)


def sync_lat_lon(owner, lat: float, lon: float, height: float) -> None:
    """Write the origin as the GeoScene ``latitude`` / ``longitude`` keys, for other tools, unless the scene has
    a georeference (``SRID``, ``crs x`` or ``crs y``): those keys, lat/lon included, are then BlenderGIS's.
    A local origin (a tileset that is not georeferenced) is no place on the Earth: it removes them instead, as
    BlenderGIS removes geographic coordinates it can no longer keep in step."""
    try:
        if any(k in owner for k in _GEOREF_KEYS):
            return
        if lat >= 89.999 and height < -6.0e6:               # ui._local_frame
            for k in (LAT_KEY, LON_KEY):
                if k in owner:
                    del owner[k]
        else:
            owner[LAT_KEY], owner[LON_KEY] = float(lat), float(lon)
    except (TypeError, KeyError, AttributeError):          # an owner that holds no ID properties
        pass


class OriginTextError(ValueError):
    """Pasted coordinates that can't be read without guessing; the message says why."""


# minus signs that look like a dash (U+2212 minus, hyphens, figure / en / em dashes, small and full-width
# hyphen-minus), primes and quotes as minutes and seconds
_MINUS = dict.fromkeys(map(ord, "\u2212\u2010\u2011\u2012\u2013\u2014\ufe63\uff0d"), "-")
_MARKS = {**_MINUS, **dict.fromkeys(map(ord, "\u2032\u2019\u2018\u00b4`"), "'"),
          **dict.fromkeys(map(ord, "\u2033\u201d\u201c"), '"'), ord("\u00ba"): "\u00b0", ord("\u02da"): "\u00b0"}
_TOKEN = re.compile(
    r"(?P<num>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
    r"|(?P<unit>\u00b0|''|'|\")"
    r"|(?P<hemi>(?<![A-Za-z])(?:north|south|east|west|[NSEW])(?![A-Za-z]))",
    re.IGNORECASE)
_HEMI = {"n": 1.0, "s": -1.0, "e": 1.0, "w": -1.0}


class _Value:
    __slots__ = ("parts", "units", "hemi", "text")

    def __init__(self, text):
        self.parts, self.units, self.hemi, self.text = [float(text)], [None], None, text

    def degrees(self) -> float:
        deg = self.parts[0]
        if len(self.parts) == 1:
            value = deg
        else:
            if deg != int(deg):
                raise OriginTextError(f"{self.text}° has decimals and minutes: write one or the other")
            for v, name in zip(self.parts[1:], ("minutes", "seconds")):
                if v < 0 or v >= 60:
                    raise OriginTextError(f"{v:g} {name}: expected 0 to 59")
            if len(self.parts) == 3 and self.parts[1] != int(self.parts[1]):
                raise OriginTextError("minutes with decimals and seconds: write one or the other")
            frac = sum(v / 60.0 ** i for i, v in enumerate(self.parts[1:], 1))
            value = -(abs(deg) + frac) if (deg < 0 or self.text.startswith("-")) else deg + frac
        if self.hemi is not None:
            if value < 0 or self.text.startswith("-"):
                raise OriginTextError(f"{self.text} has both a minus sign and {self.hemi.upper()}: keep one")
            value *= _HEMI[self.hemi]
        return value


def _values(text: str) -> list:
    """The numbers of ``text`` as values: degrees with their minutes and seconds, and hemisphere letters."""
    tokens = [(m.lastgroup, m.group()) for m in _TOKEN.finditer(text.translate(_MARKS))]
    values, pending_hemi = [], None
    prefix = next((kind for kind, _t in tokens if kind != "unit"), None) == "hemi"
    for i, (kind, tok) in enumerate(tokens):
        if kind == "num":
            last = values[-1] if values else None
            nxt = tokens[i + 1] if i + 1 < len(tokens) else (None, None)
            unit = nxt[1].replace("''", '"') if nxt[0] == "unit" else None
            follows = {"'": "\u00b0", '"': "'"}.get(unit)      # minutes after degrees, seconds after minutes
            if follows is not None and last is not None and last.units[-1] == follows \
                    and (last.hemi is None or prefix):
                if tok.startswith(("-", "+")):
                    raise OriginTextError(f"a sign on minutes or seconds ({tok}{unit})")
                last.parts.append(float(tok))
                last.units.append(unit)
                continue
            if unit in ("'", '"'):
                raise OriginTextError(f"{tok}{unit}: minutes or seconds without degrees before them")
            v = _Value(tok)
            v.units[0] = unit
            if prefix and pending_hemi is not None:
                v.hemi, pending_hemi = pending_hemi, None
            values.append(v)
        elif kind == "hemi":
            h = tok[0].lower()
            if prefix:
                if pending_hemi is not None:
                    raise OriginTextError(f"two hemisphere letters in a row ({pending_hemi.upper()}, {h.upper()})")
                pending_hemi = h
            elif not values or values[-1].hemi is not None:
                raise OriginTextError(f"{h.upper()} does not follow a number")
            else:
                values[-1].hemi = h
    if pending_hemi is not None:
        raise OriginTextError(f"{pending_hemi.upper()} is not followed by a number")
    return values


def read_origin_text(text: str) -> tuple[float, float, float]:
    """'latitude, longitude[, height]' as pasted: decimal degrees or degrees, minutes and seconds (° ′ ″ or
    ' "), a minus sign (any dash-like one) or N / S / E / W before or after each number, any separators.
    Hemisphere letters may also put the longitude first. A missing height is 0. Raises OriginTextError,
    with the reason, for anything it would have to guess."""
    values = _values(text or "")
    if len(values) not in (2, 3):
        raise OriginTextError(f"expected latitude, longitude[, height]: found {len(values)} numbers")
    height = 0.0
    if len(values) == 3:
        h = values[2]
        if h.hemi is not None or len(h.parts) > 1 or h.units[0] == "\u00b0":
            raise OriginTextError("the third number is the height, in metres: no degrees or hemisphere")
        height = h.parts[0]
    a, b = values[0], values[1]
    lat_like = {"n", "s"}
    if a.hemi in ("e", "w") or b.hemi in lat_like:   # the letters say the longitude comes first
        if a.hemi in lat_like or b.hemi in ("e", "w"):
            raise OriginTextError("two latitudes or two longitudes (N / S twice, or E / W twice)")
        a, b = b, a
    elif a.hemi is not None and b.hemi is not None and (a.hemi in lat_like) == (b.hemi in lat_like):
        raise OriginTextError("two latitudes or two longitudes (N / S twice, or E / W twice)")
    lat, lon = a.degrees(), b.degrees()
    if not -90.0 <= lat <= 90.0:
        raise OriginTextError(f"latitude {lat:g} is outside -90 to 90")
    if not -180.0 <= lon <= 180.0:
        raise OriginTextError(f"longitude {lon:g} is outside -180 to 180")
    return lat, lon, height


def parse_origin_text(text: str):
    """read_origin_text, or None when the text can't be read."""
    try:
        return read_origin_text(text)
    except OriginTextError:
        return None


def read_projected_text(text: str) -> tuple[float, float, float]:
    """'easting, northing[, height]' as pasted, in a projected CRS's units: plain numbers with any minus sign
    and separators. Raises OriginTextError for degrees, hemisphere letters or a count other than 2 or 3."""
    values = _values(text or "")
    if len(values) not in (2, 3):
        raise OriginTextError(f"expected easting, northing[, height]: found {len(values)} numbers")
    for v in values:
        if v.hemi is not None or len(v.parts) > 1 or v.units[0] is not None:
            raise OriginTextError("easting and northing are plain numbers: no degrees or hemisphere letters")
    return values[0].parts[0], values[1].parts[0], values[2].parts[0] if len(values) == 3 else 0.0
