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


# ── a coarser grid (load thread) ──────────────────────────────────────────────
# cesium-native's EllipsoidTilesetLoader makes every tile a 24 x 24 grid of vertices, even spaced in longitude
# and latitude: 576 vertices and 1,058 triangles, whatever the tile's size. The overlay texture coordinates
# (_CESIUMOVERLAY_<n>) are worked out per vertex in the overlay's projection, and the GPU interpolates them
# linearly over each triangle. In a geographic overlay they are linear in longitude and latitude; in Web
# Mercator, v bends with latitude. A coarser grid keeps a subset of the vertices with their exact coordinates;
# between them, the imagery moves by how far the true coordinates are from the linear ones. ``coarsen_payload``
# takes the fewest vertices that keep that under half a texel of the finest raster a tile can get
# (cesium-native's maximum texture size, 2,048 px across the tile), checked at every vertex it drops, and keeps
# the surface itself as close: on the ellipsoid, the chords of a coarser grid cut under the curve (most at
# low levels); at the tile's edges, its neighbour's edge may run through other vertices, and the two edges
# must not part by more than that either (no cracks).
GRID_TEXELS = 2048                  # raster texels across a tile, at most (RasterOverlayOptions.maximum_texture_size)
GRID_ERROR_PX = 0.5                 # what a coarser grid may move the imagery or the surface by, in those texels
GRID_STEPS = (1, 2, 3, 4, 6, 8, 12)    # segments per side tried, fewest first (16 of 23 is no better than 12)
COARSEN_PROFILE = None              # a list: (vertices before, after, seconds) of each tile (measurements)


def _geodetic(P: np.ndarray):
    """(lat, lon) in radians of ECEF points, the latitude along the ellipsoid's normal (exact for points on it)."""
    n = geodetic_normals(P)
    return np.arcsin(np.clip(n[:, 2], -1.0, 1.0)), np.arctan2(P[:, 1], P[:, 0])


def grid_of(lat: np.ndarray, lon: np.ndarray):
    """The vertices of a tile as an (r, r) array of their indices, [longitude step, latitude step], when they
    are a grid even spaced in longitude and latitude (cesium-native's ellipsoid tiles), else None. Tiles
    touching a pole are left out: their pole row is one point."""
    n = len(lat)
    r = int(round(math.sqrt(n)))
    if r < 3 or r * r != n or np.abs(lat).max() > math.radians(89.9):
        return None
    idx = np.arange(n).reshape(r, r)
    for g in (idx, idx.T):                      # cesium-native: x (longitude) outer, y (latitude) inner
        la = lat[g]
        lo = lon[g]
        lo = (lo - lo[0, 0] + math.pi) % (2 * math.pi) - math.pi      # across the antimeridian
        dla, dlo = np.diff(la[0]), np.diff(lo[:, 0])
        if not ((np.all(dla > 0) or np.all(dla < 0)) and (np.all(dlo > 0) or np.all(dlo < 0))):
            continue
        tol_a, tol_o = 1e-3 * np.abs(dla).min(), 1e-3 * np.abs(dlo).min()   # float32 vertices
        if np.abs(la - la[:1, :]).max() > tol_a or np.abs(lo - lo[:, :1]).max() > tol_o:
            continue
        if np.ptp(dla) < 2 * tol_a and np.ptp(dlo) < 2 * tol_o:
            return g
    return None


def per_vertex(loop_values, faces, n: int):
    """Per-corner values (F*3, k) of a mesh as per-vertex ones (n, k), or None when a vertex has two values
    (a seam)."""
    a = np.asarray(loop_values, np.float64)
    F = np.asarray(faces).ravel()
    if len(a) != len(F):
        return None
    out = np.full((n, a.shape[1]), np.nan)
    out[F] = a
    if np.isnan(out).any() or np.abs(out[F] - a).max(initial=0.0) > 1e-6:
        return None
    return out


def _pick(sel, i):
    """Cell of each fine index ``i`` among the kept indices ``sel``, and the position in it (0..1)."""
    c = np.clip(np.searchsorted(sel, i, side="right") - 1, 0, len(sel) - 2)
    return c, (i - sel[c]) / (sel[c + 1] - sel[c])


_PLANS: dict = {}                   # (grid, kept rows) -> the vertex indices grid_error reads


def _plan(g, sel, stride=1):
    """For each vertex of the grid ``g``: the coarse triangle it falls in (v00, k1, k2) and itself (me); for
    each vertex of the tile's edges: the ends of its coarse chord (ea, eb) and itself (em). Cached: a tile's
    grid is one of two layouts of the same size. ``stride``: only every stride-th row and column of vertices
    (and the last), for a quick first look."""
    key = (g.shape[0], int(g[0, 1]), tuple(int(v) for v in sel), stride)
    plan = _PLANS.get(key)
    if plan is not None:
        return plan
    r = g.shape[0]
    rows = np.unique(np.append(np.arange(0, r, stride), r - 1))
    I, J = np.meshgrid(rows, rows, indexing="ij")
    I, J = I.ravel(), J.ravel()
    ci, s = _pick(sel, I)
    cj, t = _pick(sel, J)
    a0, a1, b0, b1 = sel[ci], sel[ci + 1], sel[cj], sel[cj + 1]
    lower = s >= t                                  # the cell's two triangles: (00, 10, 11) and (00, 11, 01)
    k1 = np.where(lower, g[a1, b0], g[a1, b1])
    k2 = np.where(lower, g[a1, b1], g[a0, b1])
    c, _f = _pick(sel, rows)
    lines = np.stack([g[0, :], g[-1, :], g[:, 0], g[:, -1]])
    ea, eb = lines[:, sel[c]].ravel(), lines[:, sel[c + 1]].ravel()
    corners = np.array([g[0, 0], g[-1, 0], g[-1, -1], g[0, -1]])
    plan = (g[a0, b0], k1, k2, g[I, J], ea, eb, lines[:, rows].ravel(), corners)
    if len(_PLANS) > 64:
        _PLANS.clear()
    _PLANS[key] = plan
    return plan


def grid_error(g, sel, xy, P, uv_sets, texels=GRID_TEXELS, curved=False, stride=1) -> float:
    """How far a grid that keeps rows and columns ``sel`` of the vertex grid ``g`` is from the full one, in
    raster texels (``texels`` across the tile): the largest of
    * the overlay coordinates of each vertex against the ones interpolated where it lies in a coarse triangle
      (barycentric in ``xy``, the vertices on the plane, or on the tangent plane of a curved tile);
    * on a curved tile, the vertex against the coarse triangle's surface;
    * on the tile's edges, the vertex against the coarse edge (what a neighbour's edge may run along).
    ``uv_sets``: per-vertex (N, 2) coordinates. ``P``: ECEF (N, 3). Few numpy calls: it runs in cesium-native's
    load threads, which share Python's lock."""
    v00, k1, k2, me, ea, eb, em, corners = _plan(g, np.asarray(sel), stride)
    c4 = P[corners]
    size = max(float(np.sqrt(((c4 - np.roll(c4, 1, axis=0)) ** 2).sum(axis=1)).max()), 1e-9)
    cols = [uv * (texels / np.maximum(np.ptp(uv, axis=0), 1e-12)) for uv in uv_sets]
    if curved:                                      # per axis, times sqrt(3): at least the distance
        cols.append(P * (texels * 1.7320508 / size))
    worst = 0.0
    if cols:
        A, B, C, X = xy[v00], xy[k1], xy[k2], xy[me]
        BA, CA, XA = B - A, C - A, X - A
        d = BA[:, 0] * CA[:, 1] - CA[:, 0] * BA[:, 1]
        if np.any(np.abs(d) < 1e-18):
            return math.inf
        w1 = ((XA[:, 0] * CA[:, 1] - CA[:, 0] * XA[:, 1]) / d)[:, None]
        w2 = ((BA[:, 0] * XA[:, 1] - XA[:, 0] * BA[:, 1]) / d)[:, None]
        M = np.concatenate(cols, axis=1) if len(cols) > 1 else cols[0]
        M0 = M[v00]
        worst = float(np.abs(M0 + w1 * (M[k1] - M0) + w2 * (M[k2] - M0) - M[me]).max())
    Pa = P[ea]                                      # the edges: each vertex against its coarse chord
    ab, am = P[eb] - Pa, P[em] - Pa
    cr = np.stack([ab[:, 1] * am[:, 2] - ab[:, 2] * am[:, 1], ab[:, 2] * am[:, 0] - ab[:, 0] * am[:, 2],
                   ab[:, 0] * am[:, 1] - ab[:, 1] * am[:, 0]], axis=1)
    dist = np.sqrt((cr * cr).sum(axis=1) / np.maximum((ab * ab).sum(axis=1), 1e-24))
    return max(worst, float(dist.max()) / size * texels)


def grid_faces(n: int, flip: bool = False) -> np.ndarray:
    """Triangles of an (n + 1) x (n + 1) grid of vertices numbered [i * (n + 1) + j], each cell split along
    its 00-11 diagonal (as grid_error assumes)."""
    m = n + 1
    i, j = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    v00 = (i * m + j).ravel()
    v10, v01, v11 = v00 + m, v00 + 1, v00 + m + 1
    F = np.concatenate([np.stack([v00, v10, v11], 1), np.stack([v00, v11, v01], 1)])
    return np.ascontiguousarray(F[:, [0, 2, 1]] if flip else F, dtype=np.int32)


_CORNERS: dict = {}                 # faces of a layout -> (first, last) corner of each vertex


def _corner_maps(F, n: int):
    """For each vertex, a corner (row of the per-corner arrays) that uses it, and the last one: per-vertex
    values without going through the per-corner arrays whole. Cached per face layout: the ellipsoid's tiles
    share it."""
    F = np.asarray(F)
    key = (n, len(F), tuple(int(v) for v in F[0]), tuple(int(v) for v in F[-1]))
    maps = _CORNERS.get(key)
    if maps is None:
        flat = F.ravel()
        first = np.full(n, -1, np.int64)
        last = np.full(n, -1, np.int64)
        first[flat[::-1]] = np.arange(len(flat))[::-1]
        last[flat] = np.arange(len(flat))
        maps = (first, last) if (first >= 0).all() else None
        if len(_CORNERS) > 16:
            _CORNERS.clear()
        _CORNERS[key] = maps
    return maps


def _lattice(lat, lon):
    """The points as an (m, m) array of their indices, [longitude, latitude], when each column has one
    latitude and each row one longitude (a sample of cesium-native's grid), else None."""
    m = int(round(math.sqrt(len(lat))))
    idx = np.arange(m * m).reshape(m, m)
    for g in (idx, idx.T):
        la, lo = lat[g], lon[g]
        lo = (lo - lo[0, 0] + math.pi) % (2 * math.pi) - math.pi
        dla, dlo = np.diff(la[0]), np.diff(lo[:, 0])
        if not ((np.all(dla > 0) or np.all(dla < 0)) and (np.all(dlo > 0) or np.all(dlo < 0))):
            continue
        if np.abs(la - la[:1, :]).max() <= 1e-3 * np.abs(dla).min() and \
                np.abs(lo - lo[:, :1]).max() <= 1e-3 * np.abs(dlo).min():
            return g
    return None


def _plane_xy(P, cfg):
    """Where the points lie for the barycentric weights: on the plane for a flat plane, else on the tangent
    plane at their centre."""
    if cfg is not None and cfg.get("shape") != "CURVED":
        la0, lo0, h0 = cfg["origin"]
        q = (P - _ecef(la0, lo0, h0)) @ enu_basis(la0, lo0).T
    else:
        c = P.mean(axis=0)
        cl, co = _geodetic(c[None, :])
        q = (P - c) @ enu_basis(math.degrees(cl[0]), math.degrees(co[0])).T
    return np.ascontiguousarray(q[:, :2])


def _apply_grid(payload, keep, n, to_ecef, loop_of):
    """The payload cut down to the vertices ``keep`` ((n + 1) x (n + 1), grid order), with cesium-native's
    winding. ``to_ecef(ids)``: ECEF of vertices; ``loop_of(key, ids)``: per-vertex values of a per-corner
    array."""
    F0 = np.asarray(payload["faces"][0])
    N = len(payload["verts"])
    P0, Pk = to_ecef(F0), to_ecef(keep)
    up = geodetic_normals(P0[:1])[0]
    orig = np.dot(np.cross(P0[1] - P0[0], P0[2] - P0[0]), up)
    newF = grid_faces(n)
    mine = np.dot(np.cross(Pk[newF[0, 1]] - Pk[newF[0, 0]], Pk[newF[0, 2]] - Pk[newF[0, 0]]), up)
    if (orig > 0) != (mine > 0):
        newF = grid_faces(n, flip=True)
    corners = newF.ravel()
    if payload.get("uvs") is not None:
        payload["uvs"] = np.ascontiguousarray(loop_of("uvs", keep)[corners], dtype=np.float32)
    for tid in list((payload.get("overlay_uvs") or {}).keys()):
        payload["overlay_uvs"][tid] = np.ascontiguousarray(loop_of(("ov", tid), keep)[corners], dtype=np.float32)
    payload["verts"] = np.ascontiguousarray(np.asarray(payload["verts"])[keep])
    for key in ("normals", "colors"):
        a = payload.get(key)
        if a is not None and len(a) == N:
            payload[key] = np.ascontiguousarray(np.asarray(a)[keep])
    fm = payload.get("face_mat")
    payload["faces"] = newF
    payload["face_mat"] = np.full(len(newF), int(fm[0]) if fm is not None and len(fm) else 0, np.int32)
    for key in ("edges", "corner_edge", "sharp_edge", "sound"):
        payload.pop(key, None)
    return N, len(keep)


def _loop_arrays(payload):
    out = {}
    if payload.get("uvs") is not None:
        out["uvs"] = np.asarray(payload["uvs"])
    for tid, a in (payload.get("overlay_uvs") or {}).items():
        out[("ov", tid)] = np.asarray(a)
    return out


def _one_cell(payload, V, off, H, cfg, texels, max_px):
    """The common case, a tile small enough for one cell per side, looked at on every third row and column of
    its vertices only (and with a margin: under half the limit there). Every array stays under ~500 numbers:
    numpy lets go of Python's lock on bigger ones, and the load threads then wait for one another (40 ms a tile
    instead of 1). Returns the result, or None to look at the tile in full."""
    N = len(V)
    r = int(round(math.sqrt(N)))
    F = payload["faces"]
    if r < 4 or r * r != N or len(F) != 2 * (r - 1) ** 2:
        return None
    maps = _corner_maps(F, N)
    if maps is None:
        return None
    first, last = maps
    rows = np.unique(np.append(np.arange(0, r, 3), r - 1))
    S = np.arange(N).reshape(r, r)[np.ix_(rows, rows)].ravel()

    def to_ecef(ids):
        return (np.asarray(V[ids], np.float64) + off) @ H[:3, :3].T + H[:3, 3]
    P = to_ecef(S)
    lat, lon = _geodetic(P)
    if np.abs(lat).max() > math.radians(89.9):
        return None
    gs = _lattice(lat, lon)
    if gs is None:
        return None
    loops = _loop_arrays(payload)
    uv_sets = []
    for k, a in loops.items():
        if len(a) != len(F) * 3:
            return None
        v = np.asarray(a[first[S]], np.float64)
        if np.abs(v - a[last[S]]).max(initial=0.0) > 1e-6:      # a seam
            return None
        if k != "uvs" or len(loops) == 1:
            uv_sets.append(v)
    m = gs.shape[0]
    curved = not (cfg is not None and cfg.get("shape") != "CURVED")
    if grid_error(gs, np.array([0, m - 1]), _plane_xy(P, cfg), P, uv_sets, texels, curved=curved) > 0.5 * max_px:
        return None
    keep = S[gs[np.ix_([0, m - 1], [0, m - 1])].ravel()]
    return _apply_grid(payload, keep, 1, to_ecef, lambda k, ids: np.asarray(loops[k][first[ids]], np.float64))


def coarsen_payload(payload: dict, tile_to_ecef, cfg=None, texels=GRID_TEXELS, max_px=GRID_ERROR_PX):
    """A native_mesh payload of an ellipsoid tile (a WGS84 globe's, an Image Plane's) on a coarser grid, in
    place, before it is pressed: the fewest GRID_STEPS segments per side that keep ``grid_error`` under
    ``max_px``. ``cfg``: the plane's settings (parse_plane_url) or None (the globe); a flat plane's triangles
    are measured where they will lie, on the plane. Returns (vertices before, after), or None when the tile
    is left as it is (not a grid, a seam in its coordinates, per-vertex metadata, nothing coarser fits).
    The caller works out the mesh's edges again (native_mesh._topology)."""
    F = payload.get("faces")
    if payload.get("points") or F is None or not len(F) or payload.get("features") or payload.get("vertex_columns"):
        return None
    V = np.asarray(payload.get("verts"))
    H = np.asarray(tile_to_ecef, np.float64).reshape(4, 4)
    off = np.asarray(payload.get("offset") or (0.0, 0.0, 0.0), np.float64)
    res = _one_cell(payload, V, off, H, cfg, texels, max_px)
    if res is not None:
        return res
    N = len(V)
    P = (np.asarray(V, np.float64) + off) @ H[:3, :3].T + H[:3, 3]
    lat, lon = _geodetic(P)
    g = grid_of(lat, lon)
    if g is None:
        return None
    r = g.shape[0]
    F = np.asarray(F)
    loops = {}                                      # per-corner arrays, per vertex
    for k, a in _loop_arrays(payload).items():
        loops[k] = per_vertex(a, F, N)
    if any(v is None for v in loops.values()):
        return None
    flat = cfg is not None and cfg.get("shape") != "CURVED"
    xy = _plane_xy(P, cfg)
    uv_sets = [v for k, v in loops.items() if k != "uvs"] or [v for v in loops.values()]
    steps = [n for n in GRID_STEPS if n < r - 1]

    def grid(n):
        return np.round(np.linspace(0, r - 1, n + 1)).astype(int)

    def fits(n):
        # a quick look at every third row and column first: the error is smooth, so a grid that stays under
        # half the limit there fits, one over the limit does not; in between, every vertex is checked
        e = grid_error(g, grid(n), xy, P, uv_sets, texels, curved=not flat, stride=3)
        if e <= 0.5 * max_px or e > max_px:
            return e <= max_px
        return grid_error(g, grid(n), xy, P, uv_sets, texels, curved=not flat) <= max_px
    # the error shrinks as the steps grow: the first step that fits, by halves
    lo, hi = 0, len(steps) - 1
    if hi < 0:
        return None
    if not fits(steps[0]):
        if not fits(steps[hi]):
            return None
        lo = 1
    else:
        hi = 0
    while lo < hi:
        mid = (lo + hi) // 2
        if fits(steps[mid]):
            hi = mid
        else:
            lo = mid + 1
    sel = grid(steps[lo])
    keep = g[np.ix_(sel, sel)].ravel()
    return _apply_grid(payload, keep, len(sel) - 1, lambda ids: P[ids], lambda k, ids: loops[k][ids])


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
