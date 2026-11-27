"""Pooled mesh tiles: tile objects made ahead, written into, and recycled (main thread).

Adding an object, a mesh, a material or an image to the file rebuilds the relations of the whole
depsgraph at the next evaluation (~17 us per object in the scene, ~40 ms for 700 tiles), whatever
else the tile costs, and deleting one does too. A photogrammetry tile (a textured triangle mesh
without normals of its own: Google Photorealistic 3D Tiles and most others) is therefore written
into an object of a pool (``io._build_pooled``): the worker that decoded it has prepared its
arrays (``tileset.mesh_arrays``: shared vertices, corner normals, edges) and its decoded pixels,
and the main thread writes them into the pool object's mesh and image, one attribute write per
array. Nothing is created, so no relations rebuild.

Pool objects are made while the view rests and nothing loads (``pool_fill``, one rebuild for the
batch): eye-hidden, parented to the stream's root, in its collection, with a fresh material and
an 8-bit image of their own. They carry POOL_PROP and no tile_url, so the streaming, eviction and
the tools that look for tiles never see them; Stop and Clear delete the rest.

Recycling: a tile cesium-native unloads goes back to the pool instead of being deleted (a
deletion is a relations rebuild in every tick that removes one, the most frequent rebuild under
churn). A parked one (out of the depsgraph) goes to the reserve, taken when the ready pool is empty
or moved back in batches at rest (``pool_activate``). Only tiles whose material and modifiers are
as the pool made them (no tile hook added nodes or modifiers since: clipping, relighting, metadata
colours, x-ray ...) are recycled; the others are deleted as before.
"""
from __future__ import annotations

import bpy

POOL_PROP = "ogc3d_pool"
POOL_TARGET = 64            # objects per pool key (each an object in the depsgraph, ~6 us per
                            # evaluation; about two of the biggest at-rest batches of new tiles)
POOL_BATCH = 32             # made per tick (one relations rebuild each)
POOL_MISS_BATCH = 8         # made at once when a build finds its pool empty
POOL_CAP = 512              # pool objects per key, ready and reserve together: more deleted at rest
SIG_PROP = "ogc3d_pool_sig"     # signature() of a pool object as made: recycled while it matches
POOL_STATS = {"hit": 0, "miss": 0, "made": 0, "taken": 0, "from_reserve": 0, "recycled": 0,
              "not_recycled": 0}
_pool = {}                  # (root name, collection name, unlit) -> [object names]
_reserve = {}               # key -> names of parked pool objects
_taken = {}                 # tile object name -> its pool key
_wanted = set()             # keys a build asked for: filled at rest


def configure() -> bool:
    """At Start: tiles built from payloads (the Direct mesh preference) get their topology,
    normals and arrays on the worker and are written into pool objects; their images come as
    decoded pixels, at the resolution their size on screen needs (``tileset.tex_lod``)."""
    from ..tileset import mesh_arrays, native_mesh, seam_normals, tex_lod, weld
    from . import addon_pref
    on = bool(addon_pref("direct_mesh", True))
    for mod in (weld, seam_normals, mesh_arrays, tex_lod):
        mod.configure(on)
    native_mesh.PIXELS["enabled"] = on
    return on


def pooling() -> bool:
    """Tiles come from the object pool this session."""
    from ..tileset import mesh_arrays
    return bool(mesh_arrays.CONFIG["enabled"])


def pool_key(root, coll, unlit) -> tuple:
    return (root.name, coll.name, bool(unlit))


def pool_size(key=None) -> int:
    if key is not None:
        return len(_pool.get(key, ()))
    return sum(len(v) for v in _pool.values())


def pool_take(key):
    """A pool object for this key, or None: a ready one (in the depsgraph, eye-hidden), else a
    parked one from the reserve (back in the depsgraph: one relations rebuild)."""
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


def signature(o) -> str:
    """What the tile hooks may change: the material's nodes, the object's modifiers."""
    try:
        mat = o.data.materials[0] if o.data is not None and len(o.data.materials) else None
        nodes = (sorted((n.bl_idname, bool(n.mute)) for n in mat.node_tree.nodes)
                 if mat and mat.node_tree else [])
        return repr((nodes, [m.type for m in o.modifiers],
                     bool(mat.use_backface_culling) if mat else None))
    except (AttributeError, ReferenceError):
        return ""


def note_taken(o, key) -> None:
    _taken[o.name] = key


def recycle(o, sig_now=None) -> bool:
    """Main thread: the tile object ``o`` back into the pool (see "recycling" above). False:
    delete it instead."""
    key = _taken.pop(o.name, None)
    if key is None or o.get(SIG_PROP) is None:
        return False
    if (sig_now or signature(o)) != o[SIG_PROP]:
        POOL_STATS["not_recycled"] += 1
        return False
    if len(_pool.get(key, ())) + len(_reserve.get(key, ())) >= POOL_CAP:
        return False
    from . import POOL_FREE_PROP, TILE_META_PROP, hide_new_tile
    for prop in ("tile_url", TILE_META_PROP):
        if prop in o:
            del o[prop]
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
    """At rest: up to n parked reserve objects back into the depsgraph as ready pool objects (one
    relations rebuild for the batch, instead of making new ones)."""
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
    """Pool objects over POOL_CAP per key (ready pool first: it costs every evaluation), to
    delete."""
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


def pool_fill(scene, root, coll, unlit, n=POOL_TARGET) -> int:
    """Main thread, at rest: make objects until the key has n. Returns how many were made."""
    from mathutils import Matrix

    from . import _material_from_payload, _pool_image, hide_new_tile
    key = pool_key(root, coll, unlit)
    names = _pool.setdefault(key, [])
    made = 0
    while len(names) < n:
        me = bpy.data.meshes.new("OGC3D pool")
        mat = _material_from_payload({"name": "tile", "unlit": unlit}, _pool_image(),
                                     f"pool{id(me)}")
        # Instant switches: the tileset's nodes now, not at take
        try:
            from .. import blend, color_correct

            color_correct.prewire_pool_material(scene, root.name, mat)
            blend.prewire_pool_material(mat)
        except Exception as e:  # noqa: BLE001
            print(f"[3DTiles] pool material: {e}")
        me.materials.append(mat)
        o = bpy.data.objects.new("OGC3D pool", me)
        o[POOL_PROP] = 1
        coll.objects.link(o)
        o.parent = root
        o.matrix_parent_inverse = Matrix.Identity(4)
        hide_new_tile(o, True, coll)
        o.select_set(False)
        o[SIG_PROP] = signature(o)
        names.append(o.name)
        made += 1
    POOL_STATS["made"] += made
    return made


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
                    ids.extend(
                        n.image
                        for n in (m.node_tree.nodes if m.node_tree else ())
                        if n.type == "TEX_IMAGE" and n.image is not None
                    )
    return ids


def delete_pool_objects(objs) -> int:
    ids = _with_data([o for o in objs if o is not None])
    if ids:
        bpy.data.batch_remove(ids)
    return len(objs)


def pool_clear() -> int:
    """Delete every pool object (and its mesh, material and image)."""
    objs = []
    for names in [*_pool.values(), *_reserve.values()]:
        for nm in names:
            o = bpy.data.objects.get(nm)
            if o is not None and POOL_PROP in o:
                objs.append(o)
    ids = _with_data(objs)
    pool_forget()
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
    """(root, collection, unlit) of the keys builds asked for whose objects still exist."""
    out = []
    for key in list(_wanted):
        root, coll = bpy.data.objects.get(key[0]), bpy.data.collections.get(key[1])
        if root is None or coll is None:
            _wanted.discard(key)
            _pool.pop(key, None)
            continue
        out.append((root, coll, key[2]))
    return out
