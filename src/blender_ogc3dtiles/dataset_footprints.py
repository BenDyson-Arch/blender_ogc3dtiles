"""Outlines of the datasets of an aggregate tileset, at a fixed width on screen.

A 3dtiled aggregate gives each dataset leaf an ``extras.footprint``: its extent on the ground, a GeoJSON polygon
in degrees, with ``extras.heights`` ([min, max] metres) when known (feature_meta.parse_footprint). With
*Footprints* on in *Markers - datasets locations*, this draws each dataset's footprint as a line a few pixels wide
in every 3D viewport, next to its dot (dataset_dots), never instead of it.

- The outline lies on the ellipsoid at the dataset's lowest height when that is a ground height (-500 to
  9,000 m), else 0. Its edges are cut every
  MAX_STEP_DEG, so a long edge follows the curve of the Earth instead of going through it.
- It hangs from the dataset's Empty, as its tiles do: it moves with the Globe, the scene origin, and with the
  Empty when the user moves it (world = Empty · E_c · ECEF, E_c the east-north-up frame at the Empty's centre).
- Gone where the Earth is between it and the eye, faint where a tile is in front, as the dots. Drawn a
  thousandth of its distance nearer the eye (DEPTH_BIAS), so the ground it lies on does not cut it in dashes.
  Only the Empties that are visible get one: hide a dataset, or its tileset, and its outline goes.

Built once per tileset, in the root's frame, and built again only when a dataset Empty, the list or the
setting changes (looked at once a second). The Globe moves roots, not the batches: the root's matrix goes to
the shader, and the Earth test and the far clip are done there, per vertex. Nothing per frame in Python but
uniforms. Viewport only.
"""
from __future__ import annotations

import math
import time

import bpy
import numpy as np

PROP = "ogc3dtiles_dataset"            # dataset_empties.PROP
CENTRE = "ogc3dtiles_dataset_centre"   # dataset_empties.CENTRE

REFRESH_S = 1.0
MAX_STEP_DEG = 0.05                    # about 5.5 km of latitude: a chord sags 0.6 m below the curve
MAX_PIECES = 512                       # per edge
WIDTH_PX = 3.0                         # times the UI scale
COLOR = (1.0, 0.82, 0.25, 1.0)         # amber: the dots are white
HIDDEN_ALPHA = 0.3                     # where a tile is in front
DEPTH_BIAS = 1e-3                      # of the distance, towards the eye: the ground at that height does not hide
                                       # it (10 m from 10 km away), a building does
EARTH_RADIUS_M = 6.34e6                # dataset_dots.EARTH_RADIUS_M: under the lowest ground
_state = {"handle": None, "t": 0.0, "sig": None, "groups": [], "enu": {}, "ecef": {}, "keys": {}}


# --- no bpy: what the tests check ---------------------------------------------------------------------------

HEIGHT_RANGE = (-500.0, 9000.0)       # ground heights a dataset's lowest point can have, metres on the ellipsoid


def drape_height(heights) -> float:
    """The ellipsoidal height an outline lies at: the dataset's lowest height when it is a ground height, else 0.
    Root bounding volumes often pad their heights by tens of kilometres (Lyon 2023's region goes from -21 km to
    +22 km): an outline drawn there sits far under the ground and, seen tilted, shifts away from its dataset."""
    try:
        h = float(heights[0])
    except (TypeError, ValueError, IndexError):
        return 0.0
    return h if HEIGHT_RANGE[0] <= h <= HEIGHT_RANGE[1] else 0.0


def lonlat_to_ecef(lonlat, height=0.0):
    """(N, 3) ECEF metres of (lon, lat) degrees on WGS84 at an ellipsoidal height (one, or one per point).
    No bpy."""
    a, e2 = 6_378_137.0, 6.69437999014e-3
    ll = np.radians(np.asarray(lonlat, dtype=np.float64).reshape(-1, 2))
    lon, lat = ll[:, 0], ll[:, 1]
    sl, cl = np.sin(lat), np.cos(lat)
    N = a / np.sqrt(1.0 - e2 * sl * sl)
    height = np.asarray(height, dtype=np.float64)
    return np.c_[(N + height) * cl * np.cos(lon), (N + height) * cl * np.sin(lon), (N * (1.0 - e2) + height) * sl]


def enu_from_ecef(lat_deg, lon_deg, h):
    """4x4 taking ECEF to east-north-up at a WGS84 point (native_backend.enu_from_ecef_matrix). No bpy."""
    a, e2 = 6_378_137.0, 6.69437999014e-3
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    sl, cl, so, co = math.sin(lat), math.cos(lat), math.sin(lon), math.cos(lon)
    N = a / math.sqrt(1 - e2 * sl * sl)
    o = np.array([(N + h) * cl * co, (N + h) * cl * so, (N * (1 - e2) + h) * sl])
    R = np.array([[-so, co, 0.0], [-sl * co, -sl * so, cl], [cl * co, cl * so, sl]])
    M = np.eye(4)
    M[:3, :3], M[:3, 3] = R, -R @ o
    return M


def ecef_to_lla(x, y, z):
    """(lat, lon, h) of an ECEF point (traversal.ecef_to_geodetic). No bpy."""
    a, e2 = 6378137.0, 6.69437999014e-3
    p = math.hypot(x, y)
    lon, lat = math.atan2(y, x), math.atan2(z, p * (1 - e2))
    for _ in range(6):
        N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        lat = math.atan2(z + e2 * N * math.sin(lat), p)
    N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(lon), p / max(math.cos(lat), 1e-12) - N


def densify_segments(rings, max_step_deg=MAX_STEP_DEG, max_pieces=MAX_PIECES):
    """(S, 2, 2) float64: the edges of closed rings of (lon, lat) degrees cut into pieces no longer than
    ``max_step_deg`` (longitude counted at the edge's latitude), and (len(rings),) how many pieces each ring has.
    All rings at once: an aggregate has a thousand of them. An edge across the antimeridian goes the short way.
    No bpy."""
    rings = [np.asarray(r, dtype=np.float64).reshape(-1, 2) for r in rings]
    sizes = np.array([len(r) for r in rings], dtype=np.int64)
    if not len(rings) or not sizes.sum():
        return np.zeros((0, 2, 2)), np.zeros(len(rings), dtype=np.int64)
    p = np.concatenate(rings)
    i = np.arange(len(p))
    first = np.repeat(np.cumsum(sizes) - sizes, sizes)
    nxt = np.where(i + 1 == first + np.repeat(sizes, sizes), first, i + 1)      # the last point closes its ring
    d = p[nxt] - p
    d[:, 0] = (d[:, 0] + 180.0) % 360.0 - 180.0
    lat = np.radians(p[:, 1] + d[:, 1] / 2.0)
    n = np.clip(np.ceil(np.hypot(d[:, 0] * np.cos(lat), d[:, 1]) / max_step_deg), 1, max_pieces).astype(np.int64)
    edge = np.repeat(i, n)                                   # every piece: its edge, and where along it it starts
    t0 = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)) / n[edge]
    t1 = t0 + 1.0 / n[edge]
    segs = np.stack([p[edge] + d[edge] * t0[:, None], p[edge] + d[edge] * t1[:, None]], axis=1)
    ring_of_edge = np.repeat(np.arange(len(rings)), sizes)
    return segs, np.bincount(ring_of_edge, weights=n, minlength=len(rings)).astype(np.int64)


def footprints_ecef(footprints, max_step_deg=MAX_STEP_DEG):
    """(S, 2, 3) ECEF segments of many footprints [(rings, heights or None)], each on the ellipsoid at its lowest
    height (else 0), and (len(footprints),) how many segments each has. No bpy."""
    rings, h, owner = [], [], []
    for k, (rs, heights) in enumerate(footprints):
        for r in rs or ():
            rings.append(r)
            h.append(drape_height(heights))
            owner.append(k)
    segs, per_ring = densify_segments(rings, max_step_deg)
    hs = np.repeat(np.asarray(h, dtype=np.float64), per_ring)
    ecef = np.stack([lonlat_to_ecef(segs[:, 0], hs), lonlat_to_ecef(segs[:, 1], hs)], axis=1)
    counts = np.bincount(np.asarray(owner, dtype=np.int64), weights=per_ring, minlength=len(footprints))
    return ecef.reshape(-1, 2, 3), counts.astype(np.int64)


def local_segments(rings, heights, centre, max_step_deg=MAX_STEP_DEG):
    """(S, 2, 3) float64: the footprint's edges, densified and on the ellipsoid at the lowest height (else 0), in
    the east-north-up frame at ``centre`` (ECEF): the frame of the dataset's Empty before its own offset. None
    when the dataset is not georeferenced. No bpy."""
    E = enu_at(centre)
    if not rings or E is None:
        return None
    ecef, _n = footprints_ecef([(rings, heights)], max_step_deg)
    return ecef @ E[:3, :3].T + E[:3, 3]


def enu_at(centre):
    """enu_from_ecef at an ECEF point, None when it is not on the Earth (not georeferenced). No bpy."""
    c = np.asarray(centre, dtype=np.float64)
    if float(np.linalg.norm(c)) < 6.0e6:
        return None
    return enu_from_ecef(*ecef_to_lla(*c))


def quad_arrays(segs):
    """Vertex attributes and indices of the screen-space quads of (S, 2, 3) segments: four vertices per segment,
    each with its own end (pos), the other end (other), and (side, end): side -1 or 1 across the line, end 0 at
    the segment's start and 1 at its end; two triangles. No bpy."""
    s = np.asarray(segs, dtype=np.float64).reshape(-1, 2, 3)
    a, b = s[:, 0], s[:, 1]
    pos = np.stack([a, a, b, b], axis=1).reshape(-1, 3)
    other = np.stack([b, b, a, a], axis=1).reshape(-1, 3)
    side_end = np.tile(np.array([[-1.0, 0.0], [1.0, 0.0], [1.0, 1.0], [-1.0, 1.0]]), (len(s), 1))
    base = (np.arange(len(s)) * 4)[:, None]
    idx = (base + np.array([0, 1, 2, 0, 2, 3])[None, :]).reshape(-1, 3)
    return pos.astype(np.float32), other.astype(np.float32), side_end.astype(np.float32), idx.astype(np.int32)


# --- Blender ------------------------------------------------------------------------------------------------

def _roots(props) -> dict:
    """{root Empty of a tileset whose footprints are on: its stream}."""
    out = {}
    try:
        from .ui import _state as streams
        items = {it.uid: it for it in props.tilesets}
        for uid, st in streams["streams"].items():
            it = items.get(uid)
            if it is not None and st.get("root_obj") and it.dataset_empties \
                    and getattr(it, "dataset_footprints", True):
                out[st["root_obj"]] = st
    except Exception:                                # noqa: BLE001
        pass
    return out


def _shown(o) -> bool:
    try:
        return bool(o.visible_get())
    except Exception:                                # noqa: BLE001  (not in this view layer)
        return False


def _found(props):
    """[(root name, Empty, footprint)] of the visible dataset Empties that have a footprint."""
    from .tileset.feature_meta import TILESET_METADATA, content_key
    keys = _state["keys"]
    roots = _roots(props)
    if not roots:
        return [], roots
    out = []
    for o in bpy.data.objects:
        if o.type != "EMPTY" or PROP not in o or CENTRE not in o or o.parent is None or o.parent.name not in roots:
            continue
        url = o[PROP]
        key = keys.get(url)
        if key is None:
            key = keys[url] = content_key(url)
        fp = TILESET_METADATA.footprints.get(key)               # a dict read: no lock needed under the GIL
        if fp and _shown(o):
            out.append((o.parent.name, o, fp))
    return out, roots


def _enu(centre):
    """enu_at of an Empty's centre, kept."""
    key = tuple(centre)
    cache = _state["enu"]
    if key not in cache:
        if len(cache) > 8192:
            cache.clear()
        cache[key] = enu_at(key)
    return cache[key]


def _signature(found) -> tuple:
    """What the batches depend on: each Empty's footprint and its matrix in its root's frame (its parent inverse
    and its offset)."""
    rows = []
    for root, o, fp in found:
        m = o.matrix_parent_inverse @ o.matrix_basis
        m.freeze()                                     # a frozen Matrix hashes in C: 16 rounded floats did not
        rows.append((root, o.name, hash(fp), hash(m)))
    return tuple(sorted(rows))


def _root_frame(props, st):
    """4x4: ECEF to a stream's root frame, or None."""
    try:
        from .ui import _enu_from_ecef
        return np.asarray(_enu_from_ecef(props, st), np.float64)
    except Exception:                                # noqa: BLE001
        return None


def _earth_local(E):
    """(centre, radius) of the Earth in the root's frame."""
    return None if E is None else (E[:3, 3].copy(), EARTH_RADIUS_M * float(np.linalg.norm(E[:3, 0])))


def _ecef(found) -> list:
    """footprints_ecef of each dataset, kept per footprint: only those not seen yet are worked out, all at once."""
    cache = _state["ecef"]
    keys = [hash(fp) for _r, _o, fp in found]
    todo = {k: fp for k, (_r, _o, fp) in zip(keys, found) if k not in cache}
    if todo:
        if len(cache) + len(todo) > 8192:
            cache.clear()
            todo = {k: fp for k, (_r, _o, fp) in zip(keys, found)}
        ecef, counts = footprints_ecef(list(todo.values()))
        cache.update(zip(todo, np.split(ecef, np.cumsum(counts)[:-1])))
    return [cache[k] for k in keys]


def _own(o):
    """B · U · E_c of a dataset Empty: its matrix in the root's frame, after the east-north-up frame at its
    centre."""
    return np.asarray(o.matrix_parent_inverse @ o.matrix_basis, dtype=np.float64) @ _enu(o[CENTRE])


def _same_frame(A, B) -> bool:
    """Two ECEF-to-root matrices alike. Blender keeps an Empty's parent inverse in float32: its translation, some
    6,000 km, comes back within a metre or so; a frame that moved is off by much more."""
    return bool(np.allclose(A[:3, :3], B[:3, :3], rtol=0.0, atol=1e-5)
                and np.allclose(A[:3, 3], B[:3, 3], rtol=0.0, atol=5.0))


def _rebuild(props, found, roots) -> None:
    """Segments in each root's frame, grouped by root: each dataset's footprint on the ellipsoid (ECEF), through
    B · U · E_c. An Empty the user has not moved (U = 1) has B = E_root · E_c⁻¹ (dataset_empties.base_matrix),
    so all of those go through E_root in one product, once one of them is checked to agree. The GPU batches are
    made at the next draw."""
    from mathutils import Matrix
    ident = Matrix.Identity(4)
    found = [(root, o, fp) for root, o, fp in found if _enu(o[CENTRE]) is not None]
    per_root = {}
    for (root, o, _fp), part in zip(found, _ecef(found)):
        if len(part):
            per_root.setdefault(root, ([], []))[o.matrix_basis == ident].append((o, part))
    groups = []
    for root, (moved, still) in per_root.items():
        E = _root_frame(props, roots[root])
        if still and (E is None or not _same_frame(_own(still[0][0]), E)):
            moved, still = moved + still, []                 # the frame changed under them: one by one
        parts = [part.reshape(-1, 3) @ (M := _own(o))[:3, :3].T + M[:3, 3] for o, part in moved]
        if still:
            flat = np.concatenate([part for _o, part in still]).reshape(-1, 3)
            parts.append(flat @ E[:3, :3].T + E[:3, 3])
        segs = np.concatenate(parts).reshape(-1, 2, 3)
        groups.append({"root": root, "arrays": quad_arrays(segs), "earth": _earth_local(E),
                       "batch": None, "n": len(segs)})
    _state["groups"] = groups


def _redraw_later() -> None:
    """One redraw when the next look is due: a draw that came before it (the one right after an Empty was moved
    or hidden) would otherwise stay the last, with the old outlines and dots, until something else redraws."""
    if _state.get("later"):
        return
    _state["later"] = True

    def fire():
        _state["later"] = False
        wm = getattr(bpy.context, "window_manager", None)
        for w in (wm.windows if wm else ()):
            for a in w.screen.areas:
                if a.type == "VIEW_3D":
                    a.tag_redraw()
        return None
    bpy.app.timers.register(fire, first_interval=REFRESH_S + 0.05)


def _update(props) -> list:
    now = time.monotonic()
    if now - _state["t"] >= REFRESH_S:
        _state["t"] = now
        found, roots = _found(props)
        _state["any"] = bool(roots)                    # a tileset with footprints on: worth a later look
        sig = _signature(found)
        if sig != _state["sig"]:
            _state["sig"] = sig
            _rebuild(props, found, roots)
    elif _state.get("any"):
        _redraw_later()
    return _state["groups"]


VERT = """
vec3 pull(vec3 p) {                    // along the view ray: same place on screen, nearer in depth
  if (eyeFar.w <= 0.0) return p;
  vec3 d = p - eyeFar.xyz;
  float L = max(length(d), 1e-9);
  return eyeFar.xyz + d * min(1.0, 0.9 * eyeFar.w / L) * (1.0 - BIAS);
}
float seen(vec3 p) {                   // 0 when the Earth is between the point and the eye
  if (earth.w <= 0.0) return 1.0;
  vec3 d = p - eyeFar.xyz;
  float L = max(length(d), 1e-9);
  vec3 u = d / L;
  float t = clamp(dot(earth.xyz - eyeFar.xyz, u), 0.0, L);
  return length(eyeFar.xyz + u * t - earth.xyz) >= earth.w ? 1.0 : 0.0;
}
void main() {
  vSide = sideEnd.x;
  vSeen = seen(pos);
  vec4 a = mvp * vec4(pull(pos), 1.0);
  vec4 b = mvp * vec4(pull(other), 1.0);
  const float eps = 1e-5;
  if (a.w < eps && b.w < eps) { gl_Position = vec4(0.0, 0.0, 2.0, 1.0); return; }
  if (a.w < eps) a = mix(a, b, (eps - a.w) / (b.w - a.w));   // the end behind the eye: onto the near side
  if (b.w < eps) b = mix(b, a, (eps - b.w) / (a.w - b.w));
  vec2 half_vp = 0.5 * params.zw;
  vec2 sa = a.xy / a.w * half_vp, sb = b.xy / b.w * half_vp;
  vec2 dir = sideEnd.y > 0.5 ? sa - sb : sb - sa;           // the segment's own direction, at either end
  float len = length(dir);
  dir = len > 1e-6 ? dir / len : vec2(1.0, 0.0);
  float cap = sideEnd.y > 0.5 ? 1.0 : -1.0;                 // a square cap: out past each end
  vec2 off = (vec2(-dir.y, dir.x) * sideEnd.x + dir * cap) * 0.5 * params.x;
  gl_Position = vec4(a.xy + off / half_vp * a.w, a.z, a.w);
}
"""
FRAG = """
void main() {
  if (vSeen < 0.5) discard;
  float r = abs(vSide);
  float px = 2.0 / params.x;
  vec4 rim = vec4(0.0, 0.0, 0.0, 0.85);
  vec4 c = mix(color, rim, smoothstep(1.0 - 2.0 * px, 1.0 - px, r));
  c.a *= params.y * (1.0 - smoothstep(1.0 - px, 1.0, r));
  fragColor = c;
}
"""


def _shader():
    if _state.get("shader") is None:
        import gpu
        iface = gpu.types.GPUStageInterfaceInfo("ogc3d_footprint_iface")
        iface.smooth("FLOAT", "vSide")
        iface.smooth("FLOAT", "vSeen")
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant("MAT4", "mvp")
        info.push_constant("VEC4", "color")
        info.push_constant("VEC4", "earth")          # centre, radius (0: no test)
        info.push_constant("VEC4", "eyeFar")         # eye, far clip (0: none)
        info.push_constant("VEC4", "params")         # width px, alpha, viewport width, height
        info.vertex_in(0, "VEC3", "pos")
        info.vertex_in(1, "VEC3", "other")
        info.vertex_in(2, "VEC2", "sideEnd")
        info.vertex_out(iface)
        info.fragment_out(0, "VEC4", "fragColor")
        info.define("BIAS", repr(DEPTH_BIAS))
        info.vertex_source(VERT)
        info.fragment_source(FRAG)
        _state["shader"] = gpu.shader.create_from_info(info)
    return _state["shader"]


def _batch(shader, g):
    if g["batch"] is None:
        from gpu_extras.batch import batch_for_shader
        pos, other, side_end, idx = g["arrays"]
        g["batch"] = batch_for_shader(shader, "TRIS", {"pos": pos, "other": other, "sideEnd": side_end},
                                      indices=idx)
    return g["batch"]


def _draw():
    props = getattr(bpy.context.scene, "ogc3dtiles", None)
    try:
        rv, region = bpy.context.region_data, bpy.context.region
        if props is None or rv is None or region is None:
            return
        groups = _update(props)
        if not groups:
            return
        import gpu
        from mathutils import Vector
        shader = _shader()
        P = rv.perspective_matrix
        persp = rv.is_perspective
        eye_w = rv.view_matrix.inverted().translation
        far = 0.0
        if persp:
            W = rv.window_matrix
            far = W[2][3] / (W[2][2] + 1.0) if abs(W[2][2] + 1.0) > 1e-12 else 0.0
        width = WIDTH_PX * bpy.context.preferences.system.ui_scale + 1.0
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_mask_set(False)
        shader.bind()
        for g in groups:
            root = bpy.data.objects.get(g["root"])
            if root is None:
                continue
            Mw = root.matrix_world
            try:
                inv = Mw.inverted()
            except ValueError:
                continue
            scale = (Mw.to_3x3() @ Vector((1.0, 0.0, 0.0))).length or 1.0
            eye = inv @ eye_w
            shader.uniform_float("mvp", P @ Mw)
            earth = g["earth"]
            shader.uniform_float("earth", (*earth[0], earth[1]) if earth is not None and persp else (0, 0, 0, 0))
            shader.uniform_float("eyeFar", (*eye, far / scale if far else 0.0))
            batch = _batch(shader, g)
            for test, alpha in (("NONE", HIDDEN_ALPHA), ("LESS_EQUAL", 1.0)):   # faint behind a tile, whole elsewhere
                gpu.state.depth_test_set(test)
                shader.uniform_float("color", COLOR)
                shader.uniform_float("params", (width, alpha, float(region.width), float(region.height)))
                batch.draw(shader)
        gpu.state.depth_mask_set(True)
        gpu.state.depth_test_set("NONE")
        gpu.state.blend_set("NONE")
    except Exception as e:                           # noqa: BLE001
        if not _state.get("failed"):
            _state["failed"] = True
            print(f"[3DTiles] dataset footprints: {e}")


def count(props, st) -> int:
    """How many datasets of a stream's aggregate have a footprint (for the panel)."""
    from .tileset.feature_meta import TILESET_METADATA
    return sum(1 for d in TILESET_METADATA.datasets_of(st.get("url") or "") if d.get("footprint"))


def invalidate() -> None:
    _state["t"], _state["sig"], _state["groups"] = 0.0, None, []
    wm = getattr(bpy.context, "window_manager", None)
    for w in (wm.windows if wm else ()):
        for a in w.screen.areas:
            if a.type == "VIEW_3D":
                a.tag_redraw()


def on_load(*_args) -> None:
    invalidate()


def register():
    if _state["handle"] is None and not bpy.app.background:
        _state["handle"] = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_VIEW")
    bpy.app.handlers.persistent(on_load)
    if on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(on_load)


def unregister():
    if on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(on_load)
    if _state["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_state["handle"], "WINDOW")
        _state["handle"] = None
