"""
materials.py — "Relight" node group for photogrammetry tiles.

Photogrammetry textures carry the capture lighting. This module builds ONE
shared, user-editable node group ("OGC3D Relight") that derives roughness,
a gold/metal mask and a shadow lift from the albedo, and swaps every tile
material's Principled BSDF for it (the Image Texture node stays).

Everything tunable lives in Value nodes inside the group (named, so the
sidebar can show them as sliders); because the group is shared, editing it
once — in the panel or in the Shader Editor — changes every tile.
"""
from __future__ import annotations

import colorsys

import bpy
from bpy.types import Operator

from .node_writes import put, signature
from .tileset.feature_meta import FEATURE_ID_ATTR, MAX_CLASSES, REGISTRY, attribute_name

FEATURE_COLUMN = "feature id"           # in the Property list: one colour per feature, no column of its own
LEVEL_PROP = "ogc3d_level"              # on a tile object: its depth below the root (Color tiles by > Tile)
ERROR_PROP = "ogc3d_error"              # ... and log2 of its geometric error in metres
TILE_VALUE_PROPS = {"LEVEL": LEVEL_PROP, "ERROR": ERROR_PROP}
HUE_PROP = "ogc3d_hue"                  # on a tile object: the hue of its tileset (Color tiles by > Tileset)
RANDOM_SOURCES = ("OBJECT", "TILESET")

GROUP_NAME = "OGC3D Relight"
TUNABLES = (
    # (node name, default, min, max, description)
    ("Albedo Strength", 1.0, -1.0, 2.0, "1 = photo albedo, 0 = pure clay (the 'Clay Color' RGB node "
                                        "in the group). Above 1 pushes the photo away from the "
                                        "clay, below 0 gives its negative around the clay"),
    ("Shadow Lift", 1.3, 0.0, 3.0, "Gamma on the albedo: >1 lifts baked shadows, <1 deepens them"),
    ("Saturation", 1.1, -1.0, 2.0, "Albedo saturation: 0 = grey, 1 = as shot, above 1 = stronger, "
                                   "below 0 = complementary colours"),
    ("Baked Light", 0.5, 0.0, 1.0, "0 = fully lit Principled BSDF, 1 = unlit albedo. Photogrammetry "
                                  "already carries its lighting; higher values also hide "
                                  "shading seams between tiles"),
    ("Roughness Dark", 0.95, 0.0, 1.0, "Roughness for dark albedo"),
    ("Roughness Bright", 0.55, 0.0, 1.0, "Roughness for bright albedo"),
    ("Gold Hue", 0.11, 0.0, 1.0, "Hue centre of the metal mask (0.11 ≈ gold)"),
    ("Gold Range", 0.06, 0.005, 0.5, "Hue half-width of the metal mask"),
    ("Gold Min Saturation", 0.25, 0.0, 1.0, "Below this saturation nothing counts as gold"),
    ("Gold Metallic", 0.9, 0.0, 1.0, "Metallic applied inside the mask"),
    ("Gold Roughness", 0.25, 0.0, 1.0, "Roughness inside the mask"),
    ("Gold Boost", 0.35, 0.0, 2.0, "Extra brightness inside the mask"),
    ("Specular", 0.3, 0.0, 1.0, "Specular IOR level outside the mask"),
    ("X-ray", 0.0, 0.0, 1.0, "See-through: faces turned to the viewer fade out, grazing ones "
                             "stay, so walls and outlines read through each other"),
    ("X-ray Falloff", 2.0, 0.1, 8.0, "How fast a face fades as it turns to the viewer"),
)
HIDDEN_TUNABLES = (("Gold Enable", 0.0),)     # driven by scene props, not sliders

# ── viewport clipping region → shader ────────────────────────────────────────
# EEVEE (Material Preview / Rendered) ignores Blender's clipping region
# (Alt+B); Solid honours it.  With "Clip to viewport region" on, the region's
# planes are copied into this shared group every tick and every tile
# material mixes to a Transparent BSDF where any plane says "outside".
CLIP_GROUP = "OGC3D Clip"
CLIP_ENABLE = "Clip Enable"
CLIP_MIX = "OGC3D Clip Mix"
CLIP_TRANSPARENT = "OGC3D Clip Transparent"
CLIP_PLANES = 6                                # RegionView3D.clip_planes
_last_clip = [None]
GROUP_VERSION_NODE = "X-ray"                  # presence marks an up-to-date group


def _value_node(ng, name, default):
    n = ng.nodes.new("ShaderNodeValue")
    n.name = n.label = name
    n.outputs[0].default_value = default
    return n


def ensure_relight_group():
    ng = bpy.data.node_groups.get(GROUP_NAME)
    if ng is not None:
        if ng.nodes.get(GROUP_VERSION_NODE) is not None:
            return ng
        # older group from a previous version: rebuild the nodes in place.
        # The interface sockets are kept (removing them would drop the links
        # of every material using the group → black tiles).
        kept = {n.name: tuple(n.outputs[0].default_value) if n.bl_idname == "ShaderNodeRGB"
                else n.outputs[0].default_value
                for n in ng.nodes if n.bl_idname in ("ShaderNodeValue", "ShaderNodeRGB")}
        for n in list(ng.nodes):
            ng.nodes.remove(n)
    else:
        kept = {}
        ng = bpy.data.node_groups.new(GROUP_NAME, "ShaderNodeTree")
    _build_relight_group(ng)
    for name, value in kept.items():        # the user's tuning survives the rebuild
        n = ng.nodes.get(name)
        if n is not None:
            n.outputs[0].default_value = value
    return ng


def _build_relight_group(ng):
    iface = ng.interface
    have = {it.name for it in iface.items_tree if getattr(it, "item_type", "") == "SOCKET"}
    if "Albedo" not in have:
        iface.new_socket("Albedo", in_out="INPUT", socket_type="NodeSocketColor")
    if "Alpha" not in have:
        iface.new_socket("Alpha", in_out="INPUT", socket_type="NodeSocketFloat").default_value = 1.0
    if "BSDF" not in have:
        iface.new_socket("BSDF", in_out="OUTPUT", socket_type="NodeSocketShader")
    nodes, links = ng.nodes, ng.links
    n_in = nodes.new("NodeGroupInput")
    n_out = nodes.new("NodeGroupOutput")
    n_in.location = (-1400, 0)
    n_out.location = (900, 0)

    vals = {}
    for i, (name, default, *_rest) in enumerate(TUNABLES + HIDDEN_TUNABLES):
        v = _value_node(ng, name, default)
        v.location = (-1400, -250 - 110 * i)
        vals[name] = v

    # albedo → gamma (shadow lift) → saturation
    gamma = nodes.new("ShaderNodeGamma")
    gamma.location = (-1100, 100)
    links.new(n_in.outputs["Albedo"], gamma.inputs["Color"])
    links.new(vals["Shadow Lift"].outputs[0], gamma.inputs["Gamma"])
    grey = nodes.new("ShaderNodeRGBToBW")
    links.new(gamma.outputs["Color"], grey.inputs["Color"])
    hsv = nodes.new("ShaderNodeMix")
    hsv.data_type = "RGBA"
    hsv.blend_type = "MIX"
    hsv.clamp_factor = False
    hsv.clamp_result = True
    hsv.label = "saturation"
    links.new(vals["Saturation"].outputs[0], hsv.inputs["Factor"])
    links.new(grey.outputs["Val"], hsv.inputs[6])               # A: luminance
    links.new(gamma.outputs["Color"], hsv.inputs[7])            # B: colour
    sat_out = hsv.outputs[2]

    # albedo ↔ clay
    clay = nodes.new("ShaderNodeRGB")
    clay.name = clay.label = "Clay Color"
    clay.location = (-900, 350)
    clay.outputs[0].default_value = (0.55, 0.52, 0.48, 1.0)
    albedo_mix = nodes.new("ShaderNodeMix")
    albedo_mix.data_type = "RGBA"
    albedo_mix.blend_type = "MIX"
    albedo_mix.label = "albedo strength"
    albedo_mix.clamp_factor = False
    albedo_mix.clamp_result = True
    albedo_mix.location = (-750, 200)
    links.new(vals["Albedo Strength"].outputs[0], albedo_mix.inputs["Factor"])
    links.new(clay.outputs[0], albedo_mix.inputs[6])           # A: clay
    links.new(sat_out, albedo_mix.inputs[7])                   # B: processed albedo
    hsv_out = albedo_mix.outputs[2]

    # luminance → roughness ramp
    bw = nodes.new("ShaderNodeRGBToBW")
    bw.location = (-700, -100)
    links.new(hsv_out, bw.inputs["Color"])
    rough = nodes.new("ShaderNodeMapRange")
    rough.location = (-450, -100)
    rough.label = "Roughness from luminance"
    rough.inputs["From Min"].default_value = 0.0
    rough.inputs["From Max"].default_value = 1.0
    links.new(bw.outputs["Val"], rough.inputs["Value"])
    links.new(vals["Roughness Dark"].outputs[0], rough.inputs["To Min"])
    links.new(vals["Roughness Bright"].outputs[0], rough.inputs["To Max"])

    # gold mask from hue / saturation
    sep = nodes.new("ShaderNodeSeparateColor")
    sep.mode = "HSV"
    sep.location = (-700, -350)
    links.new(sat_out, sep.inputs["Color"])
    hue_d = nodes.new("ShaderNodeMath")
    hue_d.operation = "SUBTRACT"
    hue_d.location = (-500, -350)
    links.new(sep.outputs["Red"], hue_d.inputs[0])
    links.new(vals["Gold Hue"].outputs[0], hue_d.inputs[1])
    hue_abs = nodes.new("ShaderNodeMath")
    hue_abs.operation = "ABSOLUTE"
    hue_abs.location = (-350, -350)
    links.new(hue_d.outputs[0], hue_abs.inputs[0])
    hue_mask = nodes.new("ShaderNodeMapRange")
    hue_mask.location = (-200, -350)
    hue_mask.label = "hue → mask"
    hue_mask.inputs["To Min"].default_value = 1.0
    hue_mask.inputs["To Max"].default_value = 0.0
    hue_mask.inputs["From Min"].default_value = 0.0
    links.new(hue_abs.outputs[0], hue_mask.inputs["Value"])
    links.new(vals["Gold Range"].outputs[0], hue_mask.inputs["From Max"])
    sat_mask = nodes.new("ShaderNodeMath")
    sat_mask.operation = "GREATER_THAN"
    sat_mask.location = (-350, -550)
    links.new(sep.outputs["Green"], sat_mask.inputs[0])
    links.new(vals["Gold Min Saturation"].outputs[0], sat_mask.inputs[1])
    mask0 = nodes.new("ShaderNodeMath")
    mask0.operation = "MULTIPLY"
    mask0.label = "gold mask"
    mask0.location = (0, -400)
    links.new(hue_mask.outputs["Result"], mask0.inputs[0])
    links.new(sat_mask.outputs[0], mask0.inputs[1])
    mask = nodes.new("ShaderNodeMath")          # × Gold Enable (0/1 from the panel toggle)
    mask.operation = "MULTIPLY"
    mask.label = "gold mask (enabled)"
    mask.location = (100, -500)
    links.new(mask0.outputs[0], mask.inputs[0])
    links.new(vals["Gold Enable"].outputs[0], mask.inputs[1])

    # metallic / roughness / specular / colour from the mask
    metallic = nodes.new("ShaderNodeMath")
    metallic.operation = "MULTIPLY"
    metallic.location = (200, -300)
    links.new(mask.outputs[0], metallic.inputs[0])
    links.new(vals["Gold Metallic"].outputs[0], metallic.inputs[1])
    rough_mix = nodes.new("ShaderNodeMix")
    rough_mix.data_type = "FLOAT"
    rough_mix.location = (200, -100)
    links.new(mask.outputs[0], rough_mix.inputs["Factor"])
    links.new(rough.outputs["Result"], rough_mix.inputs[2])      # A (float)
    links.new(vals["Gold Roughness"].outputs[0], rough_mix.inputs[3])  # B (float)
    boost = nodes.new("ShaderNodeMath")
    boost.operation = "MULTIPLY_ADD"
    boost.location = (200, -500)
    links.new(mask.outputs[0], boost.inputs[0])
    links.new(vals["Gold Boost"].outputs[0], boost.inputs[1])
    boost.inputs[2].default_value = 1.0
    color = nodes.new("ShaderNodeMix")
    color.data_type = "RGBA"
    color.blend_type = "MULTIPLY"
    color.location = (400, 100)
    color.inputs["Factor"].default_value = 1.0
    links.new(hsv_out, color.inputs[6])                         # A (color)
    links.new(boost.outputs[0], color.inputs[7])                 # B (color from float)

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (650, 0)
    links.new(color.outputs[2], bsdf.inputs["Base Color"])
    links.new(rough_mix.outputs[0], bsdf.inputs["Roughness"])
    links.new(metallic.outputs[0], bsdf.inputs["Metallic"])
    if "Specular IOR Level" in bsdf.inputs:
        links.new(vals["Specular"].outputs[0], bsdf.inputs["Specular IOR Level"])
    links.new(n_in.outputs["Alpha"], bsdf.inputs["Alpha"])
    # baked-light mix: unlit albedo (emission) vs the lit BSDF
    emis = nodes.new("ShaderNodeEmission")
    emis.location = (650, -350)
    links.new(color.outputs[2], emis.inputs["Color"])
    emis.inputs["Strength"].default_value = 1.0
    transp = nodes.new("ShaderNodeBsdfTransparent")
    transp.location = (650, -500)
    emis_a = nodes.new("ShaderNodeMixShader")     # alpha for the unlit branch
    emis_a.location = (850, -400)
    links.new(n_in.outputs["Alpha"], emis_a.inputs["Fac"])
    links.new(transp.outputs[0], emis_a.inputs[1])
    links.new(emis.outputs[0], emis_a.inputs[2])
    mixsh = nodes.new("ShaderNodeMixShader")
    mixsh.location = (1050, 0)
    links.new(vals["Baked Light"].outputs[0], mixsh.inputs["Fac"])
    links.new(bsdf.outputs["BSDF"], mixsh.inputs[1])
    links.new(emis_a.outputs[0], mixsh.inputs[2])
    # X-ray: transparent where the face looks at the viewer
    facing = nodes.new("ShaderNodeLayerWeight")
    facing.inputs["Blend"].default_value = 0.5
    fade = nodes.new("ShaderNodeMath")              # facing 0 (front) .. 1 (grazing)
    fade.operation = "POWER"
    fade.use_clamp = True
    links.new(facing.outputs["Facing"], fade.inputs[0])
    links.new(vals["X-ray Falloff"].outputs[0], fade.inputs[1])
    seen = nodes.new("ShaderNodeMix")               # 1 without X-ray, the fade with it
    seen.data_type = "FLOAT"
    seen.label = "x-ray opacity"
    links.new(vals["X-ray"].outputs[0], seen.inputs["Factor"])
    seen.inputs[2].default_value = 1.0
    links.new(fade.outputs[0], seen.inputs[3])
    xray_t = nodes.new("ShaderNodeBsdfTransparent")
    xray = nodes.new("ShaderNodeMixShader")
    xray.label = "x-ray"
    links.new(seen.outputs[0], xray.inputs["Fac"])
    links.new(xray_t.outputs[0], xray.inputs[1])
    links.new(mixsh.outputs[0], xray.inputs[2])
    mixsh = xray
    n_out.location = (1250, 0)
    links.new(mixsh.outputs[0], n_out.inputs["BSDF"])
    from .node_layout import arrange
    arrange(ng)
    return ng


def set_gold_enabled(enabled: bool) -> None:
    ng = bpy.data.node_groups.get(GROUP_NAME)
    node = ng.nodes.get("Gold Enable") if ng else None
    if node is not None:
        node.outputs[0].default_value = 1.0 if enabled else 0.0


def ensure_clip_group():
    ng = bpy.data.node_groups.get(CLIP_GROUP)
    if ng is None:
        ng = bpy.data.node_groups.new(CLIP_GROUP, "ShaderNodeTree")
        ng.interface.new_socket("Clip", in_out="OUTPUT", socket_type="NodeSocketFloat")
        _build_clip_group(ng)
    return ng


def _build_clip_group(ng):
    """Clip = Enable × (min_i(N_i · P + D_i) < 0), P = world position.
    Blender's convention: a point is inside the region when N·P + D >= 0 for
    every plane; unused planes are (0,0,0) / D = 1 so they never clip."""
    nodes, links = ng.nodes, ng.links
    nodes.clear()
    out = nodes.new("NodeGroupOutput")
    out.location = (900, 0)
    geo = nodes.new("ShaderNodeNewGeometry")
    geo.location = (-600, 0)
    enable = _value_node(ng, CLIP_ENABLE, 0.0)
    enable.location = (500, -200)
    prev = None
    for i in range(CLIP_PLANES):
        dot = nodes.new("ShaderNodeVectorMath")
        dot.operation = "DOT_PRODUCT"
        dot.name = dot.label = f"Plane {i}"
        dot.location = (-350, 200 - 150 * i)
        dot.inputs[1].default_value = (0.0, 0.0, 0.0)
        links.new(geo.outputs["Position"], dot.inputs[0])
        d = _value_node(ng, f"Plane {i} D", 1.0)
        d.location = (-350, 130 - 150 * i)
        add = nodes.new("ShaderNodeMath")
        add.operation = "ADD"
        add.location = (-150, 200 - 150 * i)
        links.new(dot.outputs["Value"], add.inputs[0])
        links.new(d.outputs[0], add.inputs[1])
        if prev is None:
            prev = add
        else:
            mn = nodes.new("ShaderNodeMath")
            mn.operation = "MINIMUM"
            mn.location = (50 + 60 * i, 200 - 150 * i)
            links.new(prev.outputs[0], mn.inputs[0])
            links.new(add.outputs[0], mn.inputs[1])
            prev = mn
    lt = nodes.new("ShaderNodeMath")
    lt.operation = "LESS_THAN"
    lt.location = (500, 0)
    lt.inputs[1].default_value = 0.0
    links.new(prev.outputs[0], lt.inputs[0])
    mul = nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    mul.location = (700, 0)
    links.new(lt.outputs[0], mul.inputs[0])
    links.new(enable.outputs[0], mul.inputs[1])
    links.new(mul.outputs[0], out.inputs[0])
    from .node_layout import arrange
    arrange(ng)


def surface_target(nt, include_poly=True, behind_xray=True):
    """Socket a material's final shader should feed: the polygon clip mix,
    else the viewport-region clip mix, else the Material Output surface.
    The X-ray group sits in front of that socket: a shader goes behind it (its Shader input)."""
    tgt = None
    if include_poly:
        from .overlays import POLY_MIX
        mix = nt.nodes.get(POLY_MIX)
        if mix is not None:
            tgt = mix.inputs[1]
    if tgt is None:
        mix = nt.nodes.get(CLIP_MIX)
        if mix is not None:
            tgt = mix.inputs[1]
    if tgt is None:
        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
        tgt = out.inputs["Surface"] if out is not None else None
    if behind_xray:                  # and behind the back-face colour: a shader swapped in goes under both
        from .xray import NODE
        for name in (NODE, BACKFACE_GROUP):
            if tgt is not None and tgt.links:
                front = tgt.links[0].from_node
                if front.name == name and "Shader" in front.inputs:
                    tgt = front.inputs["Shader"]
    return tgt


def apply_clip(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    if nt.nodes.get(CLIP_MIX) is not None:
        return False
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out is None or not out.inputs["Surface"].links:
        return False
    src = out.inputs["Surface"].links[0].from_socket
    grp = nt.nodes.new("ShaderNodeGroup")
    grp.node_tree = ensure_clip_group()
    grp.name = grp.label = CLIP_GROUP
    grp.location = (out.location.x - 400, out.location.y - 250)
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    tr.name = tr.label = CLIP_TRANSPARENT
    tr.location = (out.location.x - 400, out.location.y - 400)
    mix = nt.nodes.new("ShaderNodeMixShader")
    mix.name = mix.label = CLIP_MIX
    mix.location = (out.location.x - 180, out.location.y)
    out.location.x += 60
    nt.links.new(grp.outputs[0], mix.inputs["Fac"])
    nt.links.new(src, mix.inputs[1])
    nt.links.new(tr.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    return True


def remove_clip(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    mix = nt.nodes.get(CLIP_MIX)
    if mix is None:
        return False
    src = mix.inputs[1].links[0].from_socket if mix.inputs[1].links else None
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    for name in (CLIP_MIX, CLIP_TRANSPARENT, CLIP_GROUP):
        n = nt.nodes.get(name)
        if n is not None:
            nt.nodes.remove(n)
    if src is not None and out is not None:
        nt.links.new(src, out.inputs["Surface"])
    return True


BACKFACE_ORIGINAL = "ogc3d_backface"       # material custom prop: imported culling flag


BACKFACE_GROUP = "OGC3D Backface"          # shared group: back faces painted with one colour (COLOR)


def set_backface_mode(mode: str) -> int:
    """DOUBLE / SINGLE force the culling flag on every tile material (EEVEE
    and Cycles); MATERIAL restores what the tile declared; COLOR is DOUBLE with
    the back faces painted by the shared group."""
    if mode == "COLOR":
        for sc in bpy.data.scenes:
            p = getattr(sc, "ogc3dtiles", None)
            if p is not None:
                write_backface_color(p)
                break
    n = 0
    for m in tile_materials():
        apply_backface(m, mode)
        n += 1
    return n


def write_backface_color(props) -> None:
    """The colour as scene properties read by the group: a new colour touches no node tree. Its
    transparency (1 - alpha) is kept, so a scene without the properties shows opaque back faces."""
    from . import shader_params as sp
    c = tuple(props.backface_color)
    sp.write({"Backface Color": c[:3], "Backface Clear": 1.0 - c[3]})


def ensure_backface_group():
    ng = bpy.data.node_groups.get(BACKFACE_GROUP)
    if ng is not None:
        return ng
    from . import shader_params as sp
    ng = bpy.data.node_groups.new(BACKFACE_GROUP, "ShaderNodeTree")
    ng.interface.new_socket("Shader", in_out="INPUT", socket_type="NodeSocketShader")
    ng.interface.new_socket("Shader", in_out="OUTPUT", socket_type="NodeSocketShader")
    nodes, links = ng.nodes, ng.links
    gin, gout = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    geo = nodes.new("ShaderNodeNewGeometry")
    em = nodes.new("ShaderNodeEmission")
    em.name = em.label = "Back Face"
    links.new(sp.socket(ng, "Backface Color", vector=True), em.inputs["Color"])
    tr = nodes.new("ShaderNodeBsdfTransparent")
    see = nodes.new("ShaderNodeMixShader")
    see.name = see.label = "Back Face Alpha"
    links.new(sp.socket(ng, "Backface Clear"), see.inputs["Fac"])
    links.new(em.outputs[0], see.inputs[1])
    links.new(tr.outputs[0], see.inputs[2])
    mix = nodes.new("ShaderNodeMixShader")
    mix.name = mix.label = "Front or Back"
    links.new(geo.outputs["Backfacing"], mix.inputs["Fac"])
    links.new(gin.outputs[0], mix.inputs[1])
    links.new(see.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], gout.inputs[0])
    from .node_layout import arrange
    arrange(ng)
    return ng


def _set_backface_node(mat, on: bool) -> bool:
    """The group in front of the tile's own shader (behind the clip mixes and X-ray), or out again."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    node = nt.nodes.get(BACKFACE_GROUP)
    if on:
        if node is not None:
            return False
        tgt = surface_target(nt)
        if tgt is None or not tgt.links:
            return False
        src = tgt.links[0].from_socket
        if src.node.name == BACKFACE_GROUP:
            return False
        node = nt.nodes.new("ShaderNodeGroup")
        node.node_tree = ensure_backface_group()
        node.name = node.label = BACKFACE_GROUP
        node.location = (src.node.location.x + 200, src.node.location.y - 300)
        nt.links.new(src, node.inputs[0])
        nt.links.new(node.outputs[0], tgt)
        return True
    if node is None:
        return False
    src = node.inputs[0].links[0].from_socket if node.inputs[0].links else None
    dst = [lk.to_socket for lk in node.outputs[0].links]
    nt.nodes.remove(node)
    if src is not None:
        for d in dst:
            nt.links.new(src, d)
    return True


def apply_backface(mat, mode: str) -> None:
    if mat is None:
        return
    if BACKFACE_ORIGINAL not in mat:
        mat[BACKFACE_ORIGINAL] = int(mat.use_backface_culling)
    if mat.name != "OGC3D X-ray":
        _set_backface_node(mat, mode == "COLOR")
    if mode in ("DOUBLE", "COLOR"):
        cull = False
    elif mode == "SINGLE":
        cull = True
    else:
        cull = bool(mat[BACKFACE_ORIGINAL])
    if mat.use_backface_culling != cull:             # each write has Blender make the material's shader again
        mat.use_backface_culling = cull
    if hasattr(mat, "use_backface_culling_shadow") and mat.use_backface_culling_shadow != cull:
        mat.use_backface_culling_shadow = cull


def set_clip_materials(enabled: bool) -> int:
    """Apply / remove the clip mix on every tile material; returns the count."""
    n = 0
    for m in tile_materials():
        n += bool(apply_clip(m) if enabled else remove_clip(m))
    if enabled:
        update_clip_planes(force=True)
    return n


def update_clip_planes(force=False):
    """Copy the first 3D viewport's clipping region (Alt+B) into the group:
    Clip Enable follows ``use_clip_planes``, so Alt+B toggles the effect."""
    ng = bpy.data.node_groups.get(CLIP_GROUP)
    if ng is None:
        return
    from .camera import find_view3d
    r3d, _ = find_view3d()
    if r3d is None:
        return
    on = bool(r3d.use_clip_planes)
    planes = [tuple(p) for p in r3d.clip_planes] if on else []
    key = (on, tuple(round(v, 4) for p in planes for v in p))
    if key == _last_clip[0] and not force:
        return
    _last_clip[0] = key
    # (each value only when it differs: a node write goes through every node tree of the file, see node_writes)
    en = ng.nodes.get(CLIP_ENABLE)
    if en is not None:
        put(en.outputs[0], "default_value", 1.0 if on else 0.0)
    for i in range(CLIP_PLANES):
        dot, d = ng.nodes.get(f"Plane {i}"), ng.nodes.get(f"Plane {i} D")
        if dot is None or d is None:
            continue
        p = planes[i] if i < len(planes) else (0.0, 0.0, 0.0, 1.0)
        if any(abs(v) > 1e-12 for v in p[:3]) and all(v == v for v in p):   # used, no NaN
            put(dot.inputs[1], "default_value", p[:3])
            put(d.outputs[0], "default_value", p[3])
        else:
            put(dot.inputs[1], "default_value", (0.0, 0.0, 0.0))
            put(d.outputs[0], "default_value", 1.0)


def _albedo_socket(mat):
    """Find the colour source of a material: Image Texture colour output, or a
    plain RGB from the Principled base colour."""
    nt = mat.node_tree
    for n in nt.nodes:
        if n.type == "TEX_IMAGE" and n.image is not None and not n.name.startswith("OGC3D Tile Map"):
            return n.outputs["Color"], (n.outputs["Alpha"] if n.image.alpha_mode != "NONE" else None)
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is not None:                # point clouds: the colour lookup linked to the surface (or to the light)
        for name in ("Base Color", "Emission Color"):
            if bsdf.inputs[name].links:
                return bsdf.inputs[name].links[0].from_socket, None
    rgb = nt.nodes.new("ShaderNodeRGB")
    rgb.location = (-600, 300)
    if bsdf is not None:
        rgb.outputs[0].default_value = bsdf.inputs["Base Color"].default_value
    return rgb.outputs[0], None


def apply_relight(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    if any(n.type == "GROUP" and n.node_tree and n.node_tree.name == GROUP_NAME for n in nt.nodes):
        return False
    recolor = remove_metadata(mat)       # goes back on the new colour input below
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out is None:
        return False
    albedo, alpha = _albedo_socket(mat)
    for n in [n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"]:
        n.mute = True
        n.location.y -= 400
    grp = nt.nodes.new("ShaderNodeGroup")
    grp.node_tree = ensure_relight_group()
    grp.name = grp.label = GROUP_NAME
    grp.location = (out.location.x - 300, out.location.y)
    nt.links.new(albedo, grp.inputs["Albedo"])
    if alpha is not None:
        nt.links.new(alpha, grp.inputs["Alpha"])
    nt.links.new(grp.outputs["BSDF"], surface_target(nt))
    if recolor:
        apply_metadata(mat)
    return True


def set_relight(enabled: bool) -> int:
    """The Relight group on, or off, every tile material."""
    if enabled:
        ensure_relight_group()
    return sum(1 for m in list(tile_materials()) if (apply_relight(m) if enabled else remove_relight(m)))


def reset_relight_group():
    """Default nodes again, in place: materials keep pointing at the group."""
    ng = bpy.data.node_groups.get(GROUP_NAME)
    if ng is None:
        return ensure_relight_group()
    for n in list(ng.nodes):
        ng.nodes.remove(n)
    _build_relight_group(ng)
    return ng


def reset_metadata_group(scene):
    """Default nodes and ramp again. The group's sockets are rebuilt, so the tile
    materials are taken off it first and put back."""
    props = scene.ogc3dtiles
    was = props.meta_color
    if was:
        props.meta_color = False
    ng = bpy.data.node_groups.get(META_GROUP)
    if ng is not None:
        ng.nodes.clear()
        ng.interface.clear()
    update_metadata_group(scene)
    if was:
        props.meta_color = True


def remove_relight(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    grp = next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree
                and n.node_tree.name == GROUP_NAME), None)
    if grp is None:
        return False
    recolor = remove_metadata(mat)
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    nt.nodes.remove(grp)
    if bsdf is not None:
        bsdf.mute = False
        bsdf.hide = False
        bsdf.location.y += 400
        tgt = surface_target(nt)
        if tgt is not None:
            nt.links.new(bsdf.outputs["BSDF"], tgt)
    if recolor:
        apply_metadata(mat)
    return True


SHADELESS = "ogc3d_shadeless"           # on a material the Shadeless setting changed
_BASE = "ogc3d_base"


def set_shadeless(mat, on: bool) -> bool:
    """A tile material without the shared shader nodes: its colour as light (Emission, the lamps do nothing), or
    back to a surface colour. Materials that were unlit already (glTF KHR_materials_unlit) are left alone, and
    turning the setting off only restores what it changed."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    if any(n.type == "GROUP" and n.node_tree and n.node_tree.name == GROUP_NAME for n in nt.nodes):
        return False
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED" and not n.mute), None)
    if bsdf is None or "Emission Color" not in bsdf.inputs:
        return False
    em, base, strength = bsdf.inputs["Emission Color"], bsdf.inputs["Base Color"], bsdf.inputs["Emission Strength"]
    if on:
        if mat.get(SHADELESS) or (em.links and strength.default_value > 0.0):
            return False
        if base.links:
            src = base.links[0].from_socket
            nt.links.remove(base.links[0])
            nt.links.new(src, em)
        else:
            mat[_BASE] = list(base.default_value)
            em.default_value = base.default_value
        base.default_value = (0.0, 0.0, 0.0, 1.0)
        strength.default_value = 1.0
        mat[SHADELESS] = True
        return True
    if not mat.get(SHADELESS):
        return False
    if em.links:
        src = em.links[0].from_socket
        nt.links.remove(em.links[0])
        nt.links.new(src, base)
    elif _BASE in mat:
        base.default_value = mat[_BASE]
    if _BASE in mat:
        del mat[_BASE]
    strength.default_value = 0.0
    del mat[SHADELESS]
    return True


def apply_shadeless(scene) -> int:
    """The Shadeless setting on every tile material. With the shared shader nodes it is their Baked Light at 1
    (the value it had comes back when the setting is turned off)."""
    props = scene.ogc3dtiles
    on = bool(props.shadeless)
    ng = bpy.data.node_groups.get(GROUP_NAME)
    node = ng.nodes.get("Baked Light") if ng is not None else None
    if node is not None:
        v = node.outputs[0]
        if on and not ng.get(SHADELESS):
            ng[SHADELESS] = float(v.default_value)
            v.default_value = 1.0
        elif not on and ng.get(SHADELESS) is not None:
            v.default_value = float(ng[SHADELESS])
            del ng[SHADELESS]
    return sum(1 for m in list(tile_materials()) if set_shadeless(m, on))


def _is_tile_object(o) -> bool:
    """Direct-mesh tiles carry ``tile_url`` themselves; glTF-imported tiles are
    meshes parented under an Empty holder that carries it."""
    p = o
    for _ in range(4):
        if p is None:
            return False
        if "tile_url" in p:
            return True
        p = p.parent
    return False


def tile_materials():
    seen = set()
    for o in bpy.data.objects:
        if o.type == "MESH" and o.data is not None and _is_tile_object(o):
            for m in o.data.materials:
                if m is not None and m.name not in seen:
                    seen.add(m.name)
                    yield m


# ── feature metadata → colors ────────────────────────────────────────────────
# One shared group reads the chosen meta_<column> attribute. Text columns are
# integer class codes that index a palette image: editing a color or meeting a
# new class only rewrites pixels, no shader is recompiled. Number columns go
# through a Color Ramp between the column's min and max.
META_GROUP = "OGC3D Metadata"
META_NODE = "OGC3D Metadata Color"
META_PALETTE = "OGC3D Metadata Palette"
META_OPACITY = "OGC3D Metadata Opacity"
_PALETTE_SIZE = MAX_CLASSES + 1          # pixel 0 is transparent: no class
_meta_seen = [-1]


# usual LiDAR viewer colors of the LAS classes, by class number
_LAS_COLORS = {
    1: (0.6, 0.6, 0.6), 2: (0.55, 0.4, 0.25), 3: (0.6, 0.85, 0.4), 4: (0.3, 0.7, 0.3),
    5: (0.1, 0.45, 0.15), 6: (0.85, 0.3, 0.25), 7: (0.9, 0.1, 0.9), 9: (0.2, 0.45, 0.9),
    10: (0.35, 0.3, 0.45), 11: (0.3, 0.3, 0.3), 17: (0.9, 0.75, 0.3), 18: (0.9, 0.1, 0.9),
}


def _class_color(code, column=""):
    """Distinct default colors: the golden angle around the hue circle. LAS point
    classes get the colors LiDAR viewers use (``code`` is the class number + 1)."""
    from .tileset.feature_meta import LAS_COLUMN
    if column == LAS_COLUMN and code - 1 in _LAS_COLORS:
        return _LAS_COLORS[code - 1]
    return tuple(colorsys.hsv_to_rgb((code * 0.61803398875) % 1.0, 0.75, 0.9))


def _palette_image():
    img = bpy.data.images.get(META_PALETTE)
    if img is None:
        img = bpy.data.images.new(META_PALETTE, _PALETTE_SIZE, 1, alpha=True, float_buffer=True)
        img.colorspace_settings.name = "Non-Color"
        img.use_fake_user = True
    return img


def _opacity_image():
    img = bpy.data.images.get(META_OPACITY)
    if img is None:
        img = bpy.data.images.new(META_OPACITY, _PALETTE_SIZE, 1, alpha=True, float_buffer=True)
        img.colorspace_settings.name = "Non-Color"
        img.use_fake_user = True
    return img


def write_palette(scene, force: bool = False):
    """Class colors and opacities of the active column into their images. ``force``: also when they hold
    these values already (a file just opened)."""
    props = scene.ogc3dtiles
    px = [0.0] * (_PALETTE_SIZE * 4)
    opacity = [1.0] * (_PALETTE_SIZE * 4)
    for item in props.meta_classes:
        if item.column == props.meta_column and 0 < item.code < _PALETTE_SIZE:
            px[item.code * 4:item.code * 4 + 4] = (*item.color, 1.0)
            opacity[item.code * 4:item.code * 4 + 3] = (item.alpha if getattr(item, "shown", True) else 0.0,) * 3
    # Only when the classes changed: update_metadata_group calls this each time the workers find something,
    # a number's range widened by a tile among them, and each image written is tagged, encoded and packed
    # again. What an image holds is kept on it (PALETTE_SIG), so a file opened or an undo is no trap.
    for img, values in ((_palette_image(), px), (_opacity_image(), opacity)):
        sig = signature(values)
        if not force and img.get(PALETTE_SIG) == sig and img.packed_file is not None:
            continue
        img.pixels.foreach_set(values)
        img.update()
        img.pack()
        img[PALETTE_SIG] = sig
    from . import phases
    phases.apply_year(scene)


PALETTE_SIG = "ogc3d_palette_sig"   # on a palette image: what write_palette last wrote into it


# node name -> place on the canvas, left to right: inputs, the class palette on
# top, the number ramp below, then the mix with the tile's own color
_META_LAYOUT = {
    "Group Input": (-1400, 300), "Column": (-1400, 100), "Is Number": (-1400, -200),
    "Min": (-1400, -320), "Max": (-1400, -440), "Strength": (-1400, -560),
    "Column Value": (-1150, 200),
    "Math.001": (-900, 420), "Math": (-700, 420), "Combine XYZ": (-500, 420),
    "Palette": (-300, 480), "Opacity": (-300, 800),
    "Not Number": (-300, 980), "Is Class": (-50, 900), "Class Opacity": (150, 800),
    "Alpha Out": (450, 600),
    "Map Range": (-700, 100), "Ramp": (-450, 120),
    "Math.003": (-900, -320), "Math.002": (-700, -320),
    "Mix": (50, 300), "Mix.001": (50, -150), "Math.004": (250, -150),
    "Mix.002": (450, 250), "Group Output": (650, 250),
    "Use Elevation": (-1400, -700), "Elevation Offset": (-1400, -820), "Use Object": (-1400, -940),
    "Geometry": (-1400, -1080), "Elevation Axis": (-1400, -1320), "Elevation XYZ": (-1200, -1080),
    "Elevation": (-1000, -1000),
    "Use Tileset": (-1400, -1480), "Use Feature": (-1400, -1600), "Tileset Hue": (-1150, -1480),
    "Feature": (-1150, -1700), "Feature Spread": (-950, -1700), "Feature Hue": (-750, -1700),
    "Hue Tileset": (-900, -1400), "Hue Feature": (-650, -1400),
    "Number Value": (-1100, 100), "Elevation Has": (-500, -320),
    "Use Tile Value": (-1400, -560), "Tile Value": (-1400, -380), "Number Tile": (-900, 100),
    "Tile Has": (-300, -320),
    "Object Info": (-1400, -1200), "Object Color": (-450, -1400), "Object Pick": (250, 300), "Object Has": (250, -320),
}


def _layout_metadata_group(ng, only_if_stacked=False):
    if only_if_stacked and any(n.location.x or n.location.y for n in ng.nodes):
        return                               # laid out already, or by hand
    for name, xy in _META_LAYOUT.items():
        node = ng.nodes.get(name)
        if node is not None:
            node.location = xy


def ensure_metadata_group():
    ng = bpy.data.node_groups.get(META_GROUP)
    if ng is not None and "Texel" in ng.interface.items_tree and "Alpha" in ng.interface.items_tree \
            and ng.nodes.get("Tile Value") is not None:
        return ng
    stops = None
    if ng is None:
        ng = bpy.data.node_groups.new(META_GROUP, "ShaderNodeTree")
    elif "Texel" not in ng.interface.items_tree:
        ng.nodes.clear()     # a file from before texture metadata: same group, current nodes
        ng.interface.clear()
    else:                    # from before class opacity, or elevation: the sockets in use stay, with their links
        old = ng.nodes.get("Ramp")
        if old is not None:
            stops = [(e.position, tuple(e.color)) for e in old.color_ramp.elements]
        ng.nodes.clear()
    have = {(it.name, it.in_out) for it in ng.interface.items_tree
            if getattr(it, "item_type", "") == "SOCKET"}
    for name, in_out, kind in (("Color", "INPUT", "NodeSocketColor"), ("Texel", "INPUT", "NodeSocketFloat"),
                               ("Alpha", "INPUT", "NodeSocketFloat"), ("Color", "OUTPUT", "NodeSocketColor"),
                               ("Alpha", "OUTPUT", "NodeSocketFloat")):
        if (name, in_out) not in have:
            socket = ng.interface.new_socket(name, in_out=in_out, socket_type=kind)
            if name == "Alpha" and in_out == "INPUT":
                socket.default_value = 1.0
    nodes, links = ng.nodes, ng.links
    gin, gout = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    attr = nodes.new("ShaderNodeAttribute")
    attr.name = "Column"
    attr.attribute_type = "GEOMETRY"
    # a tile has its column as an attribute or in a texture, the other one reads 0
    column = nodes.new("ShaderNodeMath")
    column.name = "Column Value"
    links.new(attr.outputs["Fac"], column.inputs[0])
    links.new(gin.outputs["Texel"], column.inputs[1])
    strength = _value_node(ng, "Strength", 1.0)
    numeric = _value_node(ng, "Is Number", 0.0)
    lo, hi = _value_node(ng, "Min", 0.0), _value_node(ng, "Max", 1.0)

    # classes: code -> centre of its palette pixel
    u = nodes.new("ShaderNodeMath")
    u.operation = "DIVIDE"
    u.inputs[1].default_value = float(_PALETTE_SIZE)
    shift = nodes.new("ShaderNodeMath")
    shift.inputs[1].default_value = 0.5
    links.new(column.outputs[0], shift.inputs[0])
    links.new(shift.outputs[0], u.inputs[0])
    uv = nodes.new("ShaderNodeCombineXYZ")
    uv.inputs[1].default_value = 0.5
    links.new(u.outputs[0], uv.inputs[0])
    tex = nodes.new("ShaderNodeTexImage")
    tex.name = "Palette"
    tex.image = _palette_image()
    tex.interpolation = "Closest"
    tex.extension = "EXTEND"
    links.new(uv.outputs[0], tex.inputs["Vector"])

    # elevation: the shading point's height in the scene plus the origin's, so a height above the ellipsoid
    use_elev, elev_off = _value_node(ng, "Use Elevation", 0.0), _value_node(ng, "Elevation Offset", 0.0)
    use_obj = _value_node(ng, "Use Object", 0.0)
    geom = nodes.new("ShaderNodeNewGeometry")
    geom.name = "Geometry"
    axis = nodes.new("ShaderNodeCombineXYZ")           # the Globe's up, over its scale: see update_elevation_frame
    axis.name = "Elevation Axis"
    axis.inputs[2].default_value = 1.0
    xyz = nodes.new("ShaderNodeVectorMath")
    xyz.name = "Elevation XYZ"
    xyz.operation = "DOT_PRODUCT"
    links.new(geom.outputs["Position"], xyz.inputs[0])
    links.new(axis.outputs[0], xyz.inputs[1])
    elev = nodes.new("ShaderNodeMath")
    elev.name = "Elevation"
    links.new(xyz.outputs["Value"], elev.inputs[0])
    links.new(elev_off.outputs[0], elev.inputs[1])
    number = nodes.new("ShaderNodeMix")
    number.name = "Number Value"
    number.data_type = "FLOAT"
    links.new(use_elev.outputs[0], number.inputs[0])
    links.new(column.outputs[0], number.inputs[2])
    links.new(elev.outputs[0], number.inputs[3])
    # ... or a number written on each tile object: its level, its geometric error
    use_tile = _value_node(ng, "Use Tile Value", 0.0)
    tile_value = nodes.new("ShaderNodeAttribute")
    tile_value.name = "Tile Value"
    tile_value.attribute_type = "OBJECT"
    tile_value.attribute_name = LEVEL_PROP
    number_tile = nodes.new("ShaderNodeMix")
    number_tile.name = "Number Tile"
    number_tile.data_type = "FLOAT"
    links.new(use_tile.outputs[0], number_tile.inputs[0])
    links.new(number.outputs[0], number_tile.inputs[2])
    links.new(tile_value.outputs["Fac"], number_tile.inputs[3])
    number = number_tile

    # numbers: min..max -> ramp, no data (0 below the range) stays uncolored
    span = nodes.new("ShaderNodeMapRange")
    links.new(number.outputs[0], span.inputs["Value"])
    links.new(lo.outputs[0], span.inputs["From Min"])
    links.new(hi.outputs[0], span.inputs["From Max"])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.name = "Ramp"
    els = ramp.color_ramp.elements
    els[0].color = (0.05, 0.03, 0.4, 1.0)
    els[1].color = (0.98, 0.9, 0.15, 1.0)
    els.new(0.5).color = (0.1, 0.6, 0.5, 1.0)
    if stops:                                   # the ramp as the user left it
        while len(els) > 1:
            els.remove(els[-1])
        els[0].position, els[0].color = stops[0]
        for position, color in stops[1:]:
            els.new(position).color = color
    links.new(span.outputs[0], ramp.inputs["Fac"])
    above = nodes.new("ShaderNodeMath")
    above.operation = "GREATER_THAN"
    links.new(number.outputs[0], above.inputs[0])
    low = nodes.new("ShaderNodeMath")
    low.operation = "SUBTRACT"
    low.inputs[1].default_value = 1e-3
    links.new(lo.outputs[0], low.inputs[0])
    links.new(low.outputs[0], above.inputs[1])

    pick = nodes.new("ShaderNodeMix")
    pick.data_type = "RGBA"
    links.new(numeric.outputs[0], pick.inputs[0])
    links.new(tex.outputs["Color"], pick.inputs[6])
    links.new(ramp.outputs["Color"], pick.inputs[7])
    has = nodes.new("ShaderNodeMix")
    has.data_type = "FLOAT"
    links.new(numeric.outputs[0], has.inputs[0])
    links.new(tex.outputs["Alpha"], has.inputs[2])
    elev_has = nodes.new("ShaderNodeMath")              # an elevation is always data, below the range too
    elev_has.name = "Elevation Has"
    elev_has.operation = "MAXIMUM"
    links.new(above.outputs[0], elev_has.inputs[0])
    links.new(use_elev.outputs[0], elev_has.inputs[1])
    tile_has = nodes.new("ShaderNodeMath")
    tile_has.name = "Tile Has"
    tile_has.operation = "MAXIMUM"
    links.new(elev_has.outputs[0], tile_has.inputs[0])
    links.new(use_tile.outputs[0], tile_has.inputs[1])
    links.new(tile_has.outputs[0], has.inputs[3])
    # object: one colour per tile object, from Blender's per-object random number
    info = nodes.new("ShaderNodeObjectInfo")
    info.name = "Object Info"
    # ... or one per tileset (a hue written on each tile object), or one per feature of a tile
    use_set, use_feat = _value_node(ng, "Use Tileset", 0.0), _value_node(ng, "Use Feature", 0.0)
    set_hue = nodes.new("ShaderNodeAttribute")
    set_hue.name = "Tileset Hue"
    set_hue.attribute_type = "OBJECT"
    set_hue.attribute_name = HUE_PROP
    feat = nodes.new("ShaderNodeAttribute")
    feat.name = "Feature"
    feat.attribute_type = "GEOMETRY"
    feat.attribute_name = FEATURE_ID_ATTR
    feat_mul = nodes.new("ShaderNodeMath")
    feat_mul.name = "Feature Spread"
    feat_mul.operation = "MULTIPLY_ADD"                 # golden ratio steps: neighbours in the table differ
    feat_mul.inputs[1].default_value = 0.6180339887
    links.new(feat.outputs["Fac"], feat_mul.inputs[0])
    links.new(info.outputs["Random"], feat_mul.inputs[2])
    feat_hue = nodes.new("ShaderNodeMath")
    feat_hue.name = "Feature Hue"
    feat_hue.operation = "FRACT"
    links.new(feat_mul.outputs[0], feat_hue.inputs[0])
    hue1 = nodes.new("ShaderNodeMix")
    hue1.name = "Hue Tileset"
    hue1.data_type = "FLOAT"
    links.new(use_set.outputs[0], hue1.inputs[0])
    links.new(info.outputs["Random"], hue1.inputs[2])
    links.new(set_hue.outputs["Fac"], hue1.inputs[3])
    hue2 = nodes.new("ShaderNodeMix")
    hue2.name = "Hue Feature"
    hue2.data_type = "FLOAT"
    links.new(use_feat.outputs[0], hue2.inputs[0])
    links.new(hue1.outputs[0], hue2.inputs[2])
    links.new(feat_hue.outputs[0], hue2.inputs[3])
    obj_col = nodes.new("ShaderNodeCombineColor")
    obj_col.name = "Object Color"
    obj_col.mode = "HSV"
    links.new(hue2.outputs[0], obj_col.inputs[0])
    obj_col.inputs[1].default_value, obj_col.inputs[2].default_value = 0.85, 0.9
    obj_pick = nodes.new("ShaderNodeMix")
    obj_pick.name = "Object Pick"
    obj_pick.data_type = "RGBA"
    links.new(use_obj.outputs[0], obj_pick.inputs[0])
    links.new(pick.outputs[2], obj_pick.inputs[6])
    links.new(obj_col.outputs[0], obj_pick.inputs[7])
    obj_has = nodes.new("ShaderNodeMath")
    obj_has.name = "Object Has"
    obj_has.operation = "MAXIMUM"
    links.new(has.outputs[0], obj_has.inputs[0])
    links.new(use_obj.outputs[0], obj_has.inputs[1])
    fac = nodes.new("ShaderNodeMath")
    fac.operation = "MULTIPLY"
    links.new(strength.outputs[0], fac.inputs[0])
    links.new(obj_has.outputs[0], fac.inputs[1])
    out = nodes.new("ShaderNodeMix")
    out.data_type = "RGBA"
    links.new(fac.outputs[0], out.inputs[0])
    links.new(gin.outputs[0], out.inputs[6])
    links.new(obj_pick.outputs[2], out.inputs[7])
    links.new(out.outputs[2], gout.inputs[0])

    # class opacity: only where the column is a class and the cell has one
    opac = nodes.new("ShaderNodeTexImage")
    opac.name = "Opacity"
    opac.image = _opacity_image()
    opac.interpolation = "Closest"
    opac.extension = "EXTEND"
    links.new(uv.outputs[0], opac.inputs["Vector"])
    not_number = nodes.new("ShaderNodeMath")
    not_number.name = "Not Number"
    not_number.operation = "SUBTRACT"
    not_number.inputs[0].default_value = 1.0
    links.new(numeric.outputs[0], not_number.inputs[1])
    is_class = nodes.new("ShaderNodeMath")
    is_class.name = "Is Class"
    is_class.operation = "MULTIPLY"
    links.new(tex.outputs["Alpha"], is_class.inputs[0])
    links.new(not_number.outputs[0], is_class.inputs[1])
    shown = nodes.new("ShaderNodeMix")
    shown.name = "Class Opacity"
    shown.data_type = "FLOAT"
    links.new(is_class.outputs[0], shown.inputs[0])
    shown.inputs[2].default_value = 1.0
    links.new(opac.outputs["Color"], shown.inputs[3])
    alpha = nodes.new("ShaderNodeMath")
    alpha.name = "Alpha Out"
    alpha.operation = "MULTIPLY"
    links.new(gin.outputs["Alpha"], alpha.inputs[0])
    links.new(shown.outputs[0], alpha.inputs[1])
    links.new(alpha.outputs[0], gout.inputs["Alpha"])
    _layout_metadata_group(ng)
    return ng


def update_metadata_group(scene):
    """Point the shared group at the active column."""
    props = scene.ogc3dtiles
    ng = ensure_metadata_group()
    by_feature = props.meta_source == "COLUMN" and props.meta_column == FEATURE_COLUMN
    col = REGISTRY.get(props.meta_column) if props.meta_column and not by_feature else None
    attr = attribute_name(props.meta_column) if props.meta_column and not by_feature else ""
    nodes = ng.nodes
    if nodes["Column"].attribute_name != attr:
        nodes["Column"].attribute_name = attr
    # Each value only when it differs (node_writes): with Read metadata on this runs for every tile that
    # brings a new class or widens a number's range, and it wrote a dozen values that had not changed, each
    # write going through every node tree of the file and tagging every material that uses the group

    def value(name, v):
        put(nodes[name].outputs[0], "default_value", v)

    value("Strength", props.meta_strength)
    source = props.meta_source
    tile_prop = TILE_VALUE_PROPS.get(props.meta_tile_by) if source == "OBJECT" else None
    random_hue = (source in RANDOM_SOURCES and tile_prop is None) or by_feature
    value("Use Elevation", 1.0 if source == "ELEVATION" else 0.0)
    value("Use Tile Value", 1.0 if tile_prop else 0.0)
    if tile_prop and nodes["Tile Value"].attribute_name != tile_prop:
        nodes["Tile Value"].attribute_name = tile_prop
    value("Use Object", 1.0 if random_hue else 0.0)
    value("Use Tileset", 1.0 if source == "TILESET" else 0.0)
    value("Use Feature", 1.0 if by_feature else 0.0)
    update_elevation_frame(scene, force=True)
    if source == "ELEVATION":
        value("Is Number", 1.0)
        lo, hi = (props.meta_range_min, props.meta_range_max) if props.meta_range_custom else elevation_range(scene)
        value("Min", lo)
        value("Max", max(hi, lo + 1e-6))
        return
    if tile_prop:
        value("Is Number", 1.0)
        lo, hi = ((props.meta_range_min, props.meta_range_max) if props.meta_range_custom
                  else tile_value_range(scene, rescan=True))
        value("Min", lo)
        value("Max", max(hi, lo + 1e-6))
        return
    if random_hue:
        value("Is Number", 1.0)                      # no class palette, no class opacity
        return
    is_number = col is not None and col.kind == "number"
    value("Is Number", 1.0 if is_number else 0.0)
    if is_number and col.hi >= col.lo:
        lo, hi = (props.meta_range_min, props.meta_range_max) if props.meta_range_custom else (col.lo, col.hi)
        value("Min", lo)
        value("Max", max(hi, lo + 1e-6))
    write_palette(scene)


_elevation = {"lo": None, "hi": None, "frame": None}


def _globe_inverse():
    """World to the Globe's own space, where a metre is a metre and +Z is up at the origin. Identity without
    a Globe (Globe Navigation never started)."""
    from mathutils import Matrix
    g = next((o for o in bpy.data.objects if o.get("ogc3dtiles_globe")), None)
    if g is None:
        return Matrix.Identity(4)
    try:
        return g.matrix_world.inverted()
    except ValueError:
        return Matrix.Identity(4)


def update_elevation_frame(scene, force=False) -> None:
    """The group reads a height as dot(position, axis) + offset. With a Globe scaled, turned or moved by Globe
    Navigation, axis and offset are the Z row of its inverse, so the heights stay true metres above the
    ellipsoid at any world scale. Called on every streaming tick: it writes only when the Globe moved."""
    props = scene.ogc3dtiles
    ng = bpy.data.node_groups.get(META_GROUP)
    if ng is None or ng.nodes.get("Elevation Axis") is None:
        return
    if not force and not (props.meta_color and props.meta_source == "ELEVATION"):
        return
    row = _globe_inverse()[2]
    frame = tuple(round(v, 9) for v in row) + (props.origin_height if props.origin_valid else 0.0,)
    if frame == _elevation["frame"] and not force:
        return
    _elevation["frame"] = frame
    axis = ng.nodes["Elevation Axis"]
    for i in range(3):
        put(axis.inputs[i], "default_value", row[i])
    put(ng.nodes["Elevation Offset"].outputs[0], "default_value", row[3] + frame[4])


def _object_heights(o):
    from mathutils import Vector
    mw = _globe_inverse() @ o.matrix_world
    return [(mw @ Vector(c)).z for c in o.bound_box]


def _tileset_parent(o):
    """The Empty a tile hangs under: its dataset's in an aggregate, else its tileset's root."""
    p = o.parent
    for _ in range(4):
        if p is None or "ogc3dtiles_dataset" in p or p.get("ogc3dtiles_root"):
            return p
        p = p.parent
    return p


_tile_range = {"prop": None, "lo": None, "hi": None}


def tile_value_range(scene, values=None, rescan=False):
    """(min, max) of the per-tile number Color tiles by > Tile shows (level, or log2 of the geometric error)
    over the loaded tiles. ``values``: those of a tile just built, which only widen the range."""
    prop = TILE_VALUE_PROPS.get(scene.ogc3dtiles.meta_tile_by)
    if prop is None:
        return 0.0, 1.0
    if rescan or _tile_range["prop"] != prop:
        _tile_range.update(prop=prop, lo=None, hi=None)
        values = [o[prop] for o in scene.objects if prop in o]
    for v in values or ():
        _tile_range["lo"] = v if _tile_range["lo"] is None else min(v, _tile_range["lo"])
        _tile_range["hi"] = v if _tile_range["hi"] is None else max(v, _tile_range["hi"])
    if _tile_range["lo"] is None:
        return 0.0, 1.0
    return _tile_range["lo"], _tile_range["hi"]


def new_tile_values(scene, level, error) -> None:
    """A tile just built: the automatic range of Tile > Level or Error follows it."""
    props = scene.ogc3dtiles
    if props.meta_source != "OBJECT" or props.meta_range_custom or not props.meta_color:
        return
    v = {"LEVEL": level, "ERROR": error}.get(props.meta_tile_by)
    if v is None:
        return
    before = (_tile_range["lo"], _tile_range["hi"])
    lo, hi = tile_value_range(scene, [v])
    if before != (_tile_range["lo"], _tile_range["hi"]):
        ng = bpy.data.node_groups.get(META_GROUP)
        if ng is not None and ng.nodes.get("Min") is not None:    # (the end that moved, not both)
            put(ng.nodes["Min"].outputs[0], "default_value", lo)
            put(ng.nodes["Max"].outputs[0], "default_value", max(hi, lo + 1e-6))


def set_tileset_hues(objs) -> None:
    """Write on each tile object the hue of its tileset, which Color tiles by > Tileset reads. A tileset's hue is
    kept on its Empty: golden-ratio steps in the order they were first coloured, so few tilesets differ well."""
    hues = {}
    for o in objs:
        p = _tileset_parent(o)
        name = p.name if p is not None else ""
        if name not in hues:
            if p is None:
                hues[name] = 0.0
            else:
                if HUE_PROP not in p:
                    taken = sum(1 for e in bpy.data.objects if e.type == "EMPTY" and HUE_PROP in e)
                    p[HUE_PROP] = (0.58 + taken * 0.6180339887) % 1.0
                hues[name] = p[HUE_PROP]
        if o.get(HUE_PROP) != hues[name]:
            o[HUE_PROP] = hues[name]
            o.update_tag()                  # a custom property alone does not redraw the viewport


def new_tiles_color(scene, objs) -> None:
    """Tiles just built, for the sources that need no metadata."""
    source = scene.ogc3dtiles.meta_source
    if source == "ELEVATION":
        new_tiles_elevation(scene, objs)
    elif source == "TILESET":
        set_tileset_hues(objs)


def elevation_range(scene, objs=None, rescan=False):
    """(min, max) height of the loaded tiles, as the group's Elevation reads it: scene Z plus the origin's
    height. ``objs``: tiles just built, which only widen the range. Without tiles: 0 to 100 m around the origin."""
    props = scene.ogc3dtiles
    off = props.origin_height if props.origin_valid else 0.0
    if rescan or (objs is None and _elevation["lo"] is None):
        _elevation["lo"] = _elevation["hi"] = None
        objs = [o for o in scene.objects if o.type in {"MESH", "POINTCLOUD"} and _is_tile_object(o)
                and not o.get("tile_bbox")]
    zs = [z for o in (objs or ()) if getattr(o, "bound_box", None) for z in _object_heights(o)]
    if zs:
        lo, hi = min(zs), max(zs)
        _elevation["lo"] = lo if _elevation["lo"] is None else min(lo, _elevation["lo"])
        _elevation["hi"] = hi if _elevation["hi"] is None else max(hi, _elevation["hi"])
    if _elevation["lo"] is None:
        return off, off + 100.0
    return _elevation["lo"] + off, _elevation["hi"] + off


def new_tiles_elevation(scene, objs) -> None:
    """Tiles just built: the automatic elevation range follows them."""
    props = scene.ogc3dtiles
    if props.meta_source != "ELEVATION" or props.meta_range_custom:
        return
    before = (_elevation["lo"], _elevation["hi"])
    lo, hi = elevation_range(scene, objs)
    if before != (_elevation["lo"], _elevation["hi"]):
        ng = bpy.data.node_groups.get(META_GROUP)
        if ng is not None and ng.nodes.get("Min") is not None:    # (the end that moved, not both)
            put(ng.nodes["Min"].outputs[0], "default_value", lo)
            put(ng.nodes["Max"].outputs[0], "default_value", max(hi, lo + 1e-6))


def sync_metadata(scene, force=False):
    """Mirror what the workers found into the panel. Costs nothing until a new
    column, class or range shows up."""
    if not force and REGISTRY.version == _meta_seen[0]:
        return False
    _meta_seen[0] = REGISTRY.version
    props = scene.ogc3dtiles
    columns = REGISTRY.columns()
    known = {c.name for c in props.meta_columns if c.name != FEATURE_COLUMN}
    wanted = {c[0] for c in columns}
    if known != wanted:
        props.meta_columns.clear()
        for name, kind, *_rest in columns:
            item = props.meta_columns.add()
            item.name, item.kind = name, kind
    ranges = {name: (lo, hi) for name, kind, lo, hi, _n in columns if kind == "number"}
    for item in props.meta_columns:              # kept in the file, see restore_metadata
        lo, hi = ranges.get(item.name, (0.0, -1.0))
        if hi >= lo and (item.lo != lo or item.hi != hi):
            item.lo, item.hi = lo, hi
    have = {(c.column, c.code) for c in props.meta_classes}
    for name, kind, *_rest in columns:
        if kind != "class":
            continue
        for text, code in REGISTRY.classes(name):
            if (name, code) not in have:
                item = props.meta_classes.add()
                item.name, item.column, item.code = text, name, code
                item["color"] = _class_color(code, name)
    if columns and FEATURE_COLUMN not in props.meta_columns:      # after the real ones: never the default
        item = props.meta_columns.add()
        item.name, item.kind = FEATURE_COLUMN, "number"
    if props.meta_column not in wanted and props.meta_column != FEATURE_COLUMN and columns:
        props["meta_column"] = REGISTRY.best_column()
        from .io import refresh_feature_attributes
        refresh_feature_attributes(scene)
    update_metadata_group(scene)
    return True


def restore_metadata(scene):
    """A reopened .blend: the registry the workers fill is empty, while the panel's
    columns, classes and the node group are in the file. Without the registry the
    panel hides the legend and ramp, and the next edit treats every column as
    classes. Rebuild it from what the file kept."""
    props = scene.ogc3dtiles
    REGISTRY.clear()                           # columns of the file opened before
    _meta_seen[0] = REGISTRY.version
    if not props.meta_columns:
        return False
    group = bpy.data.node_groups.get(META_GROUP)
    columns = []
    for item in props.meta_columns:
        if item.name == FEATURE_COLUMN:
            continue
        lo, hi = item.lo, item.hi
        if item.kind == "number" and hi < lo and item.name == props.meta_column                 and group is not None and not props.meta_range_custom:
            try:                       # files saved before the range was stored
                lo = group.nodes["Min"].outputs[0].default_value
                hi = group.nodes["Max"].outputs[0].default_value
            except KeyError:
                pass
        columns.append((item.name, item.kind, lo, hi))
    REGISTRY.restore(columns, [(c.column, c.name, c.code) for c in props.meta_classes])
    _meta_seen[0] = REGISTRY.version           # nothing new to mirror into the panel
    return True


def metadata_columns(props):
    """Columns the tiles keep as attributes."""
    if props.meta_all_columns:
        return [c.name for c in props.meta_columns if c.name != FEATURE_COLUMN]
    return [props.meta_column] if props.meta_column and props.meta_column != FEATURE_COLUMN else []


VOXEL_VOLUME_MAT = "OGC3D Voxel Volume"


def voxel_volume_material(scene):
    """Shared by all voxel Volumes: the metadata group sets the color, from the
    meta_<column> grid, so the panel's column and palette apply as on meshes."""
    mat = bpy.data.materials.get(VOXEL_VOLUME_MAT)
    if mat is None:
        mat = bpy.data.materials.new(VOXEL_VOLUME_MAT)
        if hasattr(mat, "use_nodes"):
            mat.use_nodes = True       # Blender 4.x; always on in 5.x, gone in 6.0
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        vol = nt.nodes.new("ShaderNodeVolumePrincipled")
        vol.name = "Volume"
        vol.inputs["Density Attribute"].default_value = "density"
        # self-lit: thick parts reach the class color, scattering would wash it to white.
        # Emission is per metre, not scaled by density: the same density makes it level off
        vol.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
        opacity = nt.nodes.new("ShaderNodeValue")
        opacity.name = "Opacity"
        nt.links.new(opacity.outputs[0], vol.inputs["Density"])
        amount = nt.nodes.new("ShaderNodeAttribute")
        amount.attribute_name = "density"
        emission = nt.nodes.new("ShaderNodeMath")
        emission.operation = "MULTIPLY"
        nt.links.new(amount.outputs["Fac"], emission.inputs[0])
        nt.links.new(opacity.outputs[0], emission.inputs[1])
        nt.links.new(emission.outputs[0], vol.inputs["Emission Strength"])
        colors = nt.nodes.new("ShaderNodeAttribute")
        colors.attribute_name = "color"
        group = nt.nodes.new("ShaderNodeGroup")
        group.node_tree = ensure_metadata_group()
        nt.links.new(colors.outputs["Color"], group.inputs[0])
        nt.links.new(group.outputs[0], vol.inputs["Emission Color"])
        nt.links.new(vol.outputs[0], out.inputs["Volume"])
    update_voxel_volume_material(scene)
    return mat


def update_voxel_volume_material(scene):
    mat = bpy.data.materials.get(VOXEL_VOLUME_MAT)
    if mat is not None:
        mat.node_tree.nodes["Opacity"].outputs[0].default_value = scene.ogc3dtiles.voxel_opacity


def _color_target(mat):
    """Input a tile's color ends in: the Relight group's, else the Principled's."""
    nt = mat.node_tree
    grp = next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree
                and n.node_tree.name == GROUP_NAME), None)
    if grp is not None:
        return grp.inputs["Albedo"]
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED" and not n.mute), None)
    return bsdf.inputs["Base Color"] if bsdf is not None else None


def _emission_target(mat):
    """Input of an unlit point material's own color, which would show under the
    metadata colors."""
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED" and not n.mute), None)
    if bsdf is None or "Emission Color" not in bsdf.inputs:
        return None
    socket = bsdf.inputs["Emission Color"]
    return socket if socket.links else None


TEXEL_NODE = "OGC3D Metadata Texel"


def _alpha_target(mat):
    """Alpha input next to ``_color_target``."""
    nt = mat.node_tree
    grp = next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree
                and n.node_tree.name == GROUP_NAME), None)
    if grp is not None:
        return grp.inputs["Alpha"]
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED" and not n.mute), None)
    return bsdf.inputs["Alpha"] if bsdf is not None else None


def _link_metadata_alpha(nt, node, target) -> bool:
    """Class opacity: the node multiplies the alpha that reached ``target``."""
    if target is None or "Alpha" not in node.outputs or node.outputs["Alpha"].links:
        return False
    if target.links:
        nt.links.new(target.links[0].from_socket, node.inputs["Alpha"])
    else:
        node.inputs["Alpha"].default_value = target.default_value
    nt.links.new(node.outputs["Alpha"], target)
    return True


def _insert_metadata_node(nt, name, target):
    node = nt.nodes.new("ShaderNodeGroup")
    node.node_tree = ensure_metadata_group()
    node.name = node.label = name
    texel = nt.nodes.get(TEXEL_NODE)
    if texel is not None:
        nt.links.new(texel.outputs["Color"], node.inputs["Texel"])
    node.location = (target.node.location.x - 220, target.node.location.y + 260)
    if target.links:
        nt.links.new(target.links[0].from_socket, node.inputs[0])
    else:
        node.inputs[0].default_value = target.default_value
    nt.links.new(node.outputs[0], target)
    return node


def apply_metadata(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    node = nt.nodes.get(META_NODE)
    if node is not None:                 # there already: from before class opacity, maybe
        return _link_metadata_alpha(nt, node, _alpha_target(mat))
    target = _color_target(mat)
    if target is None:
        return False
    node = _insert_metadata_node(nt, META_NODE, target)
    _link_metadata_alpha(nt, node, _alpha_target(mat))
    emission = _emission_target(mat)
    if emission is not None:
        _insert_metadata_node(nt, META_NODE + " Emission", emission)
    return True


def remove_metadata(mat) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    removed = False
    for name in (META_NODE, META_NODE + " Emission"):
        node = nt.nodes.get(name)
        if node is None:
            continue
        through = [(node.inputs[key].links[0].from_socket if node.inputs[key].links else None,
                    [link.to_socket for link in node.outputs[key].links])
                   for key in (0, "Alpha") if key == 0 or key in node.outputs]
        nt.nodes.remove(node)
        for source, targets in through:
            if source is not None:
                for t in targets:
                    nt.links.new(source, t)
        removed = True
    return removed


def set_metadata_colors(scene) -> int:
    """Follow the panel's checkbox on the tiles already loaded."""
    enabled = scene.ogc3dtiles.meta_color
    if enabled:
        if scene.ogc3dtiles.meta_source == "ELEVATION":
            elevation_range(scene, rescan=True)
        elif scene.ogc3dtiles.meta_source == "TILESET":
            set_tileset_hues([o for o in scene.objects if o.type in {"MESH", "POINTCLOUD"} and _is_tile_object(o)])
        sync_metadata(scene, force=True)
        from .io import refresh_feature_attributes
        refresh_feature_attributes(scene)
    return sum(bool(apply_metadata(m) if enabled else remove_metadata(m)) for m in tile_materials())


class OGC3D_OT_RelightApply(Operator):
    """Swap every tile material's BSDF for the shared "OGC3D Relight" node group"""
    bl_idname = "ogc3dtiles.relight_apply"
    bl_label = "Apply Relight to Tiles"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        ensure_relight_group()                 # also upgrades a group from an older version
        n = sum(1 for m in tile_materials() if apply_relight(m))
        if not context.scene.ogc3dtiles.auto_relight:
            context.scene.ogc3dtiles.auto_relight = True
        self.report({"INFO"}, f"Relight applied to {n} materials")
        return {"FINISHED"}


class OGC3D_OT_RelightRemove(Operator):
    """Restore the plain Principled material on every tile"""
    bl_idname = "ogc3dtiles.relight_remove"
    bl_label = "Remove Relight"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        n = sum(1 for m in tile_materials() if remove_relight(m))
        if context.scene.ogc3dtiles.auto_relight:
            context.scene.ogc3dtiles.auto_relight = False
        self.report({"INFO"}, f"Relight removed from {n} materials")
        return {"FINISHED"}


LOOKS = (
    ("LIT", "Lit", "Tiles shaded by the scene's lights (the default)"),
    ("SHADELESS", "Shadeless", "Every tile's colours as they are, without any light"),
    ("XRAY", "X-ray", "Every tile as an X-ray in its own colours: points, splats and meshes add their colour "
                      "as light and hide nothing"),
)
XRAY_LOOKS = ("XRAY",)


def current_look(props) -> str:
    if props.xray:
        return "XRAY"
    return "SHADELESS" if props.shadeless else "LIT"


class OGC3D_OT_MetaClassesShow(Operator):
    """Show or hide every class of the metadata column, or swap them"""
    bl_idname = "ogc3dtiles.meta_classes_show"
    bl_label = "Show Classes"
    bl_options = {"REGISTER", "UNDO"}

    mode: bpy.props.EnumProperty(items=[("ALL", "All", "Show every class"), ("NONE", "None", "Hide every class"),
                                        ("INVERT", "Invert", "Show the hidden classes, hide the shown ones")])

    def execute(self, context):
        props = context.scene.ogc3dtiles
        for item in props.meta_classes:
            if item.column == props.meta_column:
                v = {"ALL": True, "NONE": False}.get(self.mode, not item.shown)
                if item.shown != v:
                    item["shown"] = v              # one palette write below, not one per class
        write_palette(context.scene)
        return {"FINISHED"}


class OGC3D_OT_MaterialLook(Operator):
    """Material preset for every tile. Each one only sets the Shadeless and X-ray settings below"""
    bl_idname = "ogc3dtiles.material_look"
    bl_label = "Material Preset"
    bl_options = {"REGISTER", "UNDO"}

    look: bpy.props.EnumProperty(name="Look", items=LOOKS, default="LIT")

    @classmethod
    def description(cls, context, properties):
        return next(d for k, _n, d in LOOKS if k == properties.look)

    def execute(self, context):
        props = context.scene.ogc3dtiles
        xr = self.look in XRAY_LOOKS
        if props.shadeless != (self.look == "SHADELESS"):
            props.shadeless = self.look == "SHADELESS"
        if props.xray != xr:
            props.xray = xr
        return {"FINISHED"}


def _tunable_prop(name) -> str:
    return name.lower().replace(" ", "_").replace("-", "")


def _tunable_accessors(name, default):
    def get(self):
        ng = bpy.data.node_groups.get(GROUP_NAME)
        n = ng.nodes.get(name) if ng is not None else None
        return n.outputs[0].default_value if n is not None else default

    def put(self, value):
        ng = bpy.data.node_groups.get(GROUP_NAME)
        n = ng.nodes.get(name) if ng is not None else None
        if n is not None:
            n.outputs[0].default_value = value
    return get, put


def _relight_sliders():
    """A slider per tunable, with its range; the value itself lives in the
    group's Value node, so editing either one moves the other."""
    annotations = {}
    for name, default, lo, hi, text in TUNABLES:
        get, put = _tunable_accessors(name, default)
        annotations[_tunable_prop(name)] = bpy.props.FloatProperty(
            name=name, description=text, soft_min=lo, soft_max=hi, get=get, set=put)
    return type("OGC3D_RelightSliders", (bpy.types.PropertyGroup,),
                {"__annotations__": annotations})


OGC3D_RelightSliders = _relight_sliders()


def draw_panel(layout, props):
    """3D Tiles > Shading (Metadata is the fold after it)."""
    from . import node_rows
    look = current_look(props)
    relit = node_rows.draw(layout, props, "auto_relight", "Shared shader nodes", "RELIGHT")
    row = layout.row(align=True)
    for key, name, _d in LOOKS:
        row.operator("ogc3dtiles.material_look", text=name, depress=key == look).look = key
    row = layout.row(align=True)
    row.prop(props, "backface_mode", text="Faces")
    if props.backface_mode == "COLOR":
        swatch = row.row(align=True)
        swatch.scale_x = 0.35
        swatch.prop(props, "backface_color", text="")
    from .io import addon_pref
    ng = bpy.data.node_groups.get(GROUP_NAME)
    if ng is not None and relit and addon_pref("beta_material_controls", False):
        col = layout.column(align=True)
        for name, *_rest in TUNABLES:
            if name == "Gold Hue":
                col.separator()
                col.prop(props, "relight_gold", text="Gold transfer", toggle=True)
            if name.startswith("Gold") and not props.relight_gold:
                continue
            if ng.nodes.get(name) is not None:
                col.prop(bpy.context.window_manager.ogc3d_relight, _tunable_prop(name),
                         slider=True)
    layout.operator("ogc3dtiles.open_nodes", text="Open a tile's material",
                    icon="MATERIAL").kind = "TILE"
    if props.xray:           # the X-ray presets above turn it on; only its settings are shown here
        box = layout.box()
        box.label(text="X-ray", icon="XRAY")
        col = box.column(align=True)
        col.prop(props, "xray_strength")                # points, splats and meshes alike
        row = col.row(align=True)                       # 0: each tile in its own colours; 1: one colour, the tint
        row.prop(props, "xray_tint_amount", text="Tint")
        swatch = row.row(align=True)
        swatch.scale_x = 0.35
        swatch.prop(props, "xray_tint", text="")
        if any(o.get("splats") for o in bpy.data.objects):
            col.prop(props, "xray_radius")
        col = box.column(align=True)
        col.prop(props, "xray_meshes")
        sub = col.column(align=True)
        sub.active = props.xray_meshes
        sub.prop(props, "xray_mesh_edge")
        box.label(text="Use a dark background", icon="INFO")


_MAX_LEGEND_ROWS = 32


def loaded_without_metadata() -> bool:
    """A stream is running whose tiles were loaded without their properties: ticking Read feature metadata
    only counts for tiles loaded after it, so these must be loaded again."""
    try:
        from .ui import _state
        return any(st.get("backend") is not None and getattr(st["backend"], "read_metadata", None) is False
                   for st in _state["streams"].values())
    except Exception:                                # noqa: BLE001
        return False


def draw_reload_for_metadata(layout, props) -> bool:
    """The red line and its button when the properties were asked for after the tiles came in."""
    if not (props.read_metadata and loaded_without_metadata()):
        return False
    col = layout.column(align=True)                  # a warning, not an error: the yellow triangle, no red
    col.label(text="Tiles were loaded without them", icon="ERROR")
    col.operator("ogc3dtiles.reload_tiles", icon="FILE_REFRESH", text="Reload Tiles with their Properties")
    return True


def draw_metadata_panel(layout, props):
    """3D Tiles > Metadata, the fold after Shading."""
    _draw_metadata_columns(layout, props)
    if not has_voxels():                                # a section of its own, and only with a voxel tileset
        return
    head, body = layout.panel("ogc3d_meta_voxels", default_closed=True)
    head.label(text="Voxels")
    if body is None:
        return
    row = body.row(align=True)
    row.prop(props, "voxel_display")
    row.operator("ogc3dtiles.open_nodes", text="", icon="NODETREE").kind = "VOXEL"
    if props.voxel_display == "VOLUME":
        body.prop(props, "voxel_opacity")
    if props.voxel_display == "PROJECT":
        body.prop(props, "voxel_mix")
        body.prop(props, "voxel_cut")
    else:
        body.prop(props, "voxel_exaggeration")


def has_voxels() -> bool:
    """A voxel tileset is in the scene: its tiles were coloured, or made volumes."""
    sc = bpy.context.scene
    if sc is not None and sc.get("ogc3d_voxel_colors"):
        return True
    return any(o.type == "VOLUME" and "tile_url" in o for o in bpy.data.objects)


def _draw_metadata_columns(layout, props):
    from .tileset.feature_meta import TILESET_METADATA
    if TILESET_METADATA.tileset:
        box = layout.column(align=True)
        box.label(text="Tileset", icon="INFO")
        for name, value in sorted(TILESET_METADATA.tileset.items()):
            box.label(text=f"{name}: {value}")
    from . import node_rows
    node_rows.draw(layout, props, "meta_color", "Color tiles by", "METADATA")
    layout.row(align=True).prop(props, "meta_source", expand=True)
    if props.meta_source != "COLUMN":
        by_tile = props.meta_source == "OBJECT"
        if by_tile:
            layout.row(align=True).prop(props, "meta_tile_by", expand=True)
        layout.prop(props, "meta_strength")
        if props.meta_source == "ELEVATION" or (by_tile and props.meta_tile_by != "RANDOM"):
            ng = bpy.data.node_groups.get(META_GROUP)
            ramp = ng.nodes.get("Ramp") if ng is not None else None
            if ramp is not None:
                lo, hi = (ng.nodes["Min"].outputs[0].default_value, ng.nodes["Max"].outputs[0].default_value)
                if not by_tile:
                    text = f"{lo:.1f} m to {hi:.1f} m"
                elif props.meta_tile_by == "LEVEL":
                    text = f"Level {lo:.0f} (root side) to {hi:.0f}"
                else:
                    text = f"{2.0 ** lo:.3g} m to {2.0 ** hi:.3g} m, log scale"
                layout.label(text=text, icon="IPO_LINEAR")
                layout.template_color_ramp(ramp, "color_ramp", expand=True)
            layout.prop(props, "meta_range_custom")
            if props.meta_range_custom:
                row = layout.row(align=True)
                row.prop(props, "meta_range_min")
                row.prop(props, "meta_range_max")
        return
    layout.prop(props, "read_metadata")          # here only: properties are what it reads
    reload = draw_reload_for_metadata(layout, props)
    if props.read_metadata:
        layout.prop(props, "meta_all_columns")
    if not props.meta_columns:
        if not props.read_metadata:
            layout.label(text="Tick it to load the tiles' properties", icon="INFO")
        elif not reload:
            layout.label(text="No property loaded yet", icon="INFO")
        return
    layout.prop_search(props, "meta_column", props, "meta_columns", text="Property")
    layout.prop(props, "meta_strength")
    if props.meta_column == FEATURE_COLUMN:
        layout.label(text="One color per feature of each tile", icon="INFO")
        return
    col = REGISTRY.get(props.meta_column)
    if col is None:
        return
    if col.kind == "number":
        layout.label(text=f"{col.lo:g} to {col.hi:g}", icon="IPO_LINEAR")
        ng = bpy.data.node_groups.get(META_GROUP)
        ramp = ng.nodes.get("Ramp") if ng is not None else None
        if ramp is not None:        # the group's own Color Ramp: edits are kept
            layout.template_color_ramp(ramp, "color_ramp", expand=True)
        layout.prop(props, "meta_range_custom")
        if props.meta_range_custom:
            row = layout.row(align=True)
            row.prop(props, "meta_range_min")
            row.prop(props, "meta_range_max")
        return
    box = layout.column(align=True)
    rows = [c for c in props.meta_classes if c.column == props.meta_column]
    if rows:
        row = layout.row(align=True)
        row.label(text="Filter")
        row.operator("ogc3dtiles.meta_classes_show", text="All", icon="HIDE_OFF").mode = "ALL"
        row.operator("ogc3dtiles.meta_classes_show", text="None", icon="HIDE_ON").mode = "NONE"
        row.operator("ogc3dtiles.meta_classes_show", text="Invert", icon="ARROW_LEFTRIGHT").mode = "INVERT"
    for item in rows[:_MAX_LEGEND_ROWS]:
        row = box.row(align=True)
        row.prop(item, "shown", text="", icon="HIDE_OFF" if item.shown else "HIDE_ON", emboss=False)
        sub = row.row(align=True)
        sub.active = item.shown
        sub.prop(item, "color", text="")
        sub.label(text=item.name)
        sub.prop(item, "alpha", text="", slider=True)
    if len(rows) > _MAX_LEGEND_ROWS:
        layout.label(text=f"+ {len(rows) - _MAX_LEGEND_ROWS} more classes")


_classes = [OGC3D_OT_RelightApply, OGC3D_OT_RelightRemove, OGC3D_OT_MaterialLook, OGC3D_OT_MetaClassesShow]


def _persistent(fn):
    """bpy.app.handlers.persistent, tolerant of the test stub without bpy.app."""
    app = getattr(bpy, "app", None)
    return app.handlers.persistent(fn) if app is not None else fn


@_persistent
def _upgrade_group_on_load(_dummy=None):
    """Files saved with an older "OGC3D Relight" group get the current nodes
    (materials keep pointing at the same group datablock)."""
    try:
        if bpy.data.node_groups.get(GROUP_NAME) is not None:
            ensure_relight_group()
        meta = bpy.data.node_groups.get(META_GROUP)
        if meta is not None:                 # files from when its nodes were all at 0, 0
            _layout_metadata_group(meta, only_if_stacked=True)
        # scene toggles that are on (by default or saved) must hold for the
        # tiles already in the file; property defaults fire no update
        for scene in bpy.data.scenes:
            props = getattr(scene, "ogc3dtiles", None)
            if props is None:
                continue
            if props.clip_materials:
                set_clip_materials(True)
            restore_metadata(scene)      # the column registry is not saved
            if props.meta_classes:
                write_palette(scene, force=True)     # a generated image's pixels need a refresh
            set_backface_mode(props.backface_mode)
            if props.tile_geometry:
                from .io import set_tile_geometry
                set_tile_geometry(True)
            from . import compositor         # files from before the checkbox
            if compositor.is_built(scene) and not props.comp_enabled:
                props.comp_enabled = True
            break
    except Exception as e:                        # noqa: BLE001
        print(f"[3DTiles] relight group upgrade failed: {e}")


def register():
    bpy.utils.register_class(OGC3D_RelightSliders)
    bpy.types.WindowManager.ogc3d_relight = bpy.props.PointerProperty(type=OGC3D_RelightSliders)
    for c in _classes:
        bpy.utils.register_class(c)
    handlers = getattr(getattr(bpy, "app", None), "handlers", None)
    if handlers is not None and _upgrade_group_on_load not in handlers.load_post:
        handlers.load_post.append(_upgrade_group_on_load)


def unregister():
    handlers = getattr(getattr(bpy, "app", None), "handlers", None)
    if handlers is not None and _upgrade_group_on_load in handlers.load_post:
        handlers.load_post.remove(_upgrade_group_on_load)
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
    del bpy.types.WindowManager.ogc3d_relight
    bpy.utils.unregister_class(OGC3D_RelightSliders)
