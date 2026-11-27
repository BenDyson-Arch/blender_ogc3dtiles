"""Merge Settled Tiles (experimental developer preference, off by default): fewer objects for Blender to evaluate
and draw while the view rests.

Why: every depsgraph evaluation walks every object of the depsgraph (~2.5 us per object even when one other
object moved, ~6 us when any mesh changed, measured on 5.3), and the viewport draws each object separately. Four
neighbouring tiles in one object cost about a third of four objects (measured: a geometry evaluation of 800 tiles
4.1 -> 1.5 ms, a Material Preview frame 7.1 -> 5.8 ms).

What is merged: pooled mesh tiles (``ply_tiles`` MESH_KIND: plain photogrammetry meshes, one material, no
modifier, no feature metadata, no raster overlay) that cesium-native has kept on screen, unchanged, for
MERGE_SETTLE_S, grouped by their cesium parent tile (siblings: neighbours that a change of detail replaces
together, and the group is spatially compact, so its float32 coordinates stay small). A group of at least
MERGE_MIN tiles becomes one mesh object ("merged object") under the stream's root, in its collection:

* the members' geometry in the merged object's space (member matrices applied in float64), their UVs and
  corner normals as they are (rotated when the members' matrices are not translations of each other);
* one material slot per member, holding the member's own material (and so its pooled image): relighting,
  material clipping, X-ray, backface and colour-correction changes reach the merged object as they reach the tile;
* per-tile identity: a per-face INT attribute ``ogc3d_tile`` (the member index = the material slot) and the JSON
  map ``ogc3d_merged`` on the object: [{"i", "url", "holder", "slot", "meta"}];
* hidden from renders exactly when its members would be (it is only made of shown tiles).

The members stay what they were (pooled per-tile objects with their mesh, material and records in
``st["tiles"]``), parked out of the depsgraph (hide_viewport) and out of renders while merged. Splitting gives
them back unchanged: hide_viewport and hide_render off, the merged object and its mesh deleted (one
``batch_remove`` for every group split in the tick). Every path that changes a member splits its group first:
a visibility change (``split_keys`` at the top of ``ui._apply_visibility``), a free or a rebuild of the tile, a
stream's teardown, Freeze, save, globe navigation, and any feature turning on that works per tile object
(``blocked``). Streaming never waits for a merge: merges happen at rest, in batches of at most MERGE_BATCH_MS per
tick, at most every MERGE_PERIOD_S (each batch costs one relations rebuild).

Not merged (``blocked`` / ``eligible``): PLY (Geometry Nodes) tiles, points, splats, voxels, terrain and other
tiles with normals of their own, tiles with feature metadata or raster overlays, streams with Clipping Geometry
(clip_nodes), Tile Geometry, datasets, Color tiles by (per-object level / error), Show Tile Bounds by object.
"""
from __future__ import annotations

import json
import time

import bpy
import numpy as np

CONFIG = {"enabled": False}
MERGE_SETTLE_S = 4.0        # shown and unchanged this long before a tile may be merged
MERGE_MIN = 3               # tiles of one parent at least (a group of 1-2 saves little for its rebuild)
MERGE_MAX = 16              # material slots per merged object at most
MERGE_PERIOD_S = 1.0        # a merge batch at most this often (one relations rebuild each)
MERGE_BATCH_MS = 6.0        # main-thread time per batch at most while tiles load (always at least one group)
MERGE_IDLE_MS = 30.0        # ... when nothing loads (the batch's relations rebuild costs ~25 ms at 600 objects anyway)
MERGED_PROP = "ogc3d_merged"            # on a merged object: JSON list of its members
TILE_ATTR = "ogc3d_tile"                # per-face INT attribute: member index (= material slot)
STATS = {"merges": 0, "merged_tiles": 0, "splits": 0, "split_tiles": 0, "merge_ms": 0.0, "split_ms": 0.0}


def configure(enabled: bool) -> None:
    CONFIG["enabled"] = bool(enabled)


def reset_stats() -> None:
    for k in STATS:
        STATS[k] = 0.0 if k.endswith("_ms") else 0


def _groups(st) -> dict:
    return st.setdefault("merged", {})          # group id -> {"obj": name, "mesh": name, "keys": [...]}


def _of(st) -> dict:
    return st.setdefault("merged_of", {})       # tile key -> group id


def is_merged(st, key) -> bool:
    return key in st.get("merged_of", ())


def member_keys(st) -> set:
    return set(st.get("merged_of", ()))


def blocked(scene, st) -> str:
    """Why this stream's tiles may not be merged now ('' = they may)."""
    props = scene.ogc3dtiles
    if not CONFIG["enabled"]:
        return "off"
    if st.get("mode") != "native" or st.get("backend") is None:
        return "not cesium-native"
    if getattr(props, "tile_geometry", False):
        return "tile geometry"
    if getattr(props, "meta_color", False):
        return "color tiles by"
    if getattr(props, "tile_bounds", "OFF") not in ("OFF", "VOLUME"):
        return "tile bounds by object"
    if st.get("datasets"):
        return "datasets"
    root = bpy.data.objects.get(st.get("root_obj") or "")
    from ..clip_nodes import CFG_PROP
    if root is None or CFG_PROP in root:
        return "clipping geometry"
    return ""


def eligible(o) -> bool:
    """A pooled mesh tile as the pool made it: one textured material, no modifier, triangles, corner normals."""
    from . import ply_tiles
    key = ply_tiles._taken.get(o.name)
    if key is None or key[2] != ply_tiles.MESH_KIND or o.type != "MESH" or o.modifiers or o.data is None:
        return False
    me = o.data
    if len(me.materials) != 1 or me.materials[0] is None or o.hide_viewport:
        return False
    a = me.attributes
    names = {x.name for x in a}
    return ("custom_normal" in names and "UVMap" in names and names <= _KNOWN_ATTRS
            and len(me.loops) == 3 * len(me.polygons) and not o.get("ogc3d_features"))


_KNOWN_ATTRS = {"position", ".edge_verts", ".corner_vert", ".corner_edge", "UVMap", "custom_normal", "sharp_face",
                "material_index", ".select_vert", ".select_edge", ".select_poly"}


# ── merge ─────────────────────────────────────────────────────────────────────────────────────────────────
def _read(me):
    n_v, n_e, n_c, n_f = len(me.vertices), len(me.edges), len(me.loops), len(me.polygons)
    a = me.attributes
    pos = np.empty(n_v * 3, np.float32)
    a["position"].data.foreach_get("vector", pos)
    ev = np.empty(n_e * 2, np.int32)
    a[".edge_verts"].data.foreach_get("value", ev)
    cv = np.empty(n_c, np.int32)
    a[".corner_vert"].data.foreach_get("value", cv)
    ce = np.empty(n_c, np.int32)
    a[".corner_edge"].data.foreach_get("value", ce)
    uv = np.empty(n_c * 2, np.float32)
    a["UVMap"].data.foreach_get("vector", uv)
    nattr = a["custom_normal"]
    cn = np.empty(len(nattr.data) * 3, np.float32)       # per vertex (POINT) or per corner
    nattr.data.foreach_get("vector", cn)
    return pos, ev, cv, ce, uv, cn, n_f, nattr.domain


def _merge_group(st, coll, root, gid, recs) -> bool:
    objs = [bpy.data.objects.get(r.holder) for _k, r in recs]
    if any(o is None for o in objs):
        return False
    M0 = np.array(objs[0].matrix_world, np.float64)
    inv0 = np.linalg.inv(M0)
    parts = []
    raw = [_read(o.data) for o in objs]
    point = all(r[7] == "POINT" for r in raw)
    for o, (pos, ev, cv, ce, uv, cn, n_f, dom) in zip(objs, raw, strict=True):
        if not point and dom == "POINT":                 # mixed domains: everything per corner
            cn = cn.reshape(-1, 3)[cv].ravel()
        R = inv0 @ np.array(o.matrix_world, np.float64)
        P = pos.reshape(-1, 3).astype(np.float64) @ R[:3, :3].T + R[:3, 3]
        lin = R[:3, :3]
        if not np.allclose(lin, np.eye(3), rtol=0, atol=1e-12):
            nm = np.linalg.inv(lin).T
            C = cn.reshape(-1, 3).astype(np.float64) @ nm.T
            C /= np.maximum(np.linalg.norm(C, axis=1, keepdims=True), 1e-30)
            cn = C.astype(np.float32).ravel()
        parts.append((P.astype(np.float32).ravel(), ev, cv, ce, uv, cn, n_f))
    # int32 offsets: an int64 array makes foreach_set convert element by element (~1 ms per call)
    nv = np.cumsum([0] + [len(p[0]) // 3 for p in parts]).astype(np.int32)
    ne = np.cumsum([0] + [len(p[1]) // 2 for p in parts]).astype(np.int32)
    n_f = sum(p[6] for p in parts)
    me = bpy.data.meshes.new("OGC3D merged")
    me.vertices.add(int(nv[-1]))
    me.attributes["position"].data.foreach_set("vector", np.concatenate([p[0] for p in parts]))
    me.edges.add(int(ne[-1]))
    cat = np.concatenate
    me.attributes[".edge_verts"].data.foreach_set("value", cat([p[1] + nv[i] for i, p in enumerate(parts)]))
    me.loops.add(n_f * 3)
    me.attributes[".corner_vert"].data.foreach_set("value", cat([p[2] + nv[i] for i, p in enumerate(parts)]))
    me.attributes[".corner_edge"].data.foreach_set("value", cat([p[3] + ne[i] for i, p in enumerate(parts)]))
    me.polygons.add(n_f)
    me.polygons.foreach_set("loop_start", np.arange(0, n_f * 3, 3, dtype=np.int32))
    idx = np.concatenate([np.full(p[6], i, np.int32) for i, p in enumerate(parts)])
    # the material index as an attribute: polygons.foreach_set("material_index") goes item by item (3.7 ms for
    # 23k faces, the attribute 0.01 ms)
    me.attributes.new("material_index", "INT", "FACE").data.foreach_set("value", idx)
    me.attributes.new(TILE_ATTR, "INT", "FACE").data.foreach_set("value", idx)
    me.attributes.new("UVMap", "FLOAT2", "CORNER").data.foreach_set("vector", np.concatenate([p[4] for p in parts]))
    me.attributes.new("custom_normal", "FLOAT_VECTOR", "POINT" if point else "CORNER").data.foreach_set(
        "vector", np.concatenate([p[5] for p in parts]))
    for o in objs:
        me.materials.append(o.data.materials[0])
    me.update()
    ob = bpy.data.objects.new("OGC3D merged", me)
    coll.objects.link(ob)
    ob.parent = root
    from mathutils import Matrix
    ob.matrix_parent_inverse = Matrix.Identity(4)
    ob.matrix_world = objs[0].matrix_world.copy()
    from . import TILE_META_PROP
    members = []
    for i, ((k, _r), o) in enumerate(zip(recs, objs, strict=True)):
        members.append({"i": i, "url": k, "holder": o.name, "slot": i, "meta": o.get(TILE_META_PROP)})
    ob["tile_url"] = "merged:" + str(gid)        # a tile object for the tools that look for tile_url
    ob[MERGED_PROP] = json.dumps(members, separators=(",", ":"))
    from . import _render_pending, _tile_coll
    _tile_coll[ob.name] = coll.name
    ob.select_set(False)
    for o in objs:                               # the members leave the depsgraph and the renders
        o.hide_viewport = True
        if not o.hide_render:
            o.hide_render = True
        _render_pending.pop(o.name, None)
    _groups(st)[gid] = {"obj": ob.name, "mesh": me.name, "keys": [k for k, _r in recs]}
    of = _of(st)
    for k, _r in recs:
        of[k] = gid
    return True


def upkeep(scene, st, now, moving, budget_ms) -> int:
    """At rest: merge settled groups (see the module docstring), at most MERGE_BATCH_MS. Splits everything when
    merging is not allowed for this stream any more. Returns the tiles merged."""
    why = blocked(scene, st)
    if why:
        if st.get("merged"):
            split_all(st)
        return 0
    if moving or now - st.get("merge_t", 0.0) < MERGE_PERIOD_S:
        return 0
    backend = st["backend"]
    anc = getattr(backend, "tile_ancestors", {})
    of = _of(st)
    by_parent = {}
    for k, rec in st["tiles"].items():
        if not rec.visible or rec.parked or k in of or now - rec.hidden_t < MERGE_SETTLE_S:
            continue
        chain = anc.get(k)
        if not chain:
            continue
        by_parent.setdefault(chain[0], []).append((k, rec))
    if not by_parent:
        return 0
    from . import ply_tiles  # noqa: F401
    root = bpy.data.objects.get(st.get("root_obj") or "")
    coll = bpy.data.collections.get(st.get("coll") or "")
    if root is None or coll is None:
        return 0
    t0 = time.perf_counter()
    limit = MERGE_IDLE_MS if st.get("pending", 0) == 0 else max(1.0, min(MERGE_BATCH_MS, budget_ms))
    n = 0
    for parent, recs in by_parent.items():
        recs = [(k, r) for k, r in recs if (o := bpy.data.objects.get(r.holder)) is not None and eligible(o)]
        if len(recs) < MERGE_MIN:
            continue
        recs.sort(key=lambda kr: kr[0])
        for i in range(0, len(recs), MERGE_MAX):
            chunk = recs[i:i + MERGE_MAX]
            if len(chunk) < MERGE_MIN:
                continue
            st["merge_seq"] = st.get("merge_seq", 0) + 1
            if _merge_group(st, coll, root, f"{parent}#{st['merge_seq']}", chunk):
                n += len(chunk)
                STATS["merges"] += 1
        if n and (time.perf_counter() - t0) * 1000.0 >= limit:
            break
    if n:
        st["merge_t"] = now
        ms = (time.perf_counter() - t0) * 1000.0
        STATS["merged_tiles"] += n
        STATS["merge_ms"] += ms
        from ..ui import _rebuild_cause
        _rebuild_cause("merge")
        from ..tileset import timeline
        if timeline.on():
            timeline.add("merge", "", (n, round(ms, 3), len(_groups(st))))
    return n


# ── split ─────────────────────────────────────────────────────────────────────────────────────────────────
def _split_groups(st, gids) -> int:
    groups, of = _groups(st), _of(st)
    if not gids:
        return 0
    t0 = time.perf_counter()
    ids, n = [], 0
    from . import _tile_coll
    for gid in gids:
        g = groups.pop(gid, None)
        if g is None:
            continue
        for k in g["keys"]:
            of.pop(k, None)
            rec = st["tiles"].get(k)
            o = bpy.data.objects.get(rec.holder) if rec is not None else None
            if o is not None:
                o.hide_viewport = False          # its eye visibility (shown) never changed while merged
                if o.hide_render:
                    o.hide_render = False
                n += 1
        ob = bpy.data.objects.get(g["obj"])
        if ob is not None:
            _tile_coll.pop(ob.name, None)
            ids.append(ob)
        me = bpy.data.meshes.get(g["mesh"])
        if me is not None:
            ids.append(me)
    if ids:
        bpy.data.batch_remove(ids)
    ms = (time.perf_counter() - t0) * 1000.0
    STATS["splits"] += len(gids)
    STATS["split_tiles"] += n
    STATS["split_ms"] += ms
    from ..ui import _rebuild_cause
    _rebuild_cause("split")
    from ..tileset import timeline
    if timeline.on():
        timeline.add("split", "", (n, round(ms, 3), len(groups)))
    return n


def split_keys(st, keys) -> int:
    """Split the groups of these tile keys (before any of them changes). Returns the tiles given back."""
    of = st.get("merged_of")
    if not of:
        return 0
    gids = {of[k] for k in keys if k in of}
    return _split_groups(st, gids)


def split_all(st) -> int:
    return _split_groups(st, list(st.get("merged", {})))


def split_everything() -> int:
    """Every stream (Freeze, save, globe navigation)."""
    from ..ui import _state
    return sum(split_all(st) for st in _state["streams"].values() if st.get("merged"))


def merged_objects(st) -> list:
    return [g["obj"] for g in st.get("merged", {}).values()]


def members(obj) -> list:
    """The member records of a merged object (the JSON map), [] for any other object."""
    raw = obj.get(MERGED_PROP) if obj is not None else None
    return json.loads(raw) if raw else []
