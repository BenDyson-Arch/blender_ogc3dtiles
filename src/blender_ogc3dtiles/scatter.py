"""Scatter objects where a raster overlay shows one colour: trees on the forest of a land-cover map, for instance.

An overlay with Scatter ticked is a mask with one or more classes (a colour, an object, a density). Every tile that
gets that overlay also gets one Geometry Nodes modifier per class, "Scatter <overlay uid> #<class index>", which
spreads points on the tile's faces, reads the overlay image at each point (through the overlay's own texture
coordinates, offset and scale, as the tile material does) and keeps only the points whose colour is within the
class's Tolerance of its colour. A cone, or the class's object, is instanced on each. The mask can be hidden
(Opacity 0) under an aerial image of another overlay: the modifiers read its image, not the material's mix.

It runs as tiles get their overlay images (overlays.apply_event), so tiles streamed later are scattered too, and a
finer image of the same overlay replaces the coarser one. With no overlay set to scatter, the only cost is one
empty-dict test per overlay image.
"""
from __future__ import annotations

import bpy

GROUP = "OGC3D Scatter"
TREE_MAT = "OGC3D Scatter tree"
MOD_PREFIX = "Scatter "

_ACTIVE: dict | None = None          # overlay uid -> {class index: settings}; None: not read from the scene yet


def _settings(c) -> dict:
    return {"color": tuple(c.color), "tolerance": float(c.tolerance), "density": float(c.density),
            "max": float(c.max_per_tile), "object": c.object, "size": float(c.size),
            "normal": getattr(c, "align", "UP") == "NORMAL"}


def mod_name(uid, index) -> str:
    return f"{MOD_PREFIX}{uid} #{index}"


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
                classes = {i: _settings(c) for i, c in enumerate(ov.scatter_classes) if c.enabled}
                if classes:
                    out[ov.uid] = classes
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


def _cone_material(color):
    """The default cones of a class: a darker shade of its colour (one material per colour)."""
    lin = tuple((0.45 * float(v)) ** 2.2 for v in color[:3])
    name = TREE_MAT + " " + "".join(f"{round(float(v) * 255):02x}" for v in color[:3])
    m = bpy.data.materials.get(name)
    if m is None:
        m = bpy.data.materials.new(name)
        m.diffuse_color = (*lin, 1.0)
        if hasattr(m, "use_nodes"):
            m.use_nodes = True       # Blender 4.x; always on in 5.x, gone in 6.0
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b is not None:
            b.inputs["Base Color"].default_value = (*lin, 1.0)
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
    if ng is not None and any(k.item_type == "SOCKET" and k.name == "Align to Normal" for k in ng.interface.items_tree):
        return ng
    if ng is not None:                               # made by an older version: rebuilt in place
        ng.interface.clear()
        ng.nodes.clear()
        _build(ng)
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
    _socket(ng, "Seed", "NodeSocketInt", 0)
    _socket(ng, "Align to Normal", "NodeSocketBool", False)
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
    L.new(gi.outputs["Seed"], pts.inputs["Seed"])          # the classes of one tile do not share their points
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
    # standing up: the scene's +Z, brought into the tile's own space (a tile object is rotated: glTF is Y-up and
    # each tile has its transform), or the face normal at the point when Align to Normal is ticked
    me = N.new("GeometryNodeSelfObject")
    oi = N.new("GeometryNodeObjectInfo"); oi.transform_space = "ORIGINAL"
    L.new(me.outputs[0], oi.inputs["Object"])
    inv = N.new("FunctionNodeInvertMatrix")
    L.new(oi.outputs["Transform"], inv.inputs[0])
    td = N.new("FunctionNodeTransformDirection"); td.inputs["Direction"].default_value = (0.0, 0.0, 1.0)
    L.new(inv.outputs[0], td.inputs["Transform"])
    up = N.new("GeometryNodeSwitch"); up.input_type = "VECTOR"
    L.new(gi.outputs["Align to Normal"], up.inputs["Switch"])
    L.new(td.outputs[0], up.inputs["False"]); L.new(pts.outputs["Normal"], up.inputs["True"])
    align = N.new("FunctionNodeAlignRotationToVector"); align.axis = "Z"
    L.new(rot.outputs[0], align.inputs["Rotation"]); L.new(up.outputs[0], align.inputs["Vector"])
    inst = N.new("GeometryNodeInstanceOnPoints")
    L.new(dele.outputs["Geometry"], inst.inputs["Points"]); L.new(sw.outputs[0], inst.inputs["Instance"])
    L.new(size.outputs[0], inst.inputs["Scale"]); L.new(align.outputs["Rotation"], inst.inputs["Rotation"])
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


def apply(obj, uid, index, s) -> bool:
    """Put or update the modifier of class ``index`` of overlay ``uid`` on a tile object."""
    if obj is None or obj.type != "MESH" or not obj.data.polygons:
        return False
    found = _mask_nodes(obj, uid)
    if found is None:
        return False
    img, uv_name, mp = found
    ng = group()
    name = mod_name(uid, index)
    mod = obj.modifiers.get(name)
    if mod is None:
        mod = obj.modifiers.new(name, "NODES")
        mod.node_group = ng
        mod.show_in_editmode = False
    from .overlays import mapping_values
    loc, sc = mapping_values(mp, obj, uid)          # (on the tile object in an overlay slot)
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
    _set(mod, ng, "Material", _cone_material(s["color"]))
    _set(mod, ng, "Seed", 7919 * index)
    _set(mod, ng, "Align to Normal", s.get("normal", False))
    obj.update_tag()
    return True


def _mods_of(obj, uid=None):
    pre = MOD_PREFIX if uid is None else f"{MOD_PREFIX}{uid} #"
    return [m for m in obj.modifiers if m.type == "NODES" and m.name.startswith(pre)]


def on_attach(obj, uid) -> None:
    """An overlay image reached a tile (overlays.apply_event)."""
    classes = active().get(uid)
    if classes:
        for i, s in classes.items():
            apply(obj, uid, i, s)


def on_detach(obj, uid) -> None:
    if obj is not None:
        for mod in _mods_of(obj, uid):
            obj.modifiers.remove(mod)


def refresh(scene) -> int:
    """Scatter settings changed: update every loaded tile. Returns the number of tiles scattered."""
    global _ACTIVE
    _ACTIVE = _read(scene)
    want = {mod_name(uid, i) for uid, classes in _ACTIVE.items() for i in classes}
    n = 0
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not obj.get("overlay_ids"):
            continue
        ids = dict(obj["overlay_ids"])
        for mod in _mods_of(obj):
            if mod.name not in want:
                obj.modifiers.remove(mod)
        done = False
        for uid, classes in _ACTIVE.items():
            if uid in ids:
                for i, s in classes.items():
                    done |= apply(obj, uid, i, s)
        n += done
    return n


# ── UI ────────────────────────────────────────────────────────────────────────
class OGC3D_UL_ScatterClasses(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        sw = row.row(align=True)
        sw.ui_units_x = 1.6
        sw.prop(item, "color", text="")
        row.prop(item, "name", text="", emboss=False)


def _active_overlay(context):
    props = context.scene.ogc3dtiles
    if not (0 <= props.active_tileset < len(props.tilesets)):
        return None
    it = props.tilesets[props.active_tileset]
    return it.overlays[it.active_overlay] if 0 <= it.active_overlay < len(it.overlays) else None


class OGC3D_OT_ScatterClassAdd(bpy.types.Operator):
    """Add a class to the selected overlay's scatter mask: another colour, with its own object and density"""
    bl_idname = "ogc3dtiles.scatter_class_add"
    bl_label = "Add Scatter Class"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    def execute(self, context):
        ov = _active_overlay(context)
        if ov is None:
            return {"CANCELLED"}
        c = ov.scatter_classes.add()
        c.name = f"Class {len(ov.scatter_classes)}"
        ov.active_scatter_class = len(ov.scatter_classes) - 1
        refresh(context.scene)
        return {"FINISHED"}


class OGC3D_OT_ScatterClassRemove(bpy.types.Operator):
    """Remove the selected scatter class (its objects leave every tile)"""
    bl_idname = "ogc3dtiles.scatter_class_remove"
    bl_label = "Remove Scatter Class"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    def execute(self, context):
        ov = _active_overlay(context)
        if ov is None or not (0 <= ov.active_scatter_class < len(ov.scatter_classes)):
            return {"CANCELLED"}
        ov.scatter_classes.remove(ov.active_scatter_class)
        ov.active_scatter_class = max(0, min(ov.active_scatter_class, len(ov.scatter_classes) - 1))
        refresh(context.scene)
        return {"FINISHED"}


def draw(layout, ov) -> None:
    """The scatter section of an overlay, folded by default, in the tileset's overlay box."""
    layout.separator(type="LINE")                    # a line: the scatter is apart from the overlay's own settings
    head, body = layout.panel("ogc3d_overlay_scatter", default_closed=True)
    head.prop(ov, "scatter", text="Scatter on colours (mask)")
    if body is None:
        return
    body.active = ov.scatter
    row = body.row()
    row.template_list("OGC3D_UL_ScatterClasses", "", ov, "scatter_classes", ov, "active_scatter_class", rows=2)
    col = row.column(align=True)
    col.operator("ogc3dtiles.scatter_class_add", icon="ADD", text="")
    col.operator("ogc3dtiles.scatter_class_remove", icon="REMOVE", text="")
    if not (0 <= ov.active_scatter_class < len(ov.scatter_classes)):
        return
    c = ov.scatter_classes[ov.active_scatter_class]
    col = body.column(align=True)
    r = col.row(align=True)
    r.prop(c, "color", text="")
    r.prop(c, "tolerance")
    r = col.row(align=True)
    r.prop(c, "density")
    r.prop(c, "max_per_tile", text="Max")
    r = col.row(align=True)
    r.prop(c, "object", text="")
    r.prop(c, "size")
    col.row(align=True).prop(c, "align", expand=True)
    from .tileset.props import effective_alpha
    if ov.scatter and effective_alpha(ov) <= 0.0:
        body.label(text="Mask hidden (Opacity 0): it still drives the scatter", icon="INFO")


_classes = (OGC3D_UL_ScatterClasses, OGC3D_OT_ScatterClassAdd, OGC3D_OT_ScatterClassRemove)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    h = bpy.app.handlers
    if reset not in h.load_post:
        h.load_post.append(reset)


def unregister():
    h = bpy.app.handlers
    if reset in h.load_post:
        h.load_post.remove(reset)
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
