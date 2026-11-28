"""Scatter objects where a raster overlay shows one colour: trees on the forest of a land-cover map, for instance.

An overlay with Scatter ticked is a mask. Every tile that gets that overlay also gets a Geometry Nodes modifier,
"Scatter <overlay uid>", which spreads points on the tile's faces, reads the overlay image at each point (through
the overlay's own texture coordinates, offset and scale, as the tile material does) and keeps only the points whose
colour is within Tolerance of the chosen one. A cone, or the chosen object, is instanced on each.

It runs as tiles get their overlay images (overlays.apply_event), so tiles streamed later are scattered too, and a
finer image of the same overlay replaces the coarser one. With no overlay set to scatter, the only cost is one
empty-dict test per overlay image.
"""
from __future__ import annotations

import bpy

GROUP = "OGC3D Scatter"
TREE_MAT = "OGC3D Scatter tree"
MOD_PREFIX = "Scatter "

_ACTIVE: dict | None = None          # overlay uid -> settings; None: not read from the scene yet


def _settings(ov) -> dict:
    return {"color": tuple(ov.scatter_color), "tolerance": float(ov.scatter_tolerance),
            "density": float(ov.scatter_density), "max": float(ov.scatter_max),
            "object": ov.scatter_object, "size": float(ov.scatter_size)}


def _read(scene) -> dict:
    out = {}
    props = getattr(scene, "ogc3dtiles", None)
    if props is None:
        return out
    for it in props.tilesets:
        if not it.use_overlays:
            continue
        for ov in it.overlays:
            if ov.enabled and ov.scatter and ov.uid:
                out[ov.uid] = _settings(ov)
    return out


def active(scene=None) -> dict:
    global _ACTIVE
    if _ACTIVE is None:
        _ACTIVE = _read(scene or bpy.context.scene)
    return _ACTIVE


def reset(*_args) -> None:
    """A file was loaded: read the settings again on the next overlay image."""
    global _ACTIVE
    _ACTIVE = None


reset._bpy_persistent = True


def _tree_material():
    m = bpy.data.materials.get(TREE_MAT)
    if m is None:
        m = bpy.data.materials.new(TREE_MAT)
        m.diffuse_color = (0.04, 0.2, 0.05, 1.0)
        m.use_nodes = True
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b is not None:
            b.inputs["Base Color"].default_value = (0.03, 0.16, 0.04, 1.0)
            b.inputs["Roughness"].default_value = 0.9
    return m


def _socket(ng, name, kind, default=None):
    s = ng.interface.new_socket(name, in_out="INPUT", socket_type=kind)
    if default is not None:
        s.default_value = default
    return s


def _random_float(N, lo, hi, seed=0):
    """A Random Value node of floats; its sockets are picked by type and name (their order changed in 5.x)."""
    r = N.new("FunctionNodeRandomValue"); r.data_type = "FLOAT"
    for sk in r.inputs:
        if sk.type == "VALUE" and sk.name == "Min":
            sk.default_value = lo
        elif sk.type == "VALUE" and sk.name == "Max":
            sk.default_value = hi
        elif sk.name == "Seed":
            sk.default_value = seed
    return r, next(o for o in r.outputs if o.type == "VALUE")


def group():
    """The shared node group. Its inputs are set per tile on the modifier."""
    ng = bpy.data.node_groups.get(GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(GROUP, "GeometryNodeTree")
    try:
        _build(ng)
    except Exception:
        bpy.data.node_groups.remove(ng)              # never leave a half-built group to be reused
        raise
    return ng


def _build(ng):
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    _socket(ng, "Image", "NodeSocketImage")
    _socket(ng, "UV", "NodeSocketString")
    _socket(ng, "Offset", "NodeSocketVector")
    _socket(ng, "Scale", "NodeSocketVector", (1.0, 1.0, 1.0))
    _socket(ng, "Color", "NodeSocketColor", (0.2, 0.5, 0.13, 1.0))
    _socket(ng, "Tolerance", "NodeSocketFloat", 0.12)
    _socket(ng, "Density", "NodeSocketFloat", 0.004)
    _socket(ng, "Max Points", "NodeSocketFloat", 6000.0)
    _socket(ng, "Size", "NodeSocketFloat", 1.0)
    _socket(ng, "Use Object", "NodeSocketBool", False)
    _socket(ng, "Object", "NodeSocketObject")
    _socket(ng, "Material", "NodeSocketMaterial")
    N, L = ng.nodes, ng.links
    gi = N.new("NodeGroupInput"); go = N.new("NodeGroupOutput")
    gi.location = (-1400, 0); go.location = (900, 0)
    # density = min(Density, Max Points / tile area): a coarse tile far away gets no more points than a near one
    area = N.new("GeometryNodeInputMeshFaceArea")
    stat = N.new("GeometryNodeAttributeStatistic"); stat.data_type = "FLOAT"; stat.domain = "FACE"
    L.new(gi.outputs["Geometry"], stat.inputs["Geometry"]); L.new(area.outputs["Area"], stat.inputs[2])
    div = N.new("ShaderNodeMath"); div.operation = "DIVIDE"
    L.new(gi.outputs["Max Points"], div.inputs[0]); L.new(stat.outputs["Sum"], div.inputs[1])
    mn = N.new("ShaderNodeMath"); mn.operation = "MINIMUM"
    L.new(gi.outputs["Density"], mn.inputs[0]); L.new(div.outputs[0], mn.inputs[1])
    pts = N.new("GeometryNodeDistributePointsOnFaces"); pts.distribute_method = "RANDOM"
    L.new(gi.outputs["Geometry"], pts.inputs["Mesh"]); L.new(mn.outputs[0], pts.inputs["Density"])
    # per point: overlay UV -> mask colour -> keep the points of the chosen colour
    uv = N.new("GeometryNodeInputNamedAttribute"); uv.data_type = "FLOAT_VECTOR"
    L.new(gi.outputs["UV"], uv.inputs["Name"])
    mul = N.new("ShaderNodeVectorMath"); mul.operation = "MULTIPLY"
    add = N.new("ShaderNodeVectorMath"); add.operation = "ADD"
    L.new(uv.outputs["Attribute"], mul.inputs[0]); L.new(gi.outputs["Scale"], mul.inputs[1])
    L.new(mul.outputs[0], add.inputs[0]); L.new(gi.outputs["Offset"], add.inputs[1])
    tex = N.new("GeometryNodeImageTexture"); tex.interpolation = "Closest"; tex.extension = "EXTEND"
    L.new(gi.outputs["Image"], tex.inputs["Image"]); L.new(add.outputs[0], tex.inputs["Vector"])
    dist = N.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
    L.new(tex.outputs["Color"], dist.inputs[0]); L.new(gi.outputs["Color"], dist.inputs[1])
    far = N.new("FunctionNodeCompare"); far.data_type = "FLOAT"; far.operation = "GREATER_THAN"
    L.new(dist.outputs["Value"], far.inputs[0]); L.new(gi.outputs["Tolerance"], far.inputs[1])
    dele = N.new("GeometryNodeDeleteGeometry"); dele.domain = "POINT"
    L.new(pts.outputs["Points"], dele.inputs["Geometry"]); L.new(far.outputs[0], dele.inputs["Selection"])
    # what is instanced: a cone 12 m tall (with the tree material), or the chosen object
    cone = N.new("GeometryNodeMeshCone"); cone.inputs["Vertices"].default_value = 6
    cone.inputs["Radius Bottom"].default_value = 2.5; cone.inputs["Depth"].default_value = 12.0
    lift = N.new("GeometryNodeTransform"); lift.inputs["Translation"].default_value = (0.0, 0.0, 6.0)
    L.new(cone.outputs["Mesh"], lift.inputs["Geometry"])
    setm = N.new("GeometryNodeSetMaterial")
    L.new(lift.outputs["Geometry"], setm.inputs["Geometry"]); L.new(gi.outputs["Material"], setm.inputs["Material"])
    info = N.new("GeometryNodeObjectInfo"); info.inputs["As Instance"].default_value = True
    L.new(gi.outputs["Object"], info.inputs["Object"])
    sw = N.new("GeometryNodeSwitch"); sw.input_type = "GEOMETRY"
    L.new(gi.outputs["Use Object"], sw.inputs["Switch"])
    L.new(setm.outputs["Geometry"], sw.inputs["False"]); L.new(info.outputs["Geometry"], sw.inputs["True"])
    # random size (0.6 to 1.4 x Size) and heading
    _rs, rs_out = _random_float(N, 0.6, 1.4)
    size = N.new("ShaderNodeMath"); size.operation = "MULTIPLY"
    L.new(rs_out, size.inputs[0]); L.new(gi.outputs["Size"], size.inputs[1])
    _rz, rz_out = _random_float(N, 0.0, 6.2832, seed=7)
    rot = N.new("ShaderNodeCombineXYZ")
    L.new(rz_out, rot.inputs["Z"])
    inst = N.new("GeometryNodeInstanceOnPoints")
    L.new(dele.outputs["Geometry"], inst.inputs["Points"]); L.new(sw.outputs[0], inst.inputs["Instance"])
    L.new(size.outputs[0], inst.inputs["Scale"]); L.new(rot.outputs[0], inst.inputs["Rotation"])
    join = N.new("GeometryNodeJoinGeometry")
    L.new(gi.outputs["Geometry"], join.inputs[0]); L.new(inst.outputs["Instances"], join.inputs[0])
    L.new(join.outputs[0], go.inputs["Geometry"])
    try:
        from .node_layout import arrange
        arrange(ng)
    except Exception:                                # noqa: BLE001 — layout is cosmetic
        pass


def _set(mod, ng, name, value) -> None:
    ident = next(k.identifier for k in ng.interface.items_tree
                 if k.item_type == "SOCKET" and k.in_out == "INPUT" and k.name == name)
    props = getattr(mod, "properties", None)        # Blender 5: inputs on mod.properties, no ID properties
    if props is not None:
        sock = getattr(props.inputs, ident)
        if isinstance(value, tuple) or sock.value != value:
            sock.value = value
    elif isinstance(value, tuple) or mod.get(ident) != value:
        mod[ident] = value


def _mask_nodes(obj, uid):
    from .overlays import _names
    nm = _names(uid)
    for m in obj.data.materials:
        if m is None or m.node_tree is None:
            continue
        nt = m.node_tree
        tex, mp, uv = nt.nodes.get(nm["tex"]), nt.nodes.get(nm["map"]), nt.nodes.get(nm["uv"])
        if tex is not None and tex.image is not None and mp is not None and uv is not None:
            return tex.image, getattr(uv, "uv_map", "") or getattr(uv, "attribute_name", ""), mp
    return None


def apply(obj, uid, s) -> bool:
    """Put or update the scatter modifier of overlay ``uid`` on a tile object."""
    if obj is None or obj.type != "MESH" or not obj.data.polygons:
        return False
    found = _mask_nodes(obj, uid)
    if found is None:
        return False
    img, uv_name, mp = found
    ng = group()
    name = MOD_PREFIX + uid
    mod = obj.modifiers.get(name)
    if mod is None:
        mod = obj.modifiers.new(name, "NODES")
        mod.node_group = ng
        mod.show_in_editmode = False
    loc, sc = mp.inputs["Location"].default_value, mp.inputs["Scale"].default_value
    _set(mod, ng, "Image", img)
    _set(mod, ng, "UV", uv_name)
    _set(mod, ng, "Offset", (loc[0], loc[1], 0.0))
    _set(mod, ng, "Scale", (sc[0], sc[1], 1.0))
    _set(mod, ng, "Color", (*s["color"], 1.0))
    _set(mod, ng, "Tolerance", s["tolerance"])
    _set(mod, ng, "Density", s["density"])
    _set(mod, ng, "Max Points", s["max"])
    _set(mod, ng, "Size", s["size"])
    _set(mod, ng, "Use Object", s["object"] is not None)
    _set(mod, ng, "Object", s["object"])
    _set(mod, ng, "Material", _tree_material())
    obj.update_tag()
    return True


def remove(obj, uid) -> None:
    mod = obj.modifiers.get(MOD_PREFIX + uid) if obj is not None else None
    if mod is not None:
        obj.modifiers.remove(mod)


def on_attach(obj, uid) -> None:
    """An overlay image reached a tile (overlays.apply_event)."""
    s = active().get(uid)
    if s is not None:
        apply(obj, uid, s)


def on_detach(obj, uid) -> None:
    if obj is not None and obj.modifiers.get(MOD_PREFIX + uid) is not None:
        remove(obj, uid)


def refresh(scene) -> int:
    """Scatter settings changed: update every loaded tile. Returns the number of tiles scattered."""
    global _ACTIVE
    _ACTIVE = _read(scene)
    n = 0
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not obj.get("overlay_ids"):
            continue
        ids = dict(obj["overlay_ids"])
        for mod in [m for m in obj.modifiers if m.name.startswith(MOD_PREFIX) and m.type == "NODES"]:
            if mod.name[len(MOD_PREFIX):] not in _ACTIVE:
                obj.modifiers.remove(mod)
        for uid, s in _ACTIVE.items():
            if uid in ids and apply(obj, uid, s):
                n += 1
    return n


def register():
    h = bpy.app.handlers
    if reset not in h.load_post:
        h.load_post.append(reset)


def unregister():
    h = bpy.app.handlers
    if reset in h.load_post:
        h.load_post.remove(reset)
