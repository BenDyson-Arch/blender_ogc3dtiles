"""A water surface where an overlay marks water: OpenStreetMap water polygons as a GeoJSON overlay, a land-cover
map's water class, any raster whose alpha is 1 on water.

An overlay with Water ticked gets, in every tile material it reaches, the shared group "OGC3D Water" between the
material's surface and its output: the group mixes in a glossy water shader (waves as a bump, IOR 1.33) where the
overlay's own alpha is 1, whatever its Opacity. Edit the group to change the water of every tile at once.

Runs as tiles get their overlay images (overlays.apply_event), like scatter.py. With no overlay set to water, the
cost is one empty-dict test per overlay image.
"""
from __future__ import annotations

import bpy

GROUP = "OGC3D Water"
NODE_PREFIX = "OGC3D Water "

_ACTIVE: dict | None = None          # overlay uid -> True; None: not read from the scene yet


def _read(scene) -> dict:
    out = {}
    props = getattr(scene, "ogc3dtiles", None)
    for it in (props.tilesets if props is not None else ()):
        if getattr(it, "use_overlays", True):
            for ov in it.overlays:
                if ov.enabled and getattr(ov, "water", False) and ov.uid:
                    out[ov.uid] = True
    return out


def active(scene=None) -> dict:
    global _ACTIVE
    if _ACTIVE is None:
        _ACTIVE = _read(scene or bpy.context.scene)
    return _ACTIVE


def reset(*_args) -> None:
    global _ACTIVE
    _ACTIVE = None


reset._bpy_persistent = True


def group():
    ng = bpy.data.node_groups.get(GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(GROUP, "ShaderNodeTree")
    try:
        _build(ng)
    except Exception:
        bpy.data.node_groups.remove(ng)
        raise
    return ng


def _build(ng):
    ng.interface.new_socket("Shader", in_out="INPUT", socket_type="NodeSocketShader")
    m = ng.interface.new_socket("Mask", in_out="INPUT", socket_type="NodeSocketFloat")
    m.default_value = 0.0
    for name, default in (("Wave Scale", 0.08), ("Wave Height", 0.25)):
        s = ng.interface.new_socket(name, in_out="INPUT", socket_type="NodeSocketFloat")
        s.default_value = default
    c = ng.interface.new_socket("Water Colour", in_out="INPUT", socket_type="NodeSocketColor")
    c.default_value = (0.004, 0.03, 0.035, 1.0)
    ng.interface.new_socket("Shader", in_out="OUTPUT", socket_type="NodeSocketShader")
    N, L = ng.nodes, ng.links
    gi = N.new("NodeGroupInput"); go = N.new("NodeGroupOutput")
    # waves: noise on world position (metres), as a bump
    geo = N.new("ShaderNodeNewGeometry")
    sc = N.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
    L.new(geo.outputs["Position"], sc.inputs[0]); L.new(gi.outputs["Wave Scale"], sc.inputs["Scale"])
    noise = N.new("ShaderNodeTexNoise"); noise.inputs["Detail"].default_value = 6.0
    noise.inputs["Roughness"].default_value = 0.55
    L.new(sc.outputs[0], noise.inputs["Vector"])
    bump = N.new("ShaderNodeBump"); bump.inputs["Distance"].default_value = 0.2
    L.new(noise.outputs["Fac"], bump.inputs["Height"]); L.new(gi.outputs["Wave Height"], bump.inputs["Strength"])
    bsdf = N.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.03
    bsdf.inputs["IOR"].default_value = 1.33
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 1.0
    L.new(gi.outputs["Water Colour"], bsdf.inputs["Base Color"])
    L.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    # the mask, firm: a little blur at the shore from the raster's filtering, not a half-water fringe
    ramp = N.new("ShaderNodeMapRange")
    ramp.inputs["From Min"].default_value = 0.35; ramp.inputs["From Max"].default_value = 0.65
    L.new(gi.outputs["Mask"], ramp.inputs["Value"])
    mix = N.new("ShaderNodeMixShader")
    L.new(ramp.outputs["Result"], mix.inputs["Fac"])
    L.new(gi.outputs["Shader"], mix.inputs[1]); L.new(bsdf.outputs["BSDF"], mix.inputs[2])
    L.new(mix.outputs["Shader"], go.inputs["Shader"])
    try:
        from .node_layout import arrange
        arrange(ng)
    except Exception:                                # noqa: BLE001
        pass


def _output(nt):
    outs = [n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"]
    return next((n for n in outs if n.is_active_output), outs[0] if outs else None)


def apply_material(mat, uid) -> bool:
    """Insert the water group of overlay ``uid`` in a tile material (once)."""
    from .overlays import _names
    if mat is None or mat.node_tree is None:
        return False
    nt = mat.node_tree
    name = NODE_PREFIX + uid
    if nt.nodes.get(name) is not None:
        return True
    tex = nt.nodes.get(_names(uid)["tex"])
    out = _output(nt)
    if tex is None or out is None or not out.inputs["Surface"].is_linked:
        return False
    src = out.inputs["Surface"].links[0].from_socket
    g = nt.nodes.new("ShaderNodeGroup")
    g.node_tree = group()
    g.name = g.label = name
    g.location = (out.location.x - 200, out.location.y - 200)
    nt.links.new(src, g.inputs["Shader"])
    nt.links.new(tex.outputs["Alpha"], g.inputs["Mask"])
    nt.links.new(g.outputs["Shader"], out.inputs["Surface"])
    return True


def remove_material(mat, uid) -> None:
    nt = mat.node_tree if mat is not None else None
    g = nt.nodes.get(NODE_PREFIX + uid) if nt is not None else None
    if g is None:
        return
    src = g.inputs["Shader"].links[0].from_socket if g.inputs["Shader"].is_linked else None
    dst = [lk.to_socket for lk in g.outputs["Shader"].links]
    nt.nodes.remove(g)
    if src is not None:
        for s in dst:
            nt.links.new(src, s)


def on_attach(obj, uid) -> None:
    if active().get(uid):
        for m in obj.data.materials:
            apply_material(m, uid)


def refresh(scene) -> int:
    """Water ticked or unticked: every loaded tile follows."""
    global _ACTIVE
    _ACTIVE = _read(scene)
    n = 0
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not obj.get("overlay_ids"):
            continue
        ids = dict(obj["overlay_ids"])
        for m in obj.data.materials:
            if m is None or m.node_tree is None:
                continue
            for node in [nd for nd in m.node_tree.nodes if nd.name.startswith(NODE_PREFIX)]:
                if node.name[len(NODE_PREFIX):] not in _ACTIVE:
                    remove_material(m, node.name[len(NODE_PREFIX):])
            for uid in _ACTIVE:
                if uid in ids:
                    n += apply_material(m, uid)
    return n


def register():
    h = bpy.app.handlers
    if reset not in h.load_post:
        h.load_post.append(reset)


def unregister():
    h = bpy.app.handlers
    if reset in h.load_post:
        h.load_post.remove(reset)
