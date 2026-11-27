"""Tiles built by a Geometry Nodes "Import PLY" node (experimental).

The payload's mesh is written to a PLY file (``tileset.ply_payload``, normally on the worker that decoded the
tile). Its object gets a mesh of its own that holds no faces, only two loose vertices at the corners of the
tile's box (so ``Object.bound_box`` is right before the first evaluation) and the tile's materials (so
everything that reads ``obj.data.materials`` keeps working), and a first Geometry Nodes modifier, ``OGC3D PLY``:

    Import PLY (Path) → Set Material (one per slot, by the ogc3d_mat vertex value)
                      → [seam normals: the ogc3d_n* attributes captured per corner]
                      → [weld: Merge by Distance of the ogc3d_weld copies, tileset.weld]
                      → [seam normals: Set Mesh Normal (Free, Corner) | no normals: Set Shade Smooth (faces),
                         sharp edges above SKIRT_SHARP_DEG] → Group Output

The geometry is only in the evaluated mesh: ``geometry(o)`` gives it to the code that reads vertices.

Files live in one folder per session (``/dev/shm`` on Linux when writable, else the system temp folder). A
tile's file is deleted after its object is (``release``, from ``io.remove_tiles``); files no object uses are
deleted at Start, Stop, Clear and unregister, and the folder when Blender exits.
"""
from __future__ import annotations

import atexit
import math
import os
import shutil
import sys
import tempfile
import time

import bpy

from ..tileset import ply_payload

PLY_MOD = "OGC3D PLY"
PATH_PROP = "ogc3d_ply"           # on the tile object: the file its modifier reads
COUNT_PROP = "ogc3d_ply_counts"   # (vertices, faces) of the imported mesh
GROUP_PREFIX = "OGC3D PLY Tile"
MIN_VERSION = (5, 2, 0)           # tested on 5.2 and 5.3 (Import PLY node, custom normals, UVMap from s/t,
                                  # Compare / Set Shade Smooth socket names)

_dir = [None]
_live = set()                     # files used by a tile object of this session
STATS = {"ply": [0, 0.0], "mesh": [0, 0.0], "mesh pool": [0, 0.0], "eligible_fallback": {}}


# ── availability, folder ──────────────────────────────────────────────────────
def available() -> bool:
    return bpy.app.version >= MIN_VERSION and hasattr(bpy.types, "GeometryNodeImportPLY")


def session_dir() -> str:
    if _dir[0] and os.path.isdir(_dir[0]):
        return _dir[0]
    base = None
    if sys.platform.startswith("linux") and os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK):
        base = "/dev/shm"
    _dir[0] = tempfile.mkdtemp(prefix="ogc3d_ply_", dir=base)
    atexit.register(shutil.rmtree, _dir[0], True)
    return _dir[0]


def enabled() -> bool:
    return bool(ply_payload.CONFIG["enabled"])


def configure() -> bool:
    """At Start: PLY tiles and pooled mesh tiles on or off for this session's streams (the preferences, read
    once like Direct mesh)."""
    from . import addon_pref
    direct = bool(addon_pref("direct_mesh", True))
    on = bool(addon_pref("ply_tiles", True) and direct and available())
    ply_payload.configure(on, session_dir() if on else None)
    from ..tileset import mesh_arrays, native_mesh
    mesh = bool(addon_pref("pooled_mesh_tiles", True) and direct)
    mesh_arrays.configure(mesh)
    native_mesh.PIXELS["enabled"] = on or mesh   # decoded pixels for the object pool's images
    reset_stats()
    cleanup()
    return on


def pooling() -> bool:
    """Tiles come from the object pool this session (PLY tiles, pooled mesh tiles)."""
    from ..tileset import mesh_arrays
    return enabled() or mesh_arrays.CONFIG["enabled"]


# ── stats ─────────────────────────────────────────────────────────────────────
def reset_stats() -> None:
    STATS["ply"] = [0, 0.0]
    STATS["mesh"] = [0, 0.0]
    STATS["mesh pool"] = [0, 0.0]
    STATS["eligible_fallback"] = {}


def record(kind, seconds) -> None:
    if kind in ("ply", "mesh", "mesh pool"):
        STATS[kind][0] += 1
        STATS[kind][1] += seconds


def stats_text() -> str:
    parts = []
    for kind, label in (("ply", "PLY"), ("mesh pool", "pooled mesh"), ("mesh", "mesh")):
        n, s = STATS[kind]
        if n:
            parts.append(f"{label} {1000.0 * s / n:.2f} ms ×{n}")
    return ("Tile build: " + " · ".join(parts)) if parts else ""


# ── files ─────────────────────────────────────────────────────────────────────
def _drop(path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def claim(payload: dict):
    """The PLY info for this build, or None for the mesh path. Uses the worker's file, or writes one now."""
    info = payload.get("ply")
    if info is not None:
        path = info["path"]
        if not os.path.isfile(path):
            info = None
        elif path in _live:                      # the same payload built twice: each object its own file
            new = ply_payload.new_path()
            try:
                os.link(path, new)
            except OSError:
                shutil.copyfile(path, new)
            info = dict(info, path=new)
    if info is None:
        why = ply_payload.ineligible(payload)
        if why is not None:
            if payload.get("faces") is not None and len(payload["faces"]):
                fb = STATS["eligible_fallback"]
                fb[why] = fb.get(why, 0) + 1
            return None
        try:
            info = ply_payload.write(payload, ply_payload.new_path())
        except OSError as e:
            print(f"[3DTiles] PLY write failed: {e}")
            info = None
        if info is None:
            fb = STATS["eligible_fallback"]
            fb["seams"] = fb.get("seams", 0) + 1
            return None
    _live.add(info["path"])
    return info


def discard(payload: dict) -> None:
    """A payload that took the mesh path after all: its file goes."""
    info = payload.get("ply")
    if info is not None and info["path"] not in _live:
        _drop(info["path"])


def release(paths) -> None:
    """Objects deleted: their files go (after the objects, so no evaluation can read a missing file)."""
    for p in paths:
        if p:
            _live.discard(p)
            _drop(p)


def cleanup(remove_dir=False) -> int:
    """Delete the files of this session that no tile object uses."""
    folder = _dir[0]
    if not folder or not os.path.isdir(folder):
        return 0
    used = {o.get(PATH_PROP) for o in bpy.data.objects if PATH_PROP in o}
    _live.intersection_update(used)
    n = 0
    for name in os.listdir(folder):
        p = os.path.join(folder, name)
        if p not in used:
            _drop(p)
            n += 1
    if remove_dir and not used:
        shutil.rmtree(folder, ignore_errors=True)
        _dir[0] = None
    return n


# ── node groups ───────────────────────────────────────────────────────────────
def _group_name(n_mats, normals, weld=False, overlays=()) -> str:
    return (f"{GROUP_PREFIX} {n_mats}{' F' if normals == 'free' else (' N' if normals else '')}"
            f"{' W' if weld else ''}{(' O' + '.'.join(str(t) for t in overlays)) if overlays else ''}")


GROUP_VERSION = 5


def node_group(n_mats: int, normals, weld: bool = False, overlays=()):
    """Import PLY → materials (per face, before any merge) → [seam normals: captured per corner]
    → [weld: Merge by Distance of the ogc3d_weld vertices] → [seam normals: free corner normals |
    no normals: smooth faces, edges sharper than SKIRT_SHARP_DEG sharp] → helper attributes removed."""
    overlays = tuple(sorted(int(t) for t in overlays))
    name = _group_name(n_mats, normals, weld, overlays)
    ng = bpy.data.node_groups.get(name)
    if ng is not None and ng.get("ogc3d_ply_v") == GROUP_VERSION:
        return ng
    if ng is None:
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    else:
        ng.nodes.clear()
        ng.interface.clear()
    ng["ogc3d_ply_v"] = GROUP_VERSION
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Path", in_out="INPUT", socket_type="NodeSocketString")
    for i in range(n_mats):
        ng.interface.new_socket(f"Material {i}", in_out="INPUT", socket_type="NodeSocketMaterial")
    if weld:
        ng.interface.new_socket("Weld Distance", in_out="INPUT", socket_type="NodeSocketFloat")
        sk = ng.interface.new_socket("Merge", in_out="INPUT", socket_type="NodeSocketBool")
        sk.default_value = True
    N, L = ng.nodes.new, ng.links.new
    gi, go = N("NodeGroupInput"), N("NodeGroupOutput")
    gi.location = (-900, 0)
    imp = N("GeometryNodeImportPLY")
    imp.location = (-700, 0)
    L(gi.outputs["Path"], imp.inputs["Path"])
    geo, x = imp.outputs[0], -500
    remove = []

    def named(nm, data_type="FLOAT", y=-300):
        na = N("GeometryNodeInputNamedAttribute")
        na.data_type = data_type
        na.inputs["Name"].default_value = nm
        na.location = (x, y)
        return na.outputs["Attribute"]

    # materials first: faces keep them through the merge
    if n_mats:
        attr = named(ply_payload.MAT_ATTR) if n_mats > 1 else None
        for i in range(n_mats):
            sm = N("GeometryNodeSetMaterial")
            sm.location = (x + 200 * (i + 1), 0)
            L(geo, sm.inputs["Geometry"])
            L(gi.outputs[f"Material {i}"], sm.inputs["Material"])
            if attr is not None and i > 0:       # slot 0 on every face first: the slots keep the payload's order
                cmp_ = N("FunctionNodeCompare")
                cmp_.data_type, cmp_.operation = "FLOAT", "EQUAL"
                cmp_.inputs["B"].default_value = float(i)
                cmp_.inputs["Epsilon"].default_value = 0.25
                cmp_.location = (x + 200 * (i + 1), -250)
                L(attr, cmp_.inputs["A"])
                L(cmp_.outputs[0], sm.inputs["Selection"])
            geo = sm.outputs[0]
        x += 200 * (n_mats + 1)
        if attr is not None:
            remove.append(ply_payload.MAT_ATTR)
    corner_normal = None
    captured_ov = {}
    if normals == "free" or overlays:
        # per-vertex values that are per corner in the mesh path: captured per corner before the copies of
        # a vertex are joined (seam normals: three floats; raster overlay coordinates: two floats each)
        cap = N("GeometryNodeCaptureAttribute")
        cap.domain = "CORNER"
        cap.location = (x + 200, 0)
        L(geo, cap.inputs["Geometry"])

        def combine(attrs, axes):
            comb = N("ShaderNodeCombineXYZ")
            comb.location = (x, -250)
            for nm, axis in zip(attrs, axes):
                L(named(nm, y=-400), comb.inputs[axis])
            return comb.outputs[0]
        if normals == "free":
            cap.capture_items.new("VECTOR", "Normal")
            L(combine(ply_payload.FREE_NORMAL_ATTRS, "XYZ"), cap.inputs["Normal"])
            corner_normal = cap.outputs["Normal"]
            remove += ply_payload.FREE_NORMAL_ATTRS
        for tid in overlays:
            item = f"ov{tid}"
            cap.capture_items.new("VECTOR", item)
            L(combine(ply_payload.overlay_attrs(tid), "XY"), cap.inputs[item])
            captured_ov[tid] = cap.outputs[item]
            remove += ply_payload.overlay_attrs(tid)
        geo, x = cap.outputs["Geometry"], x + 400
    if weld:
        # the copies of a vertex (snapped onto one position by tileset.weld) joined; corner attributes (UVMap,
        # the captured normals) and face materials stay. Only for tiles that have copies ("Merge", per tile:
        # most terrain tiles have none, and the merge is ~60% of the modifier's time); the switch is lazy, so
        # the merge is not even evaluated when off
        mg = N("GeometryNodeMergeByDistance")
        mg.location = (x + 200, 0)
        try:
            mg.inputs["Mode"].default_value = "All"
        except (KeyError, TypeError):
            mg.mode = "ALL"
        L(geo, mg.inputs["Geometry"])
        L(named(ply_payload.WELD_ATTR), mg.inputs["Selection"])
        L(gi.outputs["Weld Distance"], mg.inputs["Distance"])
        sw = N("GeometryNodeSwitch")
        sw.input_type = "GEOMETRY"
        sw.location = (x + 400, 0)
        L(gi.outputs["Merge"], sw.inputs["Switch"])
        L(geo, sw.inputs["False"])
        L(mg.outputs[0], sw.inputs["True"])
        geo, x = sw.outputs[0], x + 600
        remove.append(ply_payload.WELD_ATTR)
    for tid, value in captured_ov.items():
        # the UV map the overlay nodes of the material read (io.OVERLAY_UV_PREFIX + id), per corner as in the
        # mesh path
        from . import OVERLAY_UV_PREFIX
        st = N("GeometryNodeStoreNamedAttribute")
        st.data_type, st.domain = "FLOAT2", "CORNER"
        st.inputs["Name"].default_value = f"{OVERLAY_UV_PREFIX}{tid}"
        st.location = (x + 200, -150)
        L(geo, st.inputs["Geometry"])
        L(value, st.inputs["Value"])
        geo, x = st.outputs[0], x + 400
    if corner_normal is not None:
        sn = N("GeometryNodeSetMeshNormal")
        sn.mode, sn.domain = "FREE", "CORNER"
        sn.location = (x + 200, 0)
        L(geo, sn.inputs["Mesh"])
        L(corner_normal, sn.inputs["Custom Normal"])
        geo, x = sn.outputs[0], x + 400
    elif not normals:
        # the mesh path's look: smooth faces, edges sharper than the tile skirts split normals
        from . import SKIRT_SHARP_DEG
        sf = N("GeometryNodeSetShadeSmooth")
        sf.domain = "FACE"
        sf.inputs["Shade Smooth"].default_value = True
        sf.location = (x, 0)
        L(geo, sf.inputs[0])
        ang, nb = N("GeometryNodeInputMeshEdgeAngle"), N("GeometryNodeInputMeshEdgeNeighbors")
        ang.location, nb.location = (x - 200, -250), (x - 200, -400)
        c1 = N("FunctionNodeCompare")
        c1.data_type, c1.operation = "FLOAT", "GREATER_THAN"
        c1.inputs["B"].default_value = math.radians(SKIRT_SHARP_DEG)
        L(ang.outputs["Unsigned Angle"], c1.inputs["A"])
        c2 = N("FunctionNodeCompare")
        c2.data_type, c2.operation = "INT", "GREATER_THAN"
        c2.inputs["B"].default_value = 2                 # more than two faces on an edge: sharp, as Blender does
        L(nb.outputs["Face Count"], c2.inputs["A"])
        nor = N("FunctionNodeBooleanMath")
        nor.operation = "NOR"
        c1.location, c2.location, nor.location = (x, -250), (x, -400), (x + 200, -300)
        L(c1.outputs[0], nor.inputs[0])
        L(c2.outputs[0], nor.inputs[1])
        se = N("GeometryNodeSetShadeSmooth")
        se.domain = "EDGE"
        se.location = (x + 400, 0)
        L(sf.outputs[0], se.inputs[0])
        L(nor.outputs[0], se.inputs["Shade Smooth"])
        geo, x = se.outputs[0], x + 600
    for nm in remove:
        rm = N("GeometryNodeRemoveAttribute")
        rm.inputs["Name"].default_value = nm
        rm.location = (x, 0)
        L(geo, rm.inputs["Geometry"])
        geo, x = rm.outputs[0], x + 200
    go.location = (x + 200, 0)
    L(geo, go.inputs[0])
    return ng


# ── tiles ─────────────────────────────────────────────────────────────────────
def placeholder_mesh(me, info) -> None:
    """Two loose vertices at the box corners: the bounds before the first evaluation (and when hidden)."""
    lo, hi = info["bounds"]
    me.vertices.add(2)
    me.vertices.foreach_set("co", [*lo, *hi])


NORMALS_MOD = "OGC3D Normals"


def wants_normals_mod(normals) -> bool:
    """"Smooth Normals Across Seams" on a PLY tile without normals of its own: Blender computes them."""
    from ..tileset import seam_normals
    return not normals and seam_normals.CONFIG["enabled"]


def add_normals_mod(obj) -> None:
    """Area-weighted normals within the smoothing fans the node group's sharp edges (above SKIRT_SHARP_DEG)
    bound: what tileset.seam_normals computed on the worker, here in Blender's C++ (Weighted Normal,
    Face Area, Keep Sharp), right after the PLY modifier, on the tile joined across its seams."""
    if obj.modifiers.get(NORMALS_MOD) is not None:
        return
    m = obj.modifiers.new(NORMALS_MOD, "WEIGHTED_NORMAL")
    m.mode = "FACE_AREA"
    m.weight = 50
    m.keep_sharp = True
    m.show_expanded = False
    i = obj.modifiers.find(PLY_MOD)
    if i >= 0 and obj.modifiers.find(NORMALS_MOD) != i + 1:
        obj.modifiers.move(obj.modifiers.find(NORMALS_MOD), i + 1)


def attach(obj, info, materials) -> None:
    """The PLY modifier, first in the stack, reading this tile's file with its materials."""
    from . import _mod_input_set
    ng = node_group(len(materials), info["normals"], info.get("weld") is not None, info.get("overlays") or ())
    mod = obj.modifiers.new(PLY_MOD, "NODES")
    mod.node_group = ng
    mod.show_expanded = False
    if obj.modifiers.find(PLY_MOD) > 0:
        obj.modifiers.move(obj.modifiers.find(PLY_MOD), 0)
    ids = {item.name: item.identifier for item in ng.interface.items_tree
           if getattr(item, "in_out", "") == "INPUT"}
    _mod_input_set(mod, ids["Path"], info["path"])
    for i, m in enumerate(materials):
        if m is not None:
            _mod_input_set(mod, ids[f"Material {i}"], m)
    if info.get("weld") is not None:
        _mod_input_set(mod, ids["Weld Distance"], float(info["weld"]))
        _mod_input_set(mod, ids["Merge"], bool(info.get("merge", True)))
    if wants_normals_mod(info["normals"]):
        add_normals_mod(obj)
    obj[PATH_PROP] = info["path"]
    obj[COUNT_PROP] = (int(info["n_v"]), int(info["n_f"]))


# ── object pool ───────────────────────────────────────────────────────────────
# Adding an object to the scene rebuilds the relations of the whole depsgraph at the next evaluation (~40 ms
# for 700 tiles, measured), whatever else the tile costs. So PLY tiles are taken from a pool of objects made
# while the view rests and nothing loads (one rebuild for the batch): eye-hidden, parented to the stream's
# root, in its collection, with their PLY modifier and a fresh copy of the template material. Taking one sets
# the file path, the bounds, the image and the matrix: an object update, no relations rebuild (12 ms of
# evaluation instead of 42 for one tile among 700). Pool objects carry POOL_PROP and no tile_url, so the
# streaming, eviction and the tools that look for tiles never see them; Stop and Clear delete the rest.
# Only fresh pool objects are used, never evicted tiles: the tile hooks (clipping, relighting, x-ray, colour
# correction) then meet a material exactly like a new tile's.
POOL_PROP = "ogc3d_pool"
MESH_KIND = "mesh"          # the "normals" of a pool key whose objects are pooled mesh tiles (no modifier)
POOL_TARGET = 64            # objects per pool key (each an object in the depsgraph, ~6 us per evaluation;
                            # about two of the biggest at-rest batches of new tiles): ~16 MB of 256 px images
POOL_BATCH = 32             # made per tick (one relations rebuild each)
_pool = {}                        # (root name, collection name, normals variant, unlit) -> [object names]
_wanted = set()                   # keys a build asked for: filled at rest
POOL_STATS = {"hit": 0, "miss": 0, "made": 0, "taken": 0, "from_reserve": 0, "recycled": 0, "not_recycled": 0}
SIG_PROP = "ogc3d_pool_sig"     # signature() of a pool object as made: recycled only while it still matches


def pool_key(root, coll, normals, unlit, weld=False, overlays=(), textured=True) -> tuple:
    """``textured``: the tile's material has its own image (photogrammetry); terrain has none, only overlays."""
    return (root.name, coll.name, str(normals), bool(unlit), bool(weld), wants_normals_mod(normals),
            tuple(sorted(int(t) for t in overlays)), bool(textured))


def pool_size(key=None) -> int:
    if key is not None:
        return len(_pool.get(key, ()))
    return sum(len(v) for v in _pool.values())


def pool_take(key):
    """A pool object for this key, or None: a ready one (in the depsgraph, eye-hidden), else a parked one from
    the reserve (recycled tiles that had left the depsgraph: back in it, one relations rebuild)."""
    _wanted.add(key)
    POOL_STATS["taken"] += 1
    for store, parked in ((_pool, False), (_reserve, True)):
        names = store.get(key)
        while names:
            o = bpy.data.objects.get(names.pop())
            if o is not None and POOL_PROP in o:
                if parked:
                    o.hide_viewport = False
                    POOL_STATS["from_reserve"] += 1
                return o
    return None


# ── recycling ─────────────────────────────────────────────────────────────────
# A tile cesium-native unloads goes back to the pool instead of being deleted (bpy.data.batch_remove, one
# relations rebuild per tick that removes any, measured as the most frequent rebuild under churn): its object,
# mesh, material and pool image are kept, its PLY file deleted. One that had left the depsgraph (parked) goes
# to the reserve, taken when the ready pool is empty or moved back in batches at rest (pool_activate). Only
# tiles whose material and modifiers are as the pool made them (no tile hook added nodes or modifiers since:
# clipping, relighting, metadata colours, x-ray ...) are recycled; the others are deleted as before.
POOL_MISS_BATCH = 8         # made at once when a build finds its pool empty
POOL_CAP = 512              # pool objects per key, ready and reserve together: more are deleted at rest
_reserve = {}               # key -> names of parked pool objects
_taken = {}                 # tile object name -> its pool key


def signature(o) -> str:
    """What the tile hooks may change: the material's nodes, the object's modifiers."""
    try:
        mat = o.data.materials[0] if o.data is not None and len(o.data.materials) else None
        nodes = sorted((n.bl_idname, bool(n.mute)) for n in mat.node_tree.nodes) if mat and mat.node_tree else []
        return repr((nodes, [m.type for m in o.modifiers], bool(mat.use_backface_culling) if mat else None))
    except (AttributeError, ReferenceError):
        return ""


def note_taken(o, key) -> None:
    _taken[o.name] = key


def recycle(o, sig_now=None) -> bool:
    """Main thread: the tile object ``o`` back into the pool (see "recycling"). False: delete it instead."""
    key = _taken.pop(o.name, None)
    if key is None or o.get(SIG_PROP) is None:
        return False
    if (sig_now or signature(o)) != o[SIG_PROP]:
        POOL_STATS["not_recycled"] += 1
        return False
    if len(_pool.get(key, ())) + len(_reserve.get(key, ())) >= POOL_CAP:
        return False
    path = o.get(PATH_PROP)
    for prop in ("tile_url", "ogc3d_tile_metadata", PATH_PROP, COUNT_PROP):
        if prop in o:
            del o[prop]
    release([path] if path else ())
    from . import POOL_FREE_PROP, hide_new_tile
    try:
        mat = o.data.materials[0]
        for n in mat.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image is not None:
                n.image[POOL_FREE_PROP] = 1
    except (AttributeError, IndexError, TypeError):
        pass
    o[POOL_PROP] = 1
    o.name = "OGC3D pool"
    hide_new_tile(o, True)
    (_reserve if o.hide_viewport else _pool).setdefault(key, []).append(o.name)
    POOL_STATS["recycled"] += 1
    return True


def reserve_size(key=None) -> int:
    if key is not None:
        return len(_reserve.get(key, ()))
    return sum(len(v) for v in _reserve.values())


def pool_activate(key, n) -> int:
    """At rest: up to n parked reserve objects back into the depsgraph as ready pool objects (one relations
    rebuild for the batch, instead of making new ones)."""
    names = _reserve.get(key) or []
    moved = 0
    while names and moved < n:
        o = bpy.data.objects.get(names.pop())
        if o is None or POOL_PROP not in o:
            continue
        o.hide_viewport = False
        _pool.setdefault(key, []).append(o.name)
        moved += 1
    return moved


def pool_trim() -> list:
    """Pool objects over POOL_CAP per key (ready pool first: it costs every evaluation), to delete."""
    out = []
    for store in (_pool, _reserve):
        for key, names in store.items():
            over = len(_pool.get(key, ())) + len(_reserve.get(key, ())) - POOL_CAP
            while over > 0 and names:
                o = bpy.data.objects.get(names.pop())
                over -= 1
                if o is not None and POOL_PROP in o:
                    out.append(o)
    return out


def pool_fill(scene, root, coll, normals, unlit, weld=False, n=POOL_TARGET, overlays=(), slots=(),
              textured=True) -> int:
    """Main thread, at rest: make objects until the key has n. Returns how many were made. ``overlays``: the
    raster overlay coordinate ids of the tiles; ``slots``: (uid, order) of the stream's raster overlays, whose
    nodes and own image each pool material gets now (overlays.ensure_slot), hidden until a raster comes."""
    from . import _material_from_payload, _pool_image, hide_new_tile
    from .. import overlays as ovl
    key = pool_key(root, coll, normals, unlit, weld, overlays, textured)
    names = _pool.setdefault(key, [])
    made = 0
    mesh_tile = normals == MESH_KIND             # pooled mesh tiles: no modifier, the mesh is written on take
    ng = None if mesh_tile else node_group(1, normals, weld, overlays)
    tid0 = min(overlays) if overlays else 0
    ids = {} if mesh_tile else {item.name: item.identifier for item in ng.interface.items_tree
                                if getattr(item, "in_out", "") == "INPUT"}
    from . import _mod_input_set
    tmpl = _slot_template(unlit, slots, tid0, textured) if slots else None
    while len(names) < n:
        me = bpy.data.meshes.new("OGC3D pool")
        me.vertices.add(2)
        if tmpl is not None:                 # a copy of the nodes (~0.2 ms) instead of building them (~0.7 ms)
            mat = tmpl[0].copy()
            mat.name = f"tile_{id(me) % 10_000_000}"
            nodes = mat.node_tree.nodes
            if tmpl[1] is not None:
                nodes[tmpl[1]].image = _pool_image()
            for (uid, _order), tex in zip(slots, tmpl[2]):
                nodes[tex].image = ovl._own_image(uid)
        else:
            mat = _material_from_payload({"name": "tile", "unlit": unlit}, _pool_image() if textured else None,
                                         f"pool{id(me)}")
            for uid, order in slots:
                ovl.ensure_slot(mat, uid, order, 0.0, tid0)
        try:                                 # Instant switches: the tileset's nodes now, not at take time
            from .. import blend, color_correct
            color_correct.prewire_pool_material(scene, root.name, mat)
            blend.prewire_pool_material(mat)
        except Exception as e:               # noqa: BLE001
            print(f"[3DTiles] pool material: {e}")
        me.materials.append(mat)
        o = bpy.data.objects.new("OGC3D pool", me)
        o[POOL_PROP] = 1
        coll.objects.link(o)
        o.parent = root
        from mathutils import Matrix
        o.matrix_parent_inverse = Matrix.Identity(4)
        if not mesh_tile:
            mod = o.modifiers.new(PLY_MOD, "NODES")
            mod.node_group = ng
            mod.show_expanded = False
            _mod_input_set(mod, ids["Material 0"], mat)
            if wants_normals_mod(normals):
                add_normals_mod(o)
        hide_new_tile(o, True, coll)
        o.select_set(False)
        o[SIG_PROP] = signature(o)
        names.append(o.name)
        made += 1
    POOL_STATS["made"] += made
    return made


_slot_templates = {}              # (unlit, slots, overlay id) -> material name


def _slot_template(unlit, slots, tid0, textured=True):
    """(material, main texture node or None, overlay texture nodes): a pool material with the overlay nodes
    of ``slots`` and no images, copied for each pool object."""
    from . import _material_from_payload
    from .. import overlays as ovl
    key = (bool(unlit), tuple(slots), int(tid0), bool(textured))
    mat = bpy.data.materials.get(_slot_templates.get(key, ""))
    if mat is None:
        img = bpy.data.images.new(".OGC3D template", 1, 1) if textured else None
        mat = _material_from_payload({"name": "tile", "unlit": unlit}, img, "")
        mat.name = ".OGC3D pool overlay template"
        for uid, order in slots:
            ovl.ensure_slot(mat, uid, order, 0.0, tid0)
        for n in mat.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image is not None:
                old, n.image = n.image, None
                if old.users == 0:
                    bpy.data.images.remove(old)
        _slot_templates[key] = mat.name
    nodes = mat.node_tree.nodes
    texs = [ovl._names(uid)["tex"] for uid, _o in slots]
    main = next((n.name for n in nodes if n.type == "TEX_IMAGE" and n.name not in texs), None)
    if (main is None and textured) or any(nodes.get(t) is None for t in texs):
        return None
    return mat, main, texs


def _with_data(objs) -> list:
    """Pool objects plus their mesh, material and images (all theirs alone)."""
    ids = []
    for o in objs:
        ids.append(o)
        if o.data is not None:
            ids.append(o.data)
            for m in o.data.materials:
                if m is not None:
                    ids.append(m)
                    ids.extend(n.image for n in (m.node_tree.nodes if m.node_tree else ())
                               if n.type == "TEX_IMAGE" and n.image is not None)
    return ids


def delete_pool_objects(objs) -> int:
    ids = _with_data([o for o in objs if o is not None])
    if ids:
        bpy.data.batch_remove(ids)
    return len(objs)


def pool_clear() -> int:
    """Delete every pool object (and its mesh and material)."""
    objs = []
    for names in [*_pool.values(), *_reserve.values()]:
        for nm in names:
            o = bpy.data.objects.get(nm)
            if o is not None and POOL_PROP in o:
                objs.append(o)
    ids = _with_data(objs)
    _pool.clear()
    _reserve.clear()
    _taken.clear()
    _wanted.clear()
    if ids:
        bpy.data.batch_remove(ids)
    return len(ids)


def pool_forget() -> None:
    """A file was loaded: the names belong to the old one."""
    _pool.clear()
    _reserve.clear()
    _taken.clear()
    _wanted.clear()


def pool_wanted() -> list:
    """(root, collection, normals, unlit, weld, overlay ids, textured) of the keys builds asked for whose
    objects still exist."""
    out = []
    for key in list(_wanted):
        root, coll = bpy.data.objects.get(key[0]), bpy.data.collections.get(key[1])
        if root is None or coll is None:
            _wanted.discard(key)
            _pool.pop(key, None)
            continue
        normals = key[2] if key[2] in ("free", MESH_KIND) else key[2] == "True"
        out.append((root, coll, normals, key[3], key[4], key[6], key[7]))
    return out


def is_ply(obj) -> bool:
    return obj is not None and obj.type == "MESH" and PATH_PROP in obj


def first_free_index(obj) -> int:
    """Where a modifier that must come "first" goes: after the PLY import."""
    mods = obj.modifiers
    return 1 if len(mods) and mods[0].name == PLY_MOD else 0


def geometry(obj, depsgraph=None):
    """The mesh that holds a tile's faces: its data, or the evaluated mesh of a PLY tile (None when it has
    not been evaluated, e.g. hidden)."""
    if not is_ply(obj):
        return obj.data
    dg = depsgraph if depsgraph is not None else bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    me = ev.data if ev is not None else None
    if me is None or me == obj.data or not len(me.polygons):
        return None
    return me


def vertex_count(obj) -> int:
    c = obj.get(COUNT_PROP)
    return int(c[0]) if c is not None else 0


class timer:
    """Main-thread time of one tile build, for the panel's A/B line."""
    __slots__ = ("t0",)

    def __init__(self):
        self.t0 = time.perf_counter()

    def done(self, kind):
        record(kind, time.perf_counter() - self.t0)


def unregister() -> None:
    cleanup(remove_dir=True)
