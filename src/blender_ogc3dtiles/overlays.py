"""Raster overlays on tile materials.

cesium-native tells us (through the native backend's raster hooks) which
raster image covers a tile for overlay texture-coordinate set ``tex_id``,
with the ``translation`` / ``scale`` that map the tile's
``_CESIUMOVERLAY_<id>`` UVs into that raster. Per tile material we insert:

    UV Map(_CESIUMOVERLAY_<id>) → Mapping(translation, scale) → Image Texture
        → Mix(RGBA, factor = opacity × raster alpha) over the material's
          current colour → every consumer of that colour (Principled Base
          Color / Emission, the Relight group's Albedo, ...)

Point tiles have no UV maps: the same coordinates are a point attribute, read like
their colours, from the geometry or from the instances of disc splats.

Overlays chain: a second overlay mixes over the first mix's result. Detach
restores the previous links, so the material is left as it was built.
"""
from __future__ import annotations

import bpy

from .io import OVERLAY_UV_PREFIX

NODE_TAG = "OGC3D Overlay"
ORDER_PROP = "ogc_order"


def _names(uid):
    b = f"{NODE_TAG} {uid}"
    return {"uv": b + " UV", "map": b + " Map", "tex": b + " Tex", "mix": b + " Mix",
            "alpha": b + " Alpha", "fac": b + " Factor", "loc": b + " Location", "scl": b + " Scale"}


# Where a raster lies on a tile (an offset and a scale of the tile's overlay coordinates) changes with every
# raster attached, twice per tile on average while a view loads. As values of the material's Mapping node each
# write had Blender go through every node tree of the file: 0.4 ms each, 0.9 ms per raster attached, 20 % of the
# streaming loop's time with an imagery overlay. In an overlay slot the Mapping node reads them from the tile
# object instead (two custom properties, Attribute nodes of type Object): a write of them touches no node tree.
LOC_PROP = "ogc_ovl_"               # + overlay uid, on a tile object: Location of that overlay's Mapping node
SCALE_PROP = "ogc_ovs_"             # ... and its Scale


def _slot_mapping(mp) -> bool:
    """This Mapping node reads its Location and Scale from the tile object (an overlay slot)."""
    return bool(mp.inputs["Location"].is_linked)


def mapping_values(mp, obj, uid) -> tuple:
    """((tx, ty), (sx, sy)) of overlay ``uid`` on a tile: from the tile object for an overlay slot, else the
    Mapping node's own values."""
    if obj is not None and _slot_mapping(mp):
        loc, sc = obj.get(LOC_PROP + uid), obj.get(SCALE_PROP + uid)
        if loc is None or sc is None:
            return (0.0, 0.0), (0.0, 0.0)
        return (float(loc[0]), float(loc[1])), (float(sc[0]), float(sc[1]))
    loc, sc = mp.inputs["Location"].default_value, mp.inputs["Scale"].default_value
    return (loc[0], loc[1]), (sc[0], sc[1])


def _set_mapping_props(obj, uid, translation, scale) -> bool:
    """The overlay's place on this tile, on the object. True when it changed."""
    changed = False
    for key, value in ((LOC_PROP + uid, (float(translation[0]), float(translation[1]), 0.0)),
                       (SCALE_PROP + uid, (float(scale[0]), float(scale[1]), 1.0))):
        cur = obj.get(key)
        if cur is None or _differs(cur, value):
            obj[key] = value
            changed = True
    if changed:
        obj.update_tag(refresh={"OBJECT"})          # the evaluated object, which the shader reads, takes them
    return changed


def _overlay_mixes(nt):
    return [n for n in nt.nodes
            if n.name.startswith(NODE_TAG) and n.name.endswith(" Mix") and n.type == "MIX"]


def layers(nt, obj=None) -> list:
    """[(image, UV map, (tx, ty), (sx, sy), opacity)] of the overlays a mesh tile material shows, bottom
    first: what Match Colors needs to read the colors as they are drawn. ``obj``: the tile object, which
    holds the place of the rasters in overlay slots."""
    out = []
    for mix in sorted(_overlay_mixes(nt), key=lambda m: m.get(ORDER_PROP, 0)):
        base = mix.name[:-len(" Mix")]
        tex, mp, uv, fac = (nt.nodes.get(base + s) for s in (" Tex", " Map", " UV", " Factor"))
        if tex is None or tex.image is None or mp is None or uv is None or uv.type != "UVMAP":
            continue
        loc, sc = mapping_values(mp, obj, base[len(NODE_TAG) + 1:])
        out.append((tex.image, uv.uv_map, loc, sc,
                    float(fac.inputs[0].default_value) if fac is not None else 1.0))
    return out


def base_color(nt):
    """The plain color under the overlays of an untextured tile (linear RGB)."""
    rgb = nt.nodes.get(NODE_TAG + " Base")
    if rgb is not None:
        return tuple(rgb.outputs[0].default_value[:3])
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    return tuple(bsdf.inputs["Base Color"].default_value[:3]) if bsdf is not None else (0.8, 0.8, 0.8)


def _point_coords(nt, name, attr_name, y):
    """Output carrying a point tile's overlay coordinates: both lookups are added,
    whichever domain exists carries them, as in ``io._wire_point_colors``."""
    geo = nt.nodes.new("ShaderNodeAttribute")
    geo.name = geo.label = name
    geo.attribute_type = "GEOMETRY"
    geo.attribute_name = attr_name
    geo.location = (-1200, y)
    inst = nt.nodes.new("ShaderNodeAttribute")
    inst.name = inst.label = name + " Instance"
    inst.attribute_type = "INSTANCER"
    inst.attribute_name = attr_name
    inst.location = (-1200, y - 200)
    add = nt.nodes.new("ShaderNodeVectorMath")
    add.name = add.label = name + " Add"
    add.operation = "ADD"
    add.location = (-1000, y)
    nt.links.new(geo.outputs["Vector"], add.inputs[0])
    nt.links.new(inst.outputs["Vector"], add.inputs[1])
    return add.outputs[0]


def _color_source(nt, points=False):
    """Socket carrying the material's own colour (the image texture, else a
    RGB node of the base colour). Point colours are unlit: what feeds the emission,
    under the metadata colors when they are on."""
    if points:
        from .materials import META_NODE
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        meta = nt.nodes.get(META_NODE)
        sink = meta.inputs[0] if meta is not None and meta.inputs[0].links else bsdf.inputs["Emission Color"]
        if sink.links:
            return sink.links[0].from_socket
    for n in nt.nodes:
        if n.type == "TEX_IMAGE" and n.image is not None and not n.name.startswith(NODE_TAG) and not n.name.startswith("OGC3D Tile Map"):
            return n.outputs["Color"]
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    rgb = nt.nodes.get(NODE_TAG + " Base") or nt.nodes.new("ShaderNodeRGB")
    rgb.name = rgb.label = NODE_TAG + " Base"
    rgb.location = (-900, 300)
    if bsdf is not None:
        rgb.outputs[0].default_value = bsdf.inputs["Base Color"].default_value
    return rgb.outputs[0]


def _insert_mix(nt, mix, points=False) -> None:
    """Put a new overlay mix in the chain by layer order, bottom layer first:
    material colour → mix → mix → every consumer of the colour."""
    others = [m for m in _overlay_mixes(nt) if m != mix]    # bpy wrappers: not "is"
    if others:
        ordered = sorted(others, key=lambda m: m.get(ORDER_PROP, 0))
        src = ordered[0].inputs[6].links[0].from_socket
        dst = [lk.to_socket for lk in ordered[-1].outputs[2].links]
    else:
        src = _color_source(nt, points)
        dst = [lk.to_socket for lk in src.links]
        if not dst:
            # untextured material: the base colour was a plain value, feed the
            # metadata colors when they are on (they stay on top), else the BSDF
            from .materials import META_NODE
            meta = nt.nodes.get(META_NODE)
            bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            dst = [meta.inputs[0]] if meta is not None else [bsdf.inputs["Base Color"]] if bsdf is not None else []
    acc = src
    for m in sorted(others + [mix], key=lambda m: m.get(ORDER_PROP, 0)):
        nt.links.new(acc, m.inputs[6])
        acc = m.outputs[2]
    for sock in dst:
        nt.links.new(acc, sock)


def _differs(socket_value, xy) -> bool:
    """A socket holds single precision: the same number read back is not equal to the double it came from."""
    return any(abs(float(a) - float(b)) > 1e-6 * max(1.0, abs(float(b))) for a, b in zip(socket_value, xy))


def attach(mat, tex_id, uid, image_name, translation, scale, alpha=1.0, order=0, points=False, obj=None) -> bool:
    """Overlays sharing a projection share a texture coordinate set, so the
    nodes are keyed by overlay uid. ``order``: position in the overlay list,
    later layers mix over earlier ones. ``points``: a tile without faces. ``obj``: the tile object, which
    holds the raster's place in an overlay slot (LOC_PROP)."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    from .tileset.native_backend import RASTER_BYTES, raster_image
    nt = mat.node_tree
    nm = _names(uid)
    tex = nt.nodes.get(nm["tex"])
    mp = nt.nodes.get(nm["map"])
    own = tex.image if tex is not None and tex.image is not None and tex.image.get(OWN) else None
    data = RASTER_BYTES.get(image_name) if own is not None else None
    img = None
    if data is None:                                # not a slot, or a raster that is an Image already
        img = raster_image(image_name) or bpy.data.images.get(image_name)
        if img is None:
            return False
        if own is not None and img.packed_file is not None:
            data = img.packed_file.data
    if tex is not None and mp is not None:          # re-attach: finer raster for the same layer
        # each write has Blender go through every node tree of the file: only what changed
        if own is not None and data is not None:    # an overlay slot: the raster's bytes into the material's image
            if own.get("ogc_raster") != image_name:
                own.pack(data=data, data_len=len(data))
                own.buffers_free()
                own["ogc_raster"] = image_name
        elif img is not None and tex.image != img:
            tex.image = img
        loc, sc = mp.inputs["Location"], mp.inputs["Scale"]
        if obj is not None and loc.is_linked:       # an overlay slot: on the object, no node is written
            _set_mapping_props(obj, uid, translation, scale)
        else:
            if _differs(loc.default_value, translation):
                loc.default_value = (translation[0], translation[1], 0.0)
            if _differs(sc.default_value, scale):
                sc.default_value = (scale[0], scale[1], 1.0)
        uv = nt.nodes.get(nm["uv"])
        if uv is not None and uv.type == "UVMAP" and uv.uv_map != f"{OVERLAY_UV_PREFIX}{tex_id}":
            uv.uv_map = f"{OVERLAY_UV_PREFIX}{tex_id}"
        elif uv is not None and uv.type == "ATTRIBUTE":
            for n in (uv, nt.nodes.get(nm["uv"] + " Instance")):
                n.attribute_name = f"{OVERLAY_UV_PREFIX}{tex_id}"
        return False                                # attached, no node made
    y = 700 + 260 * order
    if points:
        coords = _point_coords(nt, nm["uv"], f"{OVERLAY_UV_PREFIX}{tex_id}", y)
    else:
        uv = nt.nodes.new("ShaderNodeUVMap")
        uv.name = uv.label = nm["uv"]
        uv.uv_map = f"{OVERLAY_UV_PREFIX}{tex_id}"
        uv.location = (-800, y)
        coords = uv.outputs["UV"]
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.name = mp.label = nm["map"]
    mp.vector_type = "POINT"
    mp.inputs["Location"].default_value = (translation[0], translation[1], 0.0)
    mp.inputs["Scale"].default_value = (scale[0], scale[1], 1.0)
    mp.location = (-600, y)
    if img.get(OWN) and not points:                 # an overlay slot: Location and Scale from the tile object
        for key, sock, prop, dy in (("loc", "Location", LOC_PROP, -180), ("scl", "Scale", SCALE_PROP, -360)):
            at = nt.nodes.new("ShaderNodeAttribute")
            at.name = at.label = nm[key]
            at.attribute_type = "OBJECT"
            at.attribute_name = prop + uid
            at.location = (-800, y + dy)
            nt.links.new(at.outputs["Vector"], mp.inputs[sock])
        if obj is not None:
            _set_mapping_props(obj, uid, translation, scale)
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.name = tex.label = nm["tex"]
    tex.image = img
    tex.extension = "EXTEND"
    tex.interpolation = "Linear"
    tex.location = (-350, y)
    fac = nt.nodes.new("ShaderNodeMath")
    fac.name = fac.label = nm["fac"]
    fac.operation = "MULTIPLY"
    fac.inputs[0].default_value = float(alpha)
    fac.location = (-50, y + 150)
    mix = nt.nodes.new("ShaderNodeMix")
    mix.name = mix.label = nm["mix"]
    mix.data_type = "RGBA"
    mix.blend_type = "MIX"
    mix.location = (-50, y - 100)
    mix[ORDER_PROP] = int(order)
    nt.links.new(coords, mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Alpha"], fac.inputs[1])
    nt.links.new(fac.outputs[0], mix.inputs[0])
    nt.links.new(tex.outputs["Color"], mix.inputs[7])
    _insert_mix(nt, mix, points)
    return True


def detach(mat, uid) -> bool:
    """cesium-native detaches a raster when a finer one replaces it (and when
    an overlay is removed). Keep the nodes and only drop the image: an Image
    Texture without image reads alpha 0, so the mix shows the colour below,
    and the next attach is a cheap image / mapping update instead of a
    rebuilt node graph (which also made EEVEE recompile the material)."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    tex = mat.node_tree.nodes.get(_names(uid)["tex"])
    if tex is None:
        return False
    own = tex.image if tex.image is not None and tex.image.get(OWN) else None
    if own is not None:                             # an overlay slot: its image goes transparent, no node is touched
        if own.get("ogc_raster"):
            from .io import overlay_blank
            blank = overlay_blank()
            own.pack(data=blank, data_len=len(blank))
            own.buffers_free()
            own["ogc_raster"] = ""
        return True
    tex.image = None
    return True


# ── overlay slots ────────────────────────────────────────────────────────────
# Attaching a raster to a tile made five nodes in its material the first time, and wrote the raster's image
# into its Image Texture node each time (3 ms per raster over Rome with one overlay, a third of the main
# thread's time; each such write is also a rebuild of Blender's relations, and a tile with overlay nodes
# could not go back to the pool). A tileset's raster overlays are now slots: the nodes of each are in the
# material template, with an image of the material's own, transparent until a raster comes. A raster is
# attached by packing its bytes into that image and writing the mapping; detached by packing one transparent
# pixel. No node is made or relinked after the template, and the tile can be given back to the pool.
OWN = "ogc3d_overlay_own"       # io.OVERLAY_OWN


def ensure_slots(mat, slots, alpha_for_uid) -> list:
    """The nodes of the tileset's overlays (``slots``: [(uid, order)]) in a tile material built the long way,
    each with an own transparent image. Returns the names of the images made."""
    from .io import overlay_image
    made = []
    if mat is None or mat.node_tree is None:
        return made
    for uid, order in slots:
        if mat.node_tree.nodes.get(_names(uid)["tex"]) is not None:
            continue
        own = overlay_image()
        attach(mat, 0, uid, own.name, (0.0, 0.0), (1.0, 1.0), alpha_for_uid(uid), order)
        made.append(own.name)
    return made


def set_alpha(mat, uid, alpha) -> bool:
    n = mat.node_tree.nodes.get(_names(uid)["fac"]) if mat and mat.node_tree else None
    if n is None:
        return False
    n.inputs[0].default_value = float(alpha)
    return True


def set_overlay_alpha(uid, alpha) -> int:
    """Live opacity: every tile material carrying this overlay, the pool objects that wait and the material
    templates included (overlay slots: the nodes are there before a raster is)."""
    n = 0
    seen = set()
    for o in bpy.data.objects:
        if o.type != "MESH" or o.data is None or not ("tile_url" in o or "ogc3d_pool" in o):
            continue
        for m in o.data.materials:
            if m is not None and m.name not in seen:
                seen.add(m.name)
                n += bool(set_alpha(m, uid, alpha))
    from .io import MAT_TEMPLATES
    for name in MAT_TEMPLATES.values():
        m = bpy.data.materials.get(name)
        if m is not None:
            set_alpha(m, uid, alpha)
    return n


# ── Image Plane ──────────────────────────────────────────────────────────────
# An Image Plane (image_plane) is only there for its overlays: where none has imagery it is see-through. Its
# material, built once per template (the pool's copies have it), feeds the union of its overlays' alphas to the
# shader's Alpha:  a = a + f (1 - a)  over the layers, f = opacity x raster alpha x inside, one Mix (float) each.
# "Inside" is 1 where the tile's overlay coordinates fall in the raster: a raster that covers part of a tile
# (a coverage rectangle, a TMS's bounding box) would otherwise be stretched beyond its edge by the Extend mode.
# A test on the coordinates rather than the Clip extension: Clip blends the edge texels with transparent black,
# a faint line along every tile edge over what is under the plane. Transparent PNG pixels, 404 tiles and slots
# without a raster (one transparent pixel) all give f = 0.
PLANE_TAG = "OGC3D Plane"
PLANE_MARK = "ogc3d_plane"          # on a material that has the plane alpha
INSIDE_MARGIN = 0.501               # |coordinate - 0.5| under this: inside (a hair over 0.5, no gap at tile seams)


def _inside_mask(nt, base, mp, tex, fac) -> None:
    """Raster alpha x (overlay coordinates inside the raster), between the Image Texture and the opacity."""
    name = base + " Inside"
    if nt.nodes.get(name) is not None:
        return
    N, L = nt.nodes.new, nt.links.new
    x, y = tex.location.x, tex.location.y - 260

    def node(kind, suffix, dx, op=None):
        n = N(kind)
        n.name = n.label = f"{base} {suffix}"
        n.location = (x + dx, y)
        if op is not None:
            n.operation = op
        return n

    sub = node("ShaderNodeVectorMath", "Centre", -150, "SUBTRACT")
    sub.inputs[1].default_value = (0.5, 0.5, 0.0)
    ab = node("ShaderNodeVectorMath", "Distance", 0, "ABSOLUTE")
    sep = node("ShaderNodeSeparateXYZ", "Split", 150)
    mx = node("ShaderNodeMath", "Farthest", 300, "MAXIMUM")
    lt = node("ShaderNodeMath", "Within", 450, "LESS_THAN")
    lt.inputs[1].default_value = INSIDE_MARGIN
    mul = N("ShaderNodeMath")
    mul.name = mul.label = name
    mul.operation = "MULTIPLY"
    mul.location = (x + 600, y)
    L(mp.outputs["Vector"], sub.inputs[0])
    L(sub.outputs["Vector"], ab.inputs[0])
    L(ab.outputs["Vector"], sep.inputs[0])
    L(sep.outputs["X"], mx.inputs[0])
    L(sep.outputs["Y"], mx.inputs[1])
    L(mx.outputs[0], lt.inputs[0])
    L(tex.outputs["Alpha"], mul.inputs[0])
    L(lt.outputs[0], mul.inputs[1])
    L(mul.outputs[0], fac.inputs[1])


def plane_alpha(mat) -> bool:
    """An Image Plane tile material: transparent where none of its overlays has imagery. Idempotent: called
    again when an overlay's nodes come later (the long way, without slots), it rebuilds the alpha chain."""
    if mat is None or mat.node_tree is None:
        return False
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return False
    mixes = sorted(_overlay_mixes(nt), key=lambda m: m.get(ORDER_PROP, 0))
    facs = []
    for mix in mixes:
        base = mix.name[:-len(" Mix")]
        tex, mp, fac = (nt.nodes.get(base + s) for s in (" Tex", " Map", " Factor"))
        if tex is None or mp is None or fac is None:
            continue
        if tex.type == "TEX_IMAGE":
            _inside_mask(nt, base, mp, tex, fac)
        facs.append(fac.outputs[0])
    for n in [n for n in nt.nodes if n.name.startswith(PLANE_TAG + " Union")]:
        nt.nodes.remove(n)
    acc = facs[0] if facs else None
    for i, f in enumerate(facs[1:], 1):
        m = nt.nodes.new("ShaderNodeMix")
        m.name = m.label = f"{PLANE_TAG} Union {i}"
        m.data_type = "FLOAT"
        m.location = (bsdf.location.x - 250, bsdf.location.y - 500 - 120 * i)
        m.inputs[3].default_value = 1.0               # B: a layer with imagery is opaque there
        nt.links.new(f, m.inputs[0])
        nt.links.new(acc, m.inputs[2])
        acc = m.outputs[0]
    alpha = bsdf.inputs["Alpha"]
    for lk in list(alpha.links):
        nt.links.remove(lk)
    if acc is None:
        alpha.default_value = 0.0                     # no overlay: nothing to show
    else:
        nt.links.new(acc, alpha)
    if mixes:
        # under the bottom layer, its own colour rather than the globe's grey: where it is half transparent
        # (an antialiased map edge, Opacity under 1) the plane shows that colour, not a grey veil
        first = nt.nodes.get(mixes[0].name[:-len(" Mix")] + " Tex")
        if first is not None and first.type == "TEX_IMAGE":
            nt.links.new(first.outputs["Color"], mixes[0].inputs[6])
    if getattr(mat, "surface_render_method", "DITHERED") != "DITHERED":
        mat.surface_render_method = "DITHERED"
    if hasattr(mat, "use_transparent_shadow") and not mat.use_transparent_shadow:
        mat.use_transparent_shadow = True
    mat[PLANE_MARK] = 1
    return True


def is_plane_tile(obj) -> bool:
    from .image_plane import PLANE_PROP
    return obj is not None and obj.parent is not None and bool(obj.parent.get(PLANE_PROP))


# ── clipping volumes ─────────────────────────────────────────────────────────
# Note: cesium-native gives all overlays sharing a projection the same
# texture coordinate set, so clip nodes are keyed by overlay uid, not by set.
# Every clipping volume of a mesh tile is one "term" node in its material, 1
# inside the volume:
#
#   polygon (uid ``clip_...``, a cesium mask):  UV → Mapping → Image → Term
#   volumes (clip_nodes.set_volumes_term):  the tileset's shared group → Term
#
#   Terms → MAX chain ┐
#   Terms → MIN chain ┴ Mix (attribute "any") → |x - attribute "invert"|
#     → Greater Than 0.5 → Mix Shader(surface, Transparent)
#
# The two attributes are view-layer attributes (custom properties on the
# scene, clip_nodes.set_mode), so a mode switch recompiles no material. The
# structure only changes when a volume is added or removed. A mask detached
# for a finer raster keeps its nodes for the same reason.

CLIP_PREFIX = "clip_"
POLY_TAG = "OGC3D PolyClip"
POLY_MIX = POLY_TAG + " Mix"
POLY_TRANSPARENT = POLY_TAG + " Transparent"
POLY_MODE = POLY_TAG + " Mode"
MODE_GROUP_PREFIX = "OGC3D Clip Mode "
CLIP_UID_PROP = "ogc_clip_uid"


def clip_attr_base(tileset_uid) -> str:
    """Start of the names of a tileset's scene custom properties."""
    return "ogc_clip_" + "".join(c if c.isalnum() else "_" for c in str(tileset_uid))


def clip_attr_names(tileset_uid) -> tuple:
    """Scene custom property names of a tileset's mode: (any, invert)."""
    b = clip_attr_base(tileset_uid)
    return b + "_any", b + "_invert"


def _mode_group(tileset_uid):
    """Group (Min, Max → Cut) applying the tileset's mode, shared by its tiles."""
    name = f"{MODE_GROUP_PREFIX}{tileset_uid}"
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(name, "ShaderNodeTree")
    for k in ("Min", "Max"):
        ng.interface.new_socket(k, in_out="INPUT", socket_type="NodeSocketFloat")
    ng.interface.new_socket("Cut", in_out="OUTPUT", socket_type="NodeSocketFloat")
    N, L = ng.nodes.new, ng.links.new

    def math(op):
        n = N("ShaderNodeMath")
        n.operation = op
        return n

    gi, go = N("NodeGroupInput"), N("NodeGroupOutput")
    any_name, inv_name = clip_attr_names(tileset_uid)
    a_any, a_inv = N("ShaderNodeAttribute"), N("ShaderNodeAttribute")
    a_any.attribute_type = a_inv.attribute_type = "VIEW_LAYER"
    a_any.attribute_name, a_inv.attribute_name = any_name, inv_name
    sel = N("ShaderNodeMix")
    sel.data_type = "FLOAT"
    sub, ab, step = math("SUBTRACT"), math("ABSOLUTE"), math("GREATER_THAN")
    step.inputs[1].default_value = 0.5
    L(a_any.outputs["Fac"], sel.inputs[0])
    L(gi.outputs[0], sel.inputs[2])
    L(gi.outputs[1], sel.inputs[3])
    L(sel.outputs[0], sub.inputs[0])
    L(a_inv.outputs["Fac"], sub.inputs[1])
    L(sub.outputs[0], ab.inputs[0])
    L(ab.outputs[0], step.inputs[0])
    L(step.outputs[0], go.inputs[0])
    from .node_layout import arrange
    arrange(ng)
    return ng


def tileset_uid_of_mask(uid) -> str:
    """clip_<tileset uid>_<p0 | u> → the tileset uid."""
    return str(uid)[len(CLIP_PREFIX):].rsplit("_", 1)[0]


def is_clip_uid(uid) -> bool:
    return str(uid).startswith(CLIP_PREFIX)


def _poly_names(uid):
    b = f"{POLY_TAG} {uid}"
    return {"uv": b + " UV", "map": b + " Map", "tex": b + " Tex", "term": b + " Term"}


def _ensure_poly_mix(nt, tileset_uid):
    """Mix Shader between the material's shader and a Transparent BSDF, put
    in front of the viewport-region clip mix when that one exists, with the
    mode logic ahead of it."""
    from . import materials
    mix = nt.nodes.get(POLY_MIX)
    if mix is not None:
        return mix
    target = materials.surface_target(nt, include_poly=False, behind_xray=False)   # clipping also cuts the X-ray
    if target is None or not target.links:
        return None
    src = target.links[0].from_socket
    x, y = target.node.location
    N, L = nt.nodes.new, nt.links.new

    def named(node, name, dx, dy):
        node.name = node.label = name
        node.location = (x + dx, y + dy)
        return node

    tr = named(N("ShaderNodeBsdfTransparent"), POLY_TRANSPARENT, -420, -420)
    mode = named(N("ShaderNodeGroup"), POLY_MODE, -420, -250)
    mode.node_tree = _mode_group(tileset_uid)
    mix = named(N("ShaderNodeMixShader"), POLY_MIX, -200, 0)
    L(mode.outputs[0], mix.inputs["Fac"])
    L(src, mix.inputs[1])
    L(tr.outputs[0], mix.inputs[2])
    L(mix.outputs[0], target)
    return mix


def _is_term(n) -> bool:
    return n.name.startswith(POLY_TAG) and n.name.endswith(" Term")


def relink_clip_chain(mat, tileset_uid=None) -> None:
    """Rebuild the MAX and MIN chains over the material's terms; no term: no
    clipping. Only needed when a term comes or goes."""
    if mat is None or mat.node_tree is None:
        return
    if tileset_uid is not None:
        mat[CLIP_UID_PROP] = tileset_uid
    tileset_uid = mat.get(CLIP_UID_PROP, "")
    nt = mat.node_tree
    for n in [n for n in nt.nodes if n.name.startswith(POLY_TAG) and " Combine" in n.name]:
        nt.nodes.remove(n)
    terms = sorted((n for n in nt.nodes if _is_term(n)), key=lambda n: n.name)
    if not terms:
        remove_poly_clip(mat)
        return
    if _ensure_poly_mix(nt, tileset_uid) is None:
        return
    mode = nt.nodes.get(POLY_MODE)
    for op, sock, dy, out in (("MINIMUM", mode.inputs[0], 0, "Min"),
                              ("MAXIMUM", mode.inputs[1], 120, "Max")):
        def value(t):       # the volumes group has both; a mask one value
            return t.outputs.get(out) or t.outputs[0]

        acc = value(terms[0])
        for t in terms[1:]:
            comb = nt.nodes.new("ShaderNodeMath")
            comb.name = comb.label = f"{t.name[: -len(' Term')]} Combine {op}"
            comb.operation = op
            comb.location = (t.location.x + 200, t.location.y + dy)
            nt.links.new(acc, comb.inputs[0])
            nt.links.new(value(t), comb.inputs[1])
            acc = comb.outputs[0]
        nt.links.new(acc, sock)


def attach_clip(mat, tex_id, uid, image_name, translation, scale) -> bool:
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    from .tileset.native_backend import raster_image
    img = raster_image(image_name)
    if img is None:
        return False
    if img.colorspace_settings.name != "Non-Color":
        img.colorspace_settings.name = "Non-Color"
    nt = mat.node_tree
    nm = _poly_names(uid)
    tex, mp, term = nt.nodes.get(nm["tex"]), nt.nodes.get(nm["map"]), nt.nodes.get(nm["term"])
    if tex is None or mp is None or term is None:
        tileset_uid = tileset_uid_of_mask(uid)
        mix = _ensure_poly_mix(nt, tileset_uid)
        if mix is None:
            return False
        n_terms = sum(1 for n in nt.nodes if _is_term(n))
        x0, y0 = mix.location.x - 1300, mix.location.y - 700 - 160 * n_terms
        uv = nt.nodes.new("ShaderNodeUVMap")
        uv.name = uv.label = nm["uv"]
        uv.uv_map = f"{OVERLAY_UV_PREFIX}{tex_id}"
        uv.location = (x0, y0)
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.name = mp.label = nm["map"]
        mp.vector_type = "POINT"
        mp.location = (x0 + 200, y0)
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.name = tex.label = nm["tex"]
        tex.extension = "EXTEND"
        tex.interpolation = "Linear"
        tex.location = (x0 + 450, y0)
        term = nt.nodes.new("ShaderNodeMath")       # pass-through, the chain's handle
        term.name = term.label = nm["term"]
        term.operation = "ADD"
        term.inputs[1].default_value = 0.0
        term.location = (x0 + 750, y0)
        nt.links.new(uv.outputs["UV"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], tex.inputs["Vector"])
        nt.links.new(tex.outputs["Color"], term.inputs[0])
        relink_clip_chain(mat, tileset_uid)
    uvn = nt.nodes.get(nm["uv"])
    if uvn is not None and uvn.uv_map != f"{OVERLAY_UV_PREFIX}{tex_id}":
        uvn.uv_map = f"{OVERLAY_UV_PREFIX}{tex_id}"
    tex.image = img
    mp.inputs["Location"].default_value = (translation[0], translation[1], 0.0)
    mp.inputs["Scale"].default_value = (scale[0], scale[1], 1.0)
    return True


def detach_clip(mat, uid, keep=False) -> bool:
    """``keep``: the overlay stays, cesium-native is swapping in a finer
    raster; only drop the image. Otherwise the term goes (a stale term would
    bias the MIN chain)."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    if keep:
        tex = nt.nodes.get(_poly_names(uid)["tex"])
        if tex is not None:
            tex.image = None
        return tex is not None
    nodes = [nt.nodes.get(n) for n in _poly_names(uid).values()]
    if not any(nodes):
        return False
    for n in nodes:
        if n is not None:
            nt.nodes.remove(n)
    relink_clip_chain(mat)
    return True


def remove_poly_clip(mat) -> bool:
    """Take the clipping nodes out of a material (clipping switched off)."""
    if mat is None or not getattr(mat, "use_nodes", True) or mat.node_tree is None:
        return False
    nt = mat.node_tree
    mix = nt.nodes.get(POLY_MIX)
    src = mix.inputs[1].links[0].from_socket if mix is not None and mix.inputs[1].links else None
    dst = [lk.to_socket for lk in mix.outputs[0].links] if mix is not None else []
    tagged = [n for n in nt.nodes if n.name.startswith(POLY_TAG)]
    for n in tagged:
        nt.nodes.remove(n)
    if src is not None:
        for s in dst:
            nt.links.new(src, s)
    return bool(tagged)


def _mask_in_use(obj, uid) -> bool:
    root = obj.parent
    cfg = root.get("ogc_clip") if root is not None else None
    return bool(cfg) and uid in list(cfg.get("masks") or [])


def _shader_clipped(obj) -> bool:
    """Mesh tiles with faces; point / splat tiles are clipped by Geometry
    Nodes."""
    return obj.type == "MESH" and len(obj.data.polygons) > 0


def apply_event(obj, ev, alpha_for_uid, order_for_uid=None) -> bool:
    """An ("attach"/"detach") event from the native backend on a tile object. True when a material got new
    nodes (an overlay's first raster on the tile)."""
    if ev[0] == "attach":
        _, key, tid, uid, image, tr, sc = ev
        ids = dict(obj.get("overlay_ids") or {})
        if ids.get(uid) != tid:
            ids[uid] = tid
            obj["overlay_ids"] = ids
        if is_clip_uid(uid):
            if _shader_clipped(obj):
                for m in obj.data.materials:
                    attach_clip(m, tid, uid, image, tr, sc)
            return True
        order = order_for_uid(uid) if order_for_uid is not None else 0
        points = obj.type == "MESH" and not obj.data.polygons
        made = False
        for m in obj.data.materials:
            made |= bool(attach(m, tid, uid, image, tr, sc, alpha_for_uid(uid), order, points, obj))
        if made and is_plane_tile(obj):              # an overlay's nodes made now (no slots): into the alpha
            for m in obj.data.materials:
                plane_alpha(m)
        from . import scatter, water
        if scatter.active():
            scatter.on_attach(obj, uid)
        if water.active():
            water.on_attach(obj, uid)
        return made
    elif ev[0] == "detach":
        uid = ev[3] if len(ev) > 3 else ""
        if is_clip_uid(uid):
            keep = _mask_in_use(obj, uid)
            if not keep:
                ids = dict(obj.get("overlay_ids") or {})
                ids.pop(uid, None)
                obj["overlay_ids"] = ids
            for m in obj.data.materials:
                detach_clip(m, uid, keep)
            return
        for m in obj.data.materials:
            detach(m, uid)
        from . import scatter
        scatter.on_detach(obj, uid)
    return False
