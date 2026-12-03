"""Image Plane: a dataset type that is only a surface for its raster overlays.

The surface is cesium-native's procedural ellipsoid (the WGS84 globe kind), whose quadtree gives the level of
detail, restricted to where the overlays have imagery (a ``RasterizedPolygonsTileExcluder`` that keeps the union of
their footprints) and, by default, pressed flat onto the tangent plane at the scene origin in the load thread. The
overlay texture coordinates are computed by cesium-native before the pressing, so the imagery stays in place.

The backend gets everything it needs in the entry's pseudo URL (``plane_url``): the shape, the origin the vertices
are pressed to, and the rectangle the overlays without an extent of their own are limited to. A change of any of
them changes the URL, and the stream starts again like an entry whose URL was edited. The plane's Height is not in
the URL: the tiles are pressed at height 0 and the root Empty's Z carries the Height (a driver), so it moves and
animates without a reload.

Nothing here imports bpy: the maths run in cesium-native's load threads and in the tests.
"""
from __future__ import annotations

import json
import math
import re
from urllib.parse import parse_qs, urlsplit

import numpy as np

SCHEME = "plane://"
PLANE_PROP = "ogc_image_plane"      # on a plane stream's root Empty: its tiles' materials carry the plane alpha
_A, _E2 = 6_378_137.0, 6.69437999014e-3
_B2 = _A * _A * (1.0 - _E2)
PRESS_PROFILE = None                # a list: (vertices, seconds) of each tile pressed in a load thread (measurements)


# ── the pseudo URL ────────────────────────────────────────────────────────────
def rect_valid(rect) -> bool:
    """(west, south, east, north) in degrees that encloses an area. West > east crosses the antimeridian."""
    if not rect or len(rect) != 4:
        return False
    w, s, e, n = (float(v) for v in rect)
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        return False
    return -90.0 <= s < n <= 90.0 and -180.0 <= w <= 180.0 and -180.0 <= e <= 180.0 and w != e


def plane_url(shape: str, origin, height: float, rect=None) -> str:
    """``plane://flat?o=lat,lon,h&z=height&r=w,s,e,n`` or ``plane://curved?h=metres&r=...``.
    Flat: pressed onto the tangent plane at ``origin``, ``height`` metres above it (Blender's z).
    Curved: the ellipsoid raised by the origin's height plus ``height``, so that it meets the flat plane at the
    origin. Only what the shape uses is in the URL: a curved plane does not start again when the origin moves
    sideways."""
    lat, lon, h0 = (float(v) for v in origin)
    q = []
    if shape == "CURVED":
        dh = h0 + float(height)
        if abs(dh) > 5e-4:
            q.append(f"h={dh:.3f}")
        kind = "curved"
    else:
        q.append(f"o={lat:.9f},{lon:.9f},{h0:.3f}")
        if abs(float(height)) > 5e-4:
            q.append(f"z={float(height):.3f}")
        kind = "flat"
    if rect_valid(rect):
        q.append("r=" + ",".join(f"{float(v):.7f}" for v in rect))
    return SCHEME + kind + ("?" + "&".join(q) if q else "")


def parse_plane_url(url: str):
    """The settings ``plane_url`` wrote, or None when ``url`` is no plane URL.
    {"shape": "FLAT" | "CURVED", "origin": (lat, lon, h0) or None, "height": metres, "rect": (w, s, e, n) or None}"""
    url = (url or "").strip()
    if not url.startswith(SCHEME):
        return None
    parts = urlsplit(url)
    q = {k: v[-1] for k, v in parse_qs(parts.query).items()}

    def nums(key, n):
        try:
            vals = [float(v) for v in q[key].split(",")]
        except (KeyError, ValueError):
            return None
        return tuple(vals) if len(vals) == n and all(math.isfinite(v) for v in vals) else None

    shape = "CURVED" if parts.netloc.lower() == "curved" else "FLAT"
    rect = nums("r", 4)
    out = {"shape": shape, "origin": nums("o", 3), "rect": rect if rect_valid(rect) else None}
    if shape == "CURVED":
        out["height"] = (nums("h", 1) or (0.0,))[0]
    else:
        out["height"] = (nums("z", 1) or (0.0,))[0]
        if out["origin"] is None:
            out["origin"] = (0.0, 0.0, 0.0)
    return out


# ── pressing the vertices (load thread) ───────────────────────────────────────
def _ecef(lat_deg, lon_deg, h):
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl = math.sin(lat), math.cos(lat)
    n = _A / math.sqrt(1.0 - _E2 * sl * sl)
    return np.array([(n + h) * cl * math.cos(lon), (n + h) * cl * math.sin(lon), (n * (1.0 - _E2) + h) * sl])


def enu_basis(lat_deg, lon_deg) -> np.ndarray:
    """3x3, rows east, north, up (ECEF directions) at a latitude and longitude."""
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl, so, co = math.sin(lat), math.cos(lat), math.sin(lon), math.cos(lon)
    return np.array([[-so, co, 0.0], [-sl * co, -sl * so, cl], [cl * co, cl * so, sl]])


def geodetic_normals(P: np.ndarray) -> np.ndarray:
    """Unit normals of the WGS84 ellipsoid surfaces through ECEF points (N, 3)."""
    n = P * np.array([1.0 / (_A * _A), 1.0 / (_A * _A), 1.0 / _B2])
    return n / np.linalg.norm(n, axis=1, keepdims=True)


def press_ecef(P: np.ndarray, cfg) -> np.ndarray:
    """ECEF points (N, 3) moved where the plane puts them.
    Flat: each point goes straight down (or up) onto the plane tangent to the ellipsoid at the origin, ``height``
    above the origin: in the scene's frame its x and y stay, its z becomes ``height``.
    Curved: each point is raised along the ellipsoid's normal by ``height`` (plane_url folds the origin's height
    in). The points are on the ellipsoid already: cesium-native's globe tiles are at height 0."""
    P = np.asarray(P, np.float64)
    if cfg["shape"] == "CURVED":
        dh = float(cfg.get("height") or 0.0)
        return P + geodetic_normals(P) * dh if dh else P.copy()
    lat, lon, h0 = cfg["origin"]
    O, R = _ecef(lat, lon, h0), enu_basis(lat, lon)
    q = (P - O) @ R.T                               # ENU of each point
    q[:, 2] = float(cfg.get("height") or 0.0)
    return O + q @ R


def press_payload(payload: dict, tile_to_ecef, cfg) -> None:
    """A native_mesh payload of a plane tile, pressed in place (``press_ecef``). ``tile_to_ecef``: the tile's
    holder matrix (native_backend.tile_ecef_matrix); the payload's vertices are relative to its ``offset``. The
    offset is worked out again so the vertices stay small, and a flat tile's normals all point up."""
    V = np.asarray(payload["verts"], np.float64)
    if not len(V):
        return
    H = np.asarray(tile_to_ecef, np.float64).reshape(4, 4)
    off = np.asarray(payload.get("offset") or (0.0, 0.0, 0.0), np.float64)
    local = V + off
    P = local @ H[:3, :3].T + H[:3, 3]
    Hinv = np.linalg.inv(H)
    moved = press_ecef(P, cfg) @ Hinv[:3, :3].T + Hinv[:3, 3]
    new_off = moved.mean(axis=0)
    payload["verts"] = (moved - new_off).astype(np.float32)
    payload["offset"] = [float(v) for v in new_off]
    nrm = payload.get("normals")
    if nrm is not None and len(nrm) == len(V):
        if cfg["shape"] == "CURVED":
            n = geodetic_normals(press_ecef(P, cfg)) @ Hinv[:3, :3].T
        else:
            lat, lon, _h = cfg["origin"]
            up = Hinv[:3, :3] @ enu_basis(lat, lon)[2]
            n = np.broadcast_to(up, V.shape)
        n = n / np.linalg.norm(n, axis=1, keepdims=True)
        payload["normals"] = np.ascontiguousarray(n, dtype=np.float32)
        payload["normals_unit"] = True


def height_driver_path(index: int) -> str:
    """The scene data path a plane root's Z driver reads: the entry's Height."""
    return f"ogc3dtiles.tilesets[{int(index)}].plane_height"


# ── footprints ────────────────────────────────────────────────────────────────
EXTENT_KINDS = ("GEOJSON", "TMS", "WMTS")    # overlays whose extent the add-on reads (overlay_footprints)


def needs_area(overlays, extents=None) -> bool:
    """Does one of a plane's enabled overlays need the entry's area: a kind with no extent the add-on can read
    (URL templates, ion, Bing, Google, WMS, the debug colours), or one whose extent came back unknown or the whole world.
    ``overlays``: [(uid, kind)] of the enabled ones. ``extents``: {uid: (w, s, e, n) or None} as far as known;
    an extent not looked up yet counts as found."""
    extents = extents or {}
    for uid, kind in overlays:
        if kind not in EXTENT_KINDS:
            return True
        if uid in extents:
            r = extents[uid]
            if r is None or not rect_valid(r) or is_world(r):
                return True
    return False



def is_world(rect) -> bool:
    """A footprint that says nothing: the whole Web Mercator or geographic world (a URL template's)."""
    w, s, e, n = (float(v) for v in rect)
    width = e - w if e >= w else e - w + 360.0
    return width >= 359.0 and n - s >= 160.0


def _split(rect) -> list:
    """A rectangle crossing the antimeridian (west > east) as two."""
    w, s, e, n = (float(v) for v in rect)
    if w <= e:
        return [(w, s, e, n)]
    return [(w, s, 180.0, n), (-180.0, s, e, n)]


def _contains(a, b) -> bool:
    return a[0] <= b[0] and a[1] <= b[1] and a[2] >= b[2] and a[3] >= b[3]


def footprint_union(rects) -> list:
    """The union of footprints (west, south, east, north in degrees) as a short list of rectangles: those crossing
    the antimeridian split in two, empty ones dropped, and each one inside another dropped. A tile outside every
    rectangle of the list is outside the union: the excluder keeps what is inside any of them."""
    parts = []
    for r in rects or ():
        if rect_valid(r):
            parts.extend(_split(r))
    parts = sorted(set(parts), key=lambda r: -(r[2] - r[0]) * (r[3] - r[1]))
    out = []
    for r in parts:
        if not any(_contains(o, r) for o in out):
            out.append(r)
    return out


def rect_loop(rect, steps: int = 8) -> list:
    """A rectangle as a closed outline [[lon_rad, lat_rad], ...], counter-clockwise, with points along its edges
    (cesium-native draws the outline straight in longitude and latitude, so the points only matter for long
    edges)."""
    w, s, e, n = (float(v) for v in rect)
    pts = []
    for i in range(steps):
        pts.append((w + (e - w) * i / steps, s))
    for i in range(steps):
        pts.append((e, s + (n - s) * i / steps))
    for i in range(steps):
        pts.append((e - (e - w) * i / steps, n))
    for i in range(steps):
        pts.append((w, n - (n - s) * i / steps))
    return [[math.radians(x), math.radians(y)] for x, y in pts]


def footprint_polygons(rects) -> list:
    """The outlines of ``footprint_union(rects)``, for one RasterizedPolygonsTileExcluder that keeps what is
    inside any of them (clipping.clip_excluders, KEEP_ANY)."""
    return [rect_loop(r, 2) for r in footprint_union(rects)]


def overlay_footprints(overlays, rect, extents=None):
    """The footprints of a plane's overlays, or None when one of them covers the world (the plane is then not
    limited). ``overlays``: [(uid, kind)]. ``extents``: {uid: (w, s, e, n) degrees or None} of the overlays that
    say where they have imagery: a GeoJSON's features, a TMS's tilemapresource.xml, a WMTS layer's capabilities.
    ``rect``: the entry's area, for the others (URL templates, ion, Bing, Google, WMS) and for an extent that
    is the whole world."""
    extents = extents or {}
    rect = tuple(rect) if rect_valid(rect) else None
    out = []
    for uid, _kind in overlays:
        r = extents.get(uid)
        if r is None or not rect_valid(r) or is_world(r):
            r = rect
        if r is None:
            return None
        out.append(tuple(r))
    return out


_MERC_R = 6_378_137.0


def _merc_to_deg(x, y):
    return math.degrees(x / _MERC_R), math.degrees(2.0 * math.atan(math.exp(y / _MERC_R)) - math.pi / 2.0)


def tms_bbox(xml):
    """(west, south, east, north) of a TMS tilemapresource.xml's BoundingBox, or None. Its SRS says the units:
    degrees for EPSG:4326 / CRS:84, Web Mercator metres for EPSG:3857 / 900913 (and metres beyond 180 anyway)."""
    if isinstance(xml, (bytes, bytearray)):
        xml = xml.decode("utf-8", "replace")
    xml = xml or ""
    m = re.search(r"<BoundingBox\b([^>]*)/?>", xml)
    if m is None:
        return None
    attrs = dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', m.group(1)))
    try:
        x0, y0, x1, y1 = (float(attrs[k]) for k in ("minx", "miny", "maxx", "maxy"))
    except (KeyError, ValueError):
        return None
    m_srs = re.search(r"<SRS>\s*([^<]*?)\s*</SRS>", xml)
    srs = m_srs.group(1).upper() if m_srs else ""
    metres = any(c in srs for c in ("3857", "900913", "3785")) or max(abs(x0), abs(x1)) > 180.0
    if metres:
        (x0, y0), (x1, y1) = _merc_to_deg(x0, y0), _merc_to_deg(x1, y1)
    r = (x0, y0, x1, y1)
    return r if rect_valid(r) else None


def tms_resource_url(url: str) -> str:
    """Where a TMS root's tilemapresource.xml is."""
    u = (url or "").strip().split("?", 1)[0]
    return u if u.lower().endswith(".xml") else u.rstrip("/") + "/tilemapresource.xml"


def geojson_bbox(data):
    """(west, south, east, north) of a GeoJSON document's coordinates (bytes, text or parsed), or None."""
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", "replace")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return None
    lo = [math.inf, math.inf]
    hi = [-math.inf, -math.inf]

    def walk(c):
        if isinstance(c, (list, tuple)):
            if len(c) >= 2 and all(isinstance(v, (int, float)) for v in c[:2]):
                x, y = float(c[0]), float(c[1])
                lo[0], lo[1] = min(lo[0], x), min(lo[1], y)
                hi[0], hi[1] = max(hi[0], x), max(hi[1], y)
            else:
                for v in c:
                    walk(v)

    def visit(o):
        if isinstance(o, dict):
            if "coordinates" in o:
                walk(o["coordinates"])
            for k in ("features", "geometries"):
                for v in o.get(k) or ():
                    visit(v)
            if isinstance(o.get("geometry"), dict):
                visit(o["geometry"])

    visit(data)
    if not all(math.isfinite(v) for v in lo + hi):
        return None
    if hi[0] == lo[0]:                              # a point or a north-south line: a few metres around it
        lo[0], hi[0] = lo[0] - 1e-4, hi[0] + 1e-4
    if hi[1] == lo[1]:
        lo[1], hi[1] = lo[1] - 1e-4, hi[1] + 1e-4
    r = (max(lo[0], -180.0), max(lo[1], -90.0), min(hi[0], 180.0), min(hi[1], 90.0))
    return r if rect_valid(r) else None


def wmts_layer_bbox(xml, layer: str):
    """(west, south, east, north) of a layer's ows:WGS84BoundingBox in WMTS capabilities, or None."""
    if isinstance(xml, (bytes, bytearray)):
        xml = xml.decode("utf-8", "replace")
    for m in re.finditer(r"<(?:\w+:)?Layer\b.*?</(?:\w+:)?Layer>", xml or "", re.S):
        block = m.group(0)
        ident = re.search(r"<(?:\w+:)?Identifier>\s*([^<]*?)\s*</", block)
        if ident is None or ident.group(1) != layer:
            continue
        bb = re.search(r"<(?:\w+:)?WGS84BoundingBox[^>]*>(.*?)</(?:\w+:)?WGS84BoundingBox>", block, re.S)
        if bb is None:
            return None
        lc = re.search(r"LowerCorner>\s*([-\d.eE+]+)\s+([-\d.eE+]+)", bb.group(1))
        uc = re.search(r"UpperCorner>\s*([-\d.eE+]+)\s+([-\d.eE+]+)", bb.group(1))
        if lc is None or uc is None:
            return None
        r = (float(lc.group(1)), float(lc.group(2)), float(uc.group(1)), float(uc.group(2)))
        return r if rect_valid(r) else None
    return None


def wmts_capabilities_url(url: str) -> str:
    """Where a WMTS server's capabilities are: KVP or a REST ``WMTSCapabilities.xml``."""
    u = (url or "").strip()
    if u.lower().endswith(".xml"):
        return u
    if "{" in u:                                    # a REST template: the capabilities document at its root
        return u.split("{", 1)[0].rstrip("/") + "/1.0.0/WMTSCapabilities.xml"
    base = u.split("?", 1)[0]
    return base + "?SERVICE=WMTS&REQUEST=GetCapabilities"


# ── From view ─────────────────────────────────────────────────────────────────
def ground_hits(eye, dirs, z: float = 0.0, max_dist: float = 50_000.0) -> list:
    """Where rays from ``eye`` along ``dirs`` meet the plane at ``z`` (Blender's ground), as (x, y). A ray that
    misses it, or meets it farther than ``max_dist`` from below the eye, stops at ``max_dist`` along its
    horizontal direction: a view of the horizon gives a footprint of a sensible size."""
    ex, ey, ez = (float(v) for v in eye)
    out = []
    for d in dirs:
        dx, dy, dz = (float(v) for v in d)
        hit = None
        if abs(dz) > 1e-12:
            t = (z - ez) / dz
            if t > 0:
                hx, hy = ex + t * dx, ey + t * dy
                if math.hypot(hx - ex, hy - ey) <= max_dist:
                    hit = (hx, hy)
        if hit is None:
            hl = math.hypot(dx, dy)
            if hl < 1e-12:
                continue
            hit = (ex + dx / hl * max_dist, ey + dy / hl * max_dist)
        out.append(hit)
    return out


def rect_of_points(lonlat) -> tuple | None:
    """(west, south, east, north) around (lon, lat) points in degrees, across the antimeridian when that is
    narrower."""
    pts = [(float(a), float(b)) for a, b in lonlat]
    if len(pts) < 2:
        return None
    lons, lats = [p[0] for p in pts], [p[1] for p in pts]
    w, e = min(lons), max(lons)
    shifted = [x + 360.0 if x < 0 else x for x in lons]
    if max(shifted) - min(shifted) < e - w:         # narrower across the antimeridian
        w, e = min(shifted), max(shifted)
        w = w - 360.0 if w > 180.0 else w
        e = e - 360.0 if e > 180.0 else e
    r = (w, max(min(lats), -90.0), e, min(max(lats), 90.0))
    return r if rect_valid(r) else None
