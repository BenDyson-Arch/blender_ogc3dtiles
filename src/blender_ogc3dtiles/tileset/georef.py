"""Scene georeference from BlenderGIS's GeoScene keys (issue 6, step 1). No bpy.

BlenderGIS keeps a scene's georeference in custom properties of the Scene:
``SRID`` (the CRS: ``EPSG:nnnn``, another ``AUTH:code``, a bare EPSG number
or a proj4 string), ``crs x`` / ``crs y`` (the scene origin in CRS units) and
``latitude`` / ``longitude`` (the same origin in degrees, when it could be
computed). Its frame, which GeoTools and others share, is: Blender units are
CRS units, X = easting - ``crs x``, Y = northing - ``crs y``, +Y grid north,
Z absolute height.

The add-on works in an east-north-up (ENU) frame tangent to the ellipsoid at
the scene origin. When the keys are there, the scene origin goes to the
geodetic position of (``crs x``, ``crs y``), on the ellipsoid, and each
tileset root Empty gets one fitted transform F, ENU to GeoScene:

    X = s (cos t  E - sin t  N) + tx
    Y = s (sin t  E + cos t  N) + ty
    Z = U + tz

a rotation t about Z (grid convergence), one horizontal scale s (the
projection's scale factor, times the height factor), and a translation. It is
a least-squares fit over points covering the tileset's horizontal footprint
(``footprint``), so the error left is what one similarity can't follow: the
projection's scale and convergence varying across the site, and Earth
curvature (a flat ENU plane falls away from the map by d^2 / 2R). A few km
across, that is mm to cm; per-tile fits are a later step.

Heights: Z is the ellipsoidal height, as the add-on shows it today.
``geoscene_z`` is the one place a vertical datum would go (later: GeoScene Z
as orthometric through the EGM96 grid, plus a per-scene offset).

The SRID only serves to compute F. The maths needs a projection library:
pyproj when installed, else BlenderGIS's own reprojection when that add-on is
enabled and can do it offline (``select_projection``), else no sync.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from .traversal import (
    build_ecef_to_enu_matrix,
    build_enu_to_ecef_matrix,
    ecef_to_geodetic,
    geodetic_to_ecef,
)

SRID_KEY, X_KEY, Y_KEY, LAT_KEY, LON_KEY = "SRID", "crs x", "crs y", "latitude", "longitude"
GEOSCENE_KEYS = (SRID_KEY, X_KEY, Y_KEY)

# The fit covers the tileset's whole footprint when it is at most 2 * FIT_RADIUS_M across. A larger
# one (a city, Google's globe) is fitted over the disc of that radius inside it nearest the scene
# origin, where the work usually is: one similarity over a wider area would spread the curvature
# error over the whole site.
FIT_RADIUS_M = 2000.0
FIT_GRID = 21               # samples per side of a disc
BOX_GRID = 7                # samples per axis of a bounding box or region
# a volume this big, or centred this close to the Earth's centre, has no place
GLOBAL_RADIUS_M = 1.0e6
MIN_SCALE = 1e-3            # a fitted scale below this: the CRS is in degrees, not a map projection


class GeorefError(ValueError):
    """A GeoScene the add-on can't use; the message says why (shown in the panel)."""


# ── SRID
# ──────────────────────────────────────────────────────────────────────────────────────────────────
_COMPOUND = re.compile(r"^(?:[A-Za-z]+:)?\d+\s*\+\s*\d+$")


def parse_srid(value: Any) -> str:
    """The CRS of a ``SRID`` value, in the forms BlenderGIS reads: a bare number (an EPSG code),
    ``AUTH:digits`` (``+init=epsg:nnnn`` too) or a proj4 string whose every parameter starts
    with ``+``. Returns ``AUTH:code`` or the proj4 string. Raises GeorefError for anything
    else, a compound code first among them (``EPSG:7856+5711``: BlenderGIS refuses them too,
    so the vertical datum is never in the SRID)."""
    if isinstance(value, bool):
        raise GeorefError("SRID is not text")
    if isinstance(value, int):
        return f"EPSG:{value}"
    if not isinstance(value, str):
        raise GeorefError("SRID is not text")
    text = value.strip()
    if not text:
        raise GeorefError("SRID is empty")
    if _COMPOUND.match(text):
        raise GeorefError(f"compound SRID {text} is not supported (horizontal CRS only)")
    if text.isdigit():
        return f"EPSG:{int(text)}"
    if ":" in text:
        parts = text.split(":")
        if len(parts) == 2 and parts[1].strip().isdigit():
            auth = parts[0].strip()
            if auth.lower().startswith("+init="):
                auth = auth[6:]
            if auth.isalpha():
                return f"{auth.upper()}:{int(parts[1])}"
        raise GeorefError(f"SRID {text} is not AUTH:code with a number")
    if all(token.startswith("+") for token in text.split()):
        return " ".join(text.split())
    raise GeorefError(f"SRID {text[:40]} is not an EPSG code or a proj4 string")


def _is_geographic_proj4(srid: str) -> bool:
    return bool(re.search(r"\+proj=(?:longlat|latlong|lonlat|latlon)\b", srid))


# ── the keys
# ──────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class GeoKeys:
    raw: str  # the SRID as stored
    srid: str  # parse_srid(raw)
    x: float  # crs x
    y: float  # crs y
    lat: float | None = None
    lon: float | None = None

    @property
    def signature(self) -> tuple:
        return (self.raw, self.x, self.y)


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def has_keys(keys) -> bool:
    """Any of ``SRID``, ``crs x``, ``crs y`` is set: the scene has a georeference, complete or
    not, that this add-on must leave alone."""
    try:
        return any(k in keys for k in GEOSCENE_KEYS)
    except TypeError:
        return False


def read_keys(keys) -> GeoKeys | None:
    """The GeoScene keys of a mapping (the Scene's ID properties). None when ``SRID``, ``crs x``
    and ``crs y`` are not all there; GeorefError when they are but can't be used."""
    if keys is None or not all(k in keys for k in GEOSCENE_KEYS):
        return None
    raw = keys[SRID_KEY]
    srid = parse_srid(raw)
    x, y = _number(keys[X_KEY]), _number(keys[Y_KEY])
    if x is None or y is None:
        raise GeorefError("crs x / crs y are not numbers")
    lat = _number(keys[LAT_KEY]) if LAT_KEY in keys else None
    lon = _number(keys[LON_KEY]) if LON_KEY in keys else None
    return GeoKeys(str(raw), srid, x, y, lat, lon)


# ── projections
# ────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Projection:
    """WGS84 longitude / latitude (degrees) to the CRS and back, on arrays."""

    srid: str
    # what the status line names: "pyproj", "BlenderGIS (GDAL)"...
    backend: str
    forward: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]
    inverse: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]


def pyproj_projection(srid: str, pyproj) -> Projection:
    """The projection through pyproj. GeorefError for a CRS pyproj doesn't know, a compound or a
    geographic one. pyproj's default operation from WGS84 is used, as BlenderGIS's pyproj and
    GDAL engines do."""
    try:
        crs = pyproj.CRS.from_user_input(srid)
    # noqa: BLE001 — pyproj.exceptions.CRSError and friends
    except Exception as e:
        raise GeorefError(f"pyproj does not know {srid}: {e}") from e
    if crs.is_compound:
        raise GeorefError(f"{srid} is a compound CRS (horizontal CRS only)")
    if not crs.is_projected:
        raise GeorefError(
            f"{srid} is not a projected CRS" + (" (degrees)" if crs.is_geographic else "")
        )
    fwd = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    inv = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    def forward(lon, lat):
        x, y = fwd.transform(np.asarray(lon, np.float64), np.asarray(lat, np.float64))
        return np.asarray(x, np.float64), np.asarray(y, np.float64)

    def inverse(x, y):
        lon, lat = inv.transform(np.asarray(x, np.float64), np.asarray(y, np.float64))
        return np.asarray(lon, np.float64), np.asarray(lat, np.float64)

    return Projection(srid, "pyproj", forward, inverse)


def blendergis_engine(srid: str, bgis) -> str:
    """The reprojection engine BlenderGIS would pick for ``srid``, decided without building it:
    its MapTiler (formerly epsg.io) engine pings the web service as it is made. ``bgis`` holds
    BlenderGIS's ``srs``, ``settings`` and ``checkdeps`` modules. GeorefError when the engine
    is the web service, or none works.

    BlenderGIS's own rule (Auto): GDAL, else pyproj, else its built-in maths, which covers WGS84
    UTM zones (EPSG:32601-32660, 32701-32760) and Web Mercator (EPSG:3857) only, else the
    MapTiler Coordinates API, which needs a network connection and an API key."""
    if _is_geographic_proj4(srid):
        raise GeorefError(f"{srid} is not a projected CRS (degrees)")
    try:
        crs = bgis.srs.SRS(srid)
    except Exception as e:  # noqa: BLE001
        raise GeorefError(f"BlenderGIS can't read SRID {srid}: {e}") from e
    if getattr(crs, "isWGS84", False):
        raise GeorefError(f"{srid} is not a projected CRS (degrees)")
    deps = bgis.checkdeps
    builtin = bool(getattr(crs, "isUTM", False) or getattr(crs, "isWM", False))
    engine = str(getattr(bgis.settings, "proj_engine", "AUTO") or "AUTO").upper()
    if engine == "AUTO":
        engine = (
            "GDAL"
            if getattr(deps, "HAS_GDAL", False)
            else "PYPROJ"
            if getattr(deps, "HAS_PYPROJ", False)
            else "BUILTIN"
            if builtin
            else "EPSGIO"
        )
    if engine == "EPSGIO":
        raise GeorefError(
            f"BlenderGIS reprojects {srid} only through the MapTiler web service: install pyproj"
        )
    if engine == "BUILTIN" and not builtin:
        raise GeorefError(
            f"BlenderGIS's built-in maths covers UTM and Web Mercator, not {srid}: install pyproj"
        )
    if (engine == "GDAL" and not getattr(deps, "HAS_GDAL", False)) or (
        engine == "PYPROJ" and not getattr(deps, "HAS_PYPROJ", False)
    ):
        raise GeorefError(f"BlenderGIS's {engine} engine is set but not installed")
    return engine


def blendergis_projection(srid: str, bgis) -> Projection:
    """The projection through BlenderGIS's ``Reproj`` (``bgis.reproj``), offline engines only."""
    engine = blendergis_engine(srid, bgis)
    try:
        fwd = bgis.reproj.Reproj(4326, srid)
        inv = bgis.reproj.Reproj(srid, 4326)
    except Exception as e:  # noqa: BLE001
        raise GeorefError(f"BlenderGIS can't reproject {srid}: {e}") from e

    def run(rp, a, b):
        pts = rp.pts([(float(u), float(v)) for u, v in zip(np.ravel(a), np.ravel(b), strict=True)])
        out = np.asarray(pts, np.float64).reshape(-1, 2)
        return out[:, 0], out[:, 1]

    name = {"GDAL": "GDAL", "PYPROJ": "pyproj"}.get(engine, "built-in")
    return Projection(
        srid,
        f"BlenderGIS ({name})",
        lambda lon, lat: run(fwd, lon, lat),
        lambda x, y: run(inv, x, y),
    )


_MISSING = object()


def _import_pyproj():
    try:
        import pyproj  # noqa: PLC0415

        return pyproj
    # noqa: BLE001 — not installed, or a broken install
    except Exception:
        return None


def select_projection(srid: str, blendergis=None, pyproj=_MISSING) -> Projection:
    """pyproj when it is installed, else BlenderGIS's reprojection (``blendergis``: its modules,
    None when the add-on is not enabled), else GeorefError saying why there is no sync. A CRS
    pyproj refuses (compound, geographic, unknown) is refused outright, without trying
    BlenderGIS."""
    if pyproj is _MISSING:
        pyproj = _import_pyproj()
    if pyproj is not None:
        return pyproj_projection(srid, pyproj)
    if blendergis is None:
        raise GeorefError("no pyproj, and BlenderGIS is not enabled")
    return blendergis_projection(srid, blendergis)


# ── heights
# ──────────────────────────────────────────────────────────────────────────────────────────────────
def geoscene_z(lat, lon, h):
    """GeoScene Z of a point at WGS84 latitude / longitude (degrees) and ellipsoidal height ``h``
    (m).

    Step 1 takes GeoScene Z as the ellipsoidal height, as the add-on shows heights today. The
    vertical datum goes here and nowhere else: later, h - N(lat, lon) - offset, with N from the
    EGM96 grid the add-on already downloads for place search and a per-scene offset."""
    return np.asarray(h, np.float64)


def georef_origin(keys: GeoKeys, proj: Projection) -> tuple[float, float, float]:
    """The scene origin (lat, lon, h) for a GeoScene: the geodetic position of (crs x, crs y), on
    the ellipsoid, so that scene Z is the height the GeoScene frame uses (see ``geoscene_z``)."""
    lon, lat = proj.inverse(np.array([keys.x]), np.array([keys.y]))
    lat, lon = float(lat[0]), float(lon[0])
    if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0):
        raise GeorefError(f"crs x / crs y are outside {keys.srid}")
    return (lat, lon, 0.0)


# ── the footprint
# ──────────────────────────────────────────────────────────────────────────────────────────────
def volume_of(bv, transform=None) -> dict:
    """A root bounding volume (``traversal.BoundingVolume``, its tile's accumulated
    ``transform``) as the ``footprint`` input: {"box": (centre, half axes as columns)},
    {"sphere": (centre, radius)} or {"region": [w, s, e, n, min h, max h]} in ECEF metres /
    radians."""
    T = np.asarray(transform, np.float64) if transform is not None else np.eye(4)
    if bv.region:
        return {"region": [float(v) for v in bv.region]}
    if bv.box:
        b = np.asarray(bv.box, np.float64)
        return {"box": (T[:3, :3] @ b[:3] + T[:3, 3], T[:3, :3] @ b[3:12].reshape(3, 3).T)}
    if bv.sphere:
        s = np.asarray(bv.sphere, np.float64)
        scale = float(max(np.linalg.norm(T[:3, :3], axis=0)))
        return {"sphere": (T[:3, :3] @ s[:3] + T[:3, 3], float(s[3]) * scale)}
    return {"global": True}


def _disc(centre, radius, n=FIT_GRID) -> np.ndarray:
    t = np.linspace(-radius, radius, n)
    gx, gy = np.meshgrid(t, t)
    pts = np.c_[gx.ravel(), gy.ravel()]
    pts = pts[np.hypot(pts[:, 0], pts[:, 1]) <= radius * (1 + 1e-9)]
    return pts + np.asarray(centre, np.float64)[:2]


def _volume_samples(volume: dict, to_enu: np.ndarray):
    """(horizontal ENU samples (N, 2), height of the content) or (None, None) for a volume with
    no place."""

    def enu(p):
        p = np.atleast_2d(np.asarray(p, np.float64))
        return p @ to_enu[:3, :3].T + to_enu[:3, 3]

    if "region" in volume:
        w, s, e, n, h0, h1 = volume["region"]
        if (e - w) * 6.4e6 > 2 * GLOBAL_RADIUS_M or (n - s) * 6.4e6 > 2 * GLOBAL_RADIUS_M:
            return None, None
        h = 0.5 * (h0 + h1)
        lats, lons = np.meshgrid(np.linspace(s, n, BOX_GRID), np.linspace(w, e, BOX_GRID))
        p = [
            geodetic_to_ecef(math.degrees(a), math.degrees(b), h)
            for a, b in zip(lats.ravel(), lons.ravel(), strict=True)
        ]
        return enu(p)[:, :2], h
    if "box" in volume:
        c, H = (np.asarray(v, np.float64) for v in volume["box"])
        if (
            np.linalg.norm(c) < GLOBAL_RADIUS_M
            or np.linalg.norm(H, axis=0).max() >= GLOBAL_RADIUS_M
        ):
            return None, None
        t = np.linspace(-1.0, 1.0, BOX_GRID)
        u, v, w = (a.ravel() for a in np.meshgrid(t, t, t))
        return enu(c + np.c_[u, v, w] @ H.T)[:, :2], ecef_to_geodetic(*c)[2]
    if "sphere" in volume:
        c, r = np.asarray(volume["sphere"][0], np.float64), float(volume["sphere"][1])
        if np.linalg.norm(c) < GLOBAL_RADIUS_M or r >= GLOBAL_RADIUS_M:
            return None, None
        return _disc(enu(c)[0, :2], r), ecef_to_geodetic(*c)[2]
    return None, None


def footprint(origin_lla, volume: dict, radius_m: float = FIT_RADIUS_M):
    """Where the fit is sampled: geodetic (lat, lon) arrays (degrees) over the tileset's
    horizontal footprint, all at the content's height ``h`` (the root volume's centre; the
    scene origin's for a global tileset), and the radius the samples span around their centre.

    The whole footprint when it fits in a disc of ``radius_m``; otherwise a disc of ``radius_m``
    inside it, the one nearest the scene origin (centred on the origin when the tileset covers
    it: Google's globe, a terrain, a city)."""
    to_enu = np.asarray(build_ecef_to_enu_matrix(*origin_lla), np.float64)
    to_ecef = np.asarray(build_enu_to_ecef_matrix(*origin_lla), np.float64)
    en, h = _volume_samples(volume, to_enu)
    if en is None:
        en, h = _disc((0.0, 0.0), radius_m), float(origin_lla[2])
    else:
        c = 0.5 * (en.min(axis=0) + en.max(axis=0))
        r = float(np.hypot(*(en - c).T).max())
        if r > radius_m:
            d = float(np.hypot(*c))
            p = c - c / d * min(d, r - radius_m) if d > 0 else c
            en = _disc(p, radius_m)
    span = float(np.hypot(*(en - en.mean(axis=0)).T).max()) if len(en) else 0.0
    p = np.c_[en, np.zeros(len(en)), np.ones(len(en))] @ to_ecef.T
    lla = np.array([ecef_to_geodetic(*q[:3]) for q in p])
    return lla[:, 0], lla[:, 1], float(h), span


# ── the fit
# ──────────────────────────────────────────────────────────────────────────────────────────────────
def fit_similarity(src: np.ndarray, dst: np.ndarray) -> tuple[complex, complex]:
    """Least-squares 2D similarity dst = a src + b, points as complex numbers: a = s e^(i t)."""
    zs = np.asarray(src, np.float64) @ np.array([1.0, 1j])
    zd = np.asarray(dst, np.float64) @ np.array([1.0, 1j])
    ms, md = zs.mean(), zd.mean()
    den = float(np.sum(np.abs(zs - ms) ** 2))
    if not den > 0.0:
        raise GeorefError("the footprint has no extent to fit over")
    a = complex(np.sum((zd - md) * np.conj(zs - ms)) / den)
    return a, complex(md - a * ms)


@dataclass(frozen=True)
class Fit:
    matrix: tuple[tuple[float, ...], ...]  # 4x4, row-major: ENU to GeoScene
    rotation_deg: float  # about Z, counter-clockwise
    scale: float  # horizontal
    rms_m: float  # residual over the samples (CRS units)
    max_m: float
    samples: int
    radius_m: float  # how far the samples reach from their centre
    height_m: float  # the height they were taken at

    def as_array(self) -> np.ndarray:
        return np.asarray(self.matrix, np.float64)


def fit_root(
    origin_lla, keys: GeoKeys, proj: Projection, volume: dict, radius_m: float = FIT_RADIUS_M
) -> Fit:
    """One transform for a tileset root: the ENU frame at ``origin_lla`` to the GeoScene frame of
    ``keys``."""
    lat, lon, h, span = footprint(origin_lla, volume, radius_m)
    to_enu = np.asarray(build_ecef_to_enu_matrix(*origin_lla), np.float64)
    ecef = np.array([geodetic_to_ecef(a, b, h) for a, b in zip(lat, lon, strict=True)])
    enu = ecef @ to_enu[:3, :3].T + to_enu[:3, 3]
    x, y = proj.forward(lon, lat)
    dst = np.c_[
        np.asarray(x, np.float64) - keys.x,
        np.asarray(y, np.float64) - keys.y,
        geoscene_z(lat, lon, np.full(len(lat), h)),
    ]
    if not np.all(np.isfinite(dst)):
        raise GeorefError(f"the tileset is outside {keys.srid}")
    a, b = fit_similarity(enu[:, :2], dst[:, :2])
    s = abs(a)
    if s < MIN_SCALE:
        raise GeorefError(f"{keys.srid} is not a map projection (degrees)")
    tz = float(np.mean(dst[:, 2] - enu[:, 2]))
    M = np.array(
        [
            [a.real, -a.imag, 0.0, b.real],
            [a.imag, a.real, 0.0, b.imag],
            [0.0, 0.0, 1.0, tz],
            [0.0, 0.0, 0.0, 1.0],
        ]
    )
    err = np.linalg.norm(enu @ M[:3, :3].T + M[:3, 3] - dst, axis=1)
    return Fit(
        tuple(tuple(float(v) for v in row) for row in M),
        math.degrees(math.atan2(a.imag, a.real)),
        s,
        float(np.sqrt(np.mean(err**2))),
        float(err.max()),
        len(err),
        span,
        h,
    )


# ── composing with the root's own transform
# ────────────────────────────────────────────────────────────────────
def compose(
    basis: Sequence[Sequence[float]],
    old_fit=None,
    new_fit=None,
    atol: float = 1e-6,
    atol_m: float = 1e-4,
) -> np.ndarray:
    """The root's new local matrix when its fit changes from ``old_fit`` to ``new_fit`` (4x4,
    None: none).

    The root's transform reads as U @ F_old: F_old is the fit the add-on wrote last, U whatever
    else moved it (a hand-made move, turn or scale, Match Height), in the parent's frame. The
    result is U @ F_new: the add-on swaps its own factor and keeps the rest. A U within
    single-precision noise of the identity (Blender keeps object matrices in float32) is the
    identity."""
    B = np.asarray(basis, np.float64)
    F0 = np.eye(4) if old_fit is None else np.asarray(old_fit, np.float64)
    U = B @ np.linalg.inv(F0)
    if np.allclose(U[:3, :3], np.eye(3), rtol=0.0, atol=atol) and np.allclose(
        U[:3, 3], 0.0, rtol=0.0, atol=atol_m
    ):
        U = np.eye(4)
    return U @ (np.eye(4) if new_fit is None else np.asarray(new_fit, np.float64))


def describe(fit: Fit, srid: str, backend: str) -> str:
    """The status line: SRID, rotation, scale, backend."""
    return f"{srid}  rot {fit.rotation_deg:+.4f}°  scale {fit.scale:.6f}  {backend}"
