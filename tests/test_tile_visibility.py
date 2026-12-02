"""Tiles hidden by the eye, Disable in Renders written late, and tiles given back to the pool (io)."""
import types

import pytest

from blender_ogc3dtiles import io


class Obj:
    """What io reads and writes of a Blender object."""

    def __init__(self, name, layers=("vl",), modifiers=(), kind="MESH"):
        self.name, self.type, self.modifiers = name, kind, list(modifiers)
        self.hide_viewport = self.hide_render = False
        self.layers, self.eye, self.props = set(layers), {}, {io.SINGLE_PROP: True}
        self.parent, self.data = object(), None

    def hide_get(self, view_layer=None):
        if view_layer not in self.layers:
            raise RuntimeError("not in the view layer")
        return self.eye.get(view_layer, False)

    def hide_set(self, state, view_layer=None):
        self.hide_get(view_layer)
        self.eye[view_layer] = bool(state)

    def get(self, key, default=None):
        return self.props.get(key, default)

    def keys(self):
        return list(self.props)

    def __contains__(self, key):
        return key in self.props

    def __getitem__(self, key):
        return self.props[key]

    def __setitem__(self, key, value):
        self.props[key] = value

    def __delitem__(self, key):
        del self.props[key]


class Store(dict):
    def get(self, name, default=None):          # bpy.data.objects.get: by the name the object has now
        return next((o for o in self.values() if o.name == name), default)

    def __iter__(self):                         # bpy.data.objects: the objects, not their names
        return iter(list(self.values()))


@pytest.fixture
def scene(monkeypatch):
    objs = Store()
    monkeypatch.setattr(io.bpy, "data", types.SimpleNamespace(objects=objs), raising=False)
    monkeypatch.setattr(io, "_layers", lambda: ["vl"])
    monkeypatch.setattr(io, "FAST", {"pool": True, "eye": True})
    monkeypatch.setattr(io, "POINT_MODS_FOLLOW", [True])
    monkeypatch.setattr(io, "_render_pending", {})
    monkeypatch.setattr(io, "RENDER_NOW", [False])
    monkeypatch.setattr(io, "REBUILD_DUE", [False])
    monkeypatch.setattr(io, "_OBJECTS", {})
    return objs


def add(objs, *args, **kw):
    o = Obj(*args, **kw)
    objs[o.name] = o
    return o


def test_a_mesh_tile_is_hidden_by_the_eye_and_renders_follow_late(scene):
    o = add(scene, "a")
    io.set_tile_visible("a", False)
    assert o.eye == {"vl": True} and not o.hide_viewport
    assert not o.hide_render and io.render_visibility_pending() == 1    # kept for later
    assert not io.REBUILD_DUE[0]                                        # nothing Blender rebuilds its relations for
    assert io.flush_render_visibility() == 1 and o.hide_render
    assert io.render_visibility_pending() == 0
    io.set_tile_visible("a", True)
    assert o.eye == {"vl": False} and not o.hide_viewport
    assert io.render_visibility_pending() == 1 and o.hide_render        # shown in the viewport first
    io.flush_render_visibility()
    assert not o.hide_render


def test_shown_again_before_the_flush_owes_nothing(scene):
    o = add(scene, "a")
    io.set_tile_visible("a", False)
    io.set_tile_visible("a", True)
    assert io.render_visibility_pending() == 0 and not o.hide_render


def test_while_a_render_waits_hide_render_is_written_at_once(scene):
    o = add(scene, "a")
    io.RENDER_NOW[0] = True
    io.set_tile_visible("a", False)
    assert o.hide_render and o.eye == {"vl": True} and io.render_visibility_pending() == 0


def test_objects_with_modifiers_keep_hide_viewport(scene):
    o = add(scene, "points", modifiers=["Points"])
    io.set_tile_visible("points", False)
    assert o.hide_viewport and o.hide_render and o.eye.get("vl", False) is False
    assert io.REBUILD_DUE[0] and io.render_visibility_pending() == 0
    io.set_tile_visible("points", True)
    assert not o.hide_viewport and not o.hide_render


def test_a_tile_in_no_view_layer_is_hidden_the_old_way(scene):
    o = add(scene, "a", layers=())
    io.set_tile_visible("a", False)
    assert o.hide_viewport and o.hide_render


def test_a_tile_hidden_the_old_way_is_shown_whatever_hid_it(scene):
    o = add(scene, "a")
    o.hide_viewport = o.hide_render = True          # a file saved by an earlier version
    io.set_tile_visible("a", True)
    assert not o.hide_viewport and not o.hide_render and o.eye.get("vl", False) is False
    o.modifiers.append("Geometry")                  # hidden by the eye, then given a modifier
    o.eye["vl"] = True
    io.set_tile_visible("a", True)
    assert o.eye == {"vl": False} and not o.hide_viewport


def test_every_view_layer_of_the_scene(scene, monkeypatch):
    monkeypatch.setattr(io, "_layers", lambda: ["vl", "other"])
    o = add(scene, "a", layers=("vl", "other"))
    io.set_tile_visible("a", False)
    assert o.eye == {"vl": True, "other": True}


def test_preference_off_is_the_old_behaviour(scene):
    io.FAST["eye"] = False
    o = add(scene, "a")
    io.set_tile_visible("a", False)
    assert o.hide_viewport and o.hide_render and not o.eye.get("vl", False)


def test_alt_h_is_undone(scene):
    a, b = add(scene, "a"), add(scene, "b")
    io.set_tile_visible("a", False)
    io.set_tile_visible("b", False)
    a.eye["vl"] = False                              # Alt+H
    assert io.audit_hidden(["a", "b", "gone"]) == 1 and a.eye["vl"] and b.eye["vl"]
    assert io.tile_hidden(a)


# ── the pool ──────────────────────────────────────────────────────────────────
class Coll(list):
    def get(self, name, default=None):
        return next((x for x in self if getattr(x, "name", None) == name), default)


def pool_tile(objs, name, key, nodes=4, links=3):
    img = types.SimpleNamespace(packed_file=object(), packed=[], freed=0, users=1)
    img.pack = lambda data=None, data_len=0: img.packed.append(bytes(data))
    img.buffers_free = lambda: setattr(img, "freed", img.freed + 1)
    tex = types.SimpleNamespace(name=io.TILE_TEX, image=img, type="TEX_IMAGE")
    nt = types.SimpleNamespace(nodes=Coll([tex] + [types.SimpleNamespace(name=f"n{i}", type="MATH") for i in range(nodes - 1)]),
                               links=list(range(links)))
    mat = types.SimpleNamespace(node_tree=nt, use_backface_culling=False, users=1,
                                get=lambda k, d=None: d)
    me = types.SimpleNamespace(materials=[mat], cleared=0, keys=lambda: [], users=1)
    me.clear_geometry = lambda: setattr(me, "cleared", me.cleared + 1)
    o = add(objs, name)
    o.data = me
    o.props.update({"tile_url": "u/" + name, io.POOL_KEY: key, io.POOL_SIG: io._pool_signature(o, [mat])})
    return o, me, mat, img


@pytest.fixture
def pool(scene, monkeypatch):
    monkeypatch.setattr(io, "_toggle_sig", lambda _scene: 42)
    monkeypatch.setattr(io, "MAT_TEMPLATES", {"root|42|10|": "OGC3D Template"})
    monkeypatch.setattr(io, "_POOL", {})
    monkeypatch.setattr(io, "_RESERVE", {})
    return scene


def test_a_tile_as_built_goes_back_to_the_pool(pool):
    o, me, _mat, img = pool_tile(pool, "t1", "root|42|10|")
    left = io.pool_recycle([("t1", ["m", "i", "mat"])], None)
    assert left == []
    assert me.cleared == 1 and img.freed == 1 and len(img.packed) == 1      # emptied: one pixel left
    assert o.keys() == [io.POOL_PROP] and "tile_url" not in o                # no tool takes it for a tile
    assert o.name.startswith(io.POOL_NAME + " ") and io._POOL["root|42|10|"] == [o.name]   # a name of its own
    assert "t1" not in io._OBJECTS and io.tile_object("t1") is None                         # the tile's name is gone
    assert o.eye == {"vl": True} and io.render_visibility_pending() == 0    # empty: nothing to render


def test_a_tile_something_changed_is_deleted_as_before(pool):
    key = "root|42|10|"
    pool_tile(pool, "nodes", key)[2].node_tree.nodes.append(types.SimpleNamespace(name="more", type="MATH"))
    pool_tile(pool, "modifier", key)[0].modifiers.append("Geometry")
    pool_tile(pool, "old settings", "root|41|10|")
    add(pool, "not from the pool")
    records = [(n, []) for n in ("nodes", "modifier", "old settings", "not from the pool", "gone")]
    assert io.pool_recycle(records, None) == records
    assert io._POOL.get(key, []) == []


def test_pool_off_deletes_everything(pool):
    io.FAST["pool"] = False
    pool_tile(pool, "t1", "root|42|10|")
    assert io.pool_recycle([("t1", [])], None) == [("t1", [])]


def test_the_pool_is_bounded(pool, monkeypatch):
    monkeypatch.setattr(io, "POOL_MAX", 1)
    pool_tile(pool, "t1", "root|42|10|")
    pool_tile(pool, "t2", "root|42|10|")
    assert io.pool_recycle([("t1", []), ("t2", [])], None) == [("t2", [])]


def test_a_tile_with_two_materials_goes_back_when_both_templates_are_there(pool):
    o, me, mat, img = pool_tile(pool, "t2", "root|42|10|\nroot|42|00|")
    assert io.pool_recycle([("t2", [])], None) == [("t2", [])]           # the second key has no template
    io.MAT_TEMPLATES["root|42|00|"] = "OGC3D Template.001"
    me.materials.append(mat)
    o[io.POOL_SIG] = io._pool_signature(o, me.materials)
    assert io.pool_recycle([("t2", [])], None) == [] and img.freed == 2


def test_objects_by_name_are_remembered_until_they_go(scene):
    a = add(scene, "a")
    assert io.tile_object("a") is a and io._OBJECTS == {"a": a}
    del scene["a"]
    assert io.tile_object("a") is a                  # still there for Blender: no second lookup
    a.name = "renamed"                               # renamed: the name is looked up again, and is gone
    assert io.tile_object("a") is None and "a" not in io._OBJECTS

    class Gone:
        @property
        def name(self):
            raise ReferenceError("StructRNA of type Object has been removed")
    io._OBJECTS["b"] = Gone()
    b = add(scene, "b")
    assert io.tile_object("b") is b
    assert io.tile_object("") is None


def test_preference_turned_off_mid_stream_still_shows_eye_hidden_tiles(scene):
    o = add(scene, "a")
    io.set_tile_visible("a", False)                 # hidden by the eye
    io.FAST["eye"] = False                          # the Tile pool preference turned off
    io.set_tile_visible("a", True)
    assert o.eye == {"vl": False} and not o.hide_viewport


def test_a_tile_whose_data_the_user_shares_is_not_recycled(pool):
    key = "root|42|10|"
    pool_tile(pool, "alt d", key)[1].users = 2      # Alt+D: the mesh is shared
    pool_tile(pool, "shift d", key)[3].users = 2    # Shift+D: the image is shared
    records = [("alt d", []), ("shift d", [])]
    assert io.pool_recycle(records, None) == records


def test_a_parked_tile_stays_out_of_the_depsgraph_until_it_is_shown(scene):
    o = add(scene, "a")
    io.set_tile_visible("a", False)
    io.flush_render_visibility()                     # long hidden: Disable in Renders has caught up
    o.hide_viewport = True                           # parked by the stream (ui._park_tiles): the eye stays
    io.REBUILD_DUE[0] = False
    io._set_hidden(o, True, ["vl"], render=False)    # hidden again, or given back to the pool: no write
    assert o.hide_viewport and o.eye == {"vl": True} and not io.REBUILD_DUE[0]
    io.set_tile_visible("a", True)
    assert not o.hide_viewport and o.eye == {"vl": False} and io.REBUILD_DUE[0]


def test_pool_objects_beyond_the_ready_ones_are_parked_and_come_back_in_batches(pool, monkeypatch):
    monkeypatch.setattr(io, "POOL_READY", 2)
    key = "root|42|10|"
    for n in range(5):
        pool_tile(pool, f"t{n}", key)
    assert io.pool_recycle([(f"t{n}", []) for n in range(5)], None) == []
    waiting = list(io._POOL[key])
    assert io.pool_park() == 3 and io._POOL[key] == waiting[3:] and io._RESERVE[key] == waiting[:3]
    assert all(io.tile_object(n).hide_viewport for n in waiting[:3]) and io.REBUILD_DUE[0]
    assert io.pool_park() == 0
    io._POOL[key].clear()
    assert io._pool_unpark(key, 2) == 2 and len(io._POOL[key]) == 2 and len(io._RESERVE[key]) == 1
    assert not any(io.tile_object(n).hide_viewport for n in io._POOL[key])


def test_a_parked_tile_given_back_waits_parked(pool):
    o, _me, _mat, _img = pool_tile(pool, "t1", "root|42|10|")
    o.eye["vl"] = True
    o.hide_viewport = True
    assert io.pool_recycle([("t1", [])], None) == []
    assert io._RESERVE["root|42|10|"] == [o.name] and io._POOL["root|42|10|"] == [] and o.hide_viewport


def test_the_pool_bound_counts_the_parked_ones(pool, monkeypatch):
    monkeypatch.setattr(io, "POOL_MAX", 1)
    io._RESERVE["root|42|10|"] = ["tile 99"]
    pool_tile(pool, "t1", "root|42|10|")
    assert io.pool_recycle([("t1", [])], None) == [("t1", [])]


def test_template_keys_tell_textured_from_plain_and_carry_the_overlays(monkeypatch):
    monkeypatch.setattr(io, "_toggle_sig", lambda _scene: 42)
    scene = types.SimpleNamespace(ogc3dtiles=types.SimpleNamespace())
    root = Obj("root")
    mp = {"double_sided": True}
    textured = io.template_key(scene, root, {**mp, "image": 0}, True, {})
    plain = io.template_key(scene, root, mp, None, {})
    assert textured == "root|42|10||" and plain == "root|42|10||" + io.PLAIN
    assert io.template_key(scene, root, {**mp, "image": 0}, None, {}) is None     # a texture that could not be read
    assert io.template_key(scene, root, {**mp, "normal": 1}, None, {}) is None    # maps without a base texture
    # vertex colours: a template of its own (the material multiplies them in), textured or not
    vc = {"colors": [[1, 1, 1, 1]] * 3, "verts": [[0, 0, 0]] * 3}
    assert io.template_key(scene, root, mp, None, vc) == "root|42|10|v|" + io.PLAIN
    assert io.template_key(scene, root, {**mp, "image": 0}, True, vc) == "root|42|10|v|"
    assert io.template_key(scene, root, mp, None, {"colors": [[1, 1, 1, 1]], "verts": [[0, 0, 0]] * 3}) == plain   # not one per vertex: unused
    # tiles with features, and the display modes: the same material as their tileset's other tiles
    assert io.template_key(scene, root, {**mp, "image": 0}, True, {"features": {"table": {}}}) == textured
    for mode in ("read_metadata", "meta_color", "xray", "shadeless", "auto_relight"):
        on = types.SimpleNamespace(ogc3dtiles=types.SimpleNamespace(**{mode: True}))
        assert io.template_key(on, root, {**mp, "image": 0}, True, {}) == textured, mode
    projected = types.SimpleNamespace(ogc3dtiles=types.SimpleNamespace(voxel_display="PROJECT"))
    assert io.template_key(projected, root, {**mp, "image": 0}, True, {}) is None
    for kind in ("points", "splats", "voxel", "texels"):
        assert io.template_key(scene, root, {**mp, "image": 0}, True, {kind: True}) is None, kind
    root[io.SLOTS_PROP] = "ov_1:0,ov_2:1"                                         # the tileset has two overlays
    with_overlays = io.template_key(scene, root, {**mp, "image": 0}, True, {})
    assert with_overlays == "root|42|10||ov_1:0,ov_2:1" and "|42|" in with_overlays
    assert io._pool_templates(with_overlays + "\n" + plain + io.POOL_UNDER + "Empty") == [with_overlays, plain]


# ── pool objects that carry modifiers: point tiles, clipped tiles ────────────────────────────────────────────
class Mods(list):
    def get(self, name, default=None):
        return next((m for m in self if m.name == name), default)


def modifier(name, group=True, kind="NODES"):
    return types.SimpleNamespace(name=name, type=kind, node_group=object() if group else None, show_viewport=True)


def point_tile(objs, name, key="points|root|42|", mods=("Points",)):
    nt = types.SimpleNamespace(nodes=Coll([types.SimpleNamespace(name="attr", type="ATTRIBUTE")]), links=[0])
    mat = types.SimpleNamespace(node_tree=nt, use_backface_culling=False, users=1,
                                get=lambda k, d=None: key if k == io.TEMPLATE_KEY else d)
    me = types.SimpleNamespace(materials=[mat], cleared=0, keys=lambda: [], users=1)
    me.clear_geometry = lambda: setattr(me, "cleared", me.cleared + 1)
    o = add(objs, name)
    o.data, o.modifiers = me, Mods(modifier(m) for m in mods)
    o.props.update({"tile_url": "u/" + name, io.POOL_KEY: key, io.POOL_SIG: io._pool_signature(o, [mat])})
    return o, me, mat


def test_a_point_tile_from_the_pool_is_hidden_by_the_eye_its_modifiers_off(pool):
    o, _me, _mat = point_tile(pool, "p", mods=("Points", "OGC3D Clip"))
    io.set_tile_visible("p", False)
    assert o.eye == {"vl": True} and not o.hide_viewport and not io.REBUILD_DUE[0]
    assert [m.show_viewport for m in o.modifiers] == [False, False]     # hidden by the eye it would stay evaluated
    io.set_tile_visible("p", True)
    assert o.eye == {"vl": False} and [m.show_viewport for m in o.modifiers] == [True, True]


def test_a_hidden_point_tile_is_shown_with_its_modifiers_on_after_the_pool_is_turned_off(pool):
    o = point_tile(pool, "p")[0]
    o.modifiers.append(modifier("Decimate"))         # the user's own, switched off by the user
    o.modifiers[1].show_viewport = False
    io.set_tile_visible("p", False)
    assert not o.modifiers[0].show_viewport
    io.FAST["eye"] = io.FAST["pool"] = False         # Preferences > Developer > Tile pool, mid-stream
    io.set_tile_visible("p", True)
    assert o.modifiers[0].show_viewport and not o.hide_viewport and o.eye == {"vl": False}
    assert not o.modifiers[1].show_viewport          # not the pool's: left as the user set it
    io.set_tile_visible("p", False)
    assert o.hide_viewport and o.modifiers[0].show_viewport              # the old way: out of the depsgraph


def test_point_modifiers_stay_on_when_the_groups_do_not_follow_the_view(pool, monkeypatch):
    props = types.SimpleNamespace(point_radius_mode="AUTO", point_display="POINTS")
    assert not io.points_follow_view(props) and io.points_follow_view(types.SimpleNamespace())
    assert io.points_follow_view(types.SimpleNamespace(point_radius_mode="UNIFORM", point_display="DISCS"))
    monkeypatch.setattr(io, "POINT_MODS_FOLLOW", [False])
    o = point_tile(pool, "p")[0]
    io.set_tile_visible("p", False)
    assert o.eye == {"vl": True} and o.modifiers[0].show_viewport         # shown again for nothing
    props.point_radius_mode = "ADAPTIVE"                                   # the setting changes while it is hidden
    assert io.sync_point_mods(types.SimpleNamespace(ogc3dtiles=props)) == 1
    assert io.POINT_MODS_FOLLOW[0] and not o.modifiers[0].show_viewport


def test_a_clipped_mesh_tile_from_the_pool_keeps_its_modifier_on(pool):
    o = pool_tile(pool, "c", "root|42|10|")[0]
    o.modifiers = Mods([modifier("OGC3D Clip")])
    io.set_tile_visible("c", False)
    assert o.eye == {"vl": True} and not o.hide_viewport and o.modifiers[0].show_viewport


def test_shared_geometry_nodes_on_a_pool_tile_are_off_while_the_eye_hides_it(pool, monkeypatch):
    # a mesh: its clip group stays on (evaluated only when a clip volume moves), the user's graph does not
    o = pool_tile(pool, "g", "root|42|10|")[0]
    o.modifiers = Mods([modifier(io.SHARED_MOD), modifier("OGC3D Clip")])
    assert io._pool_mods_ok(o, False) and not io._pool_mods_ok(o, True)
    io.set_tile_visible("g", False)
    assert o.eye == {"vl": True} and not o.hide_viewport
    assert [m.show_viewport for m in o.modifiers] == [False, True]
    io.set_tile_visible("g", True)
    assert [m.show_viewport for m in o.modifiers] == [True, True]
    # points whose sizes do not follow the view: Points stays on, the graph is still switched off
    monkeypatch.setattr(io, "POINT_MODS_FOLLOW", [False])
    p = point_tile(pool, "p", mods=(io.SHARED_MOD, "Points"))[0]
    assert io._pool_mods_ok(p, True)
    io.set_tile_visible("p", False)
    assert [m.show_viewport for m in p.modifiers] == [False, True]
    io.set_tile_visible("p", True)
    assert [m.show_viewport for m in p.modifiers] == [True, True]
    assert io._pool_ok(types.SimpleNamespace(ogc3dtiles=types.SimpleNamespace(tile_geometry=True)), None)


def test_a_pool_tile_with_extra_maps_has_their_images_and_gives_them_back(pool):
    key = "root|42|10|nm|"
    assert io._has_maps(key) and io._has_maps("root|42|10|e|slots") and not io._has_maps("root|42|10||")
    assert not io._has_maps("root|42|10|v|") and not io._has_maps("points|root|42|")
    io.MAT_TEMPLATES[key] = "OGC3D Template"
    o, _me, mat, img = pool_tile(pool, "t", key)
    mat.get = lambda k, d=None: key if k == io.TEMPLATE_KEY else d
    maps = []
    for kind in ("normal", "mr"):
        im = types.SimpleNamespace(packed_file=object(), packed=[], freed=0, users=1)
        im.pack = lambda data=None, data_len=0, im=im: im.packed.append(bytes(data))
        im.buffers_free = lambda im=im: setattr(im, "freed", im.freed + 1)
        mat.node_tree.nodes.append(types.SimpleNamespace(name=io.MAP_NODE[kind], image=im, type="TEX_IMAGE"))
        maps.append(im)
    o.props[io.POOL_SIG] = io._pool_signature(o, [mat])
    assert io._pool_maps(mat) == {"normal": maps[0], "mr": maps[1]}
    assert io._pool_parts(o) is not None
    maps[1].packed_file = None                       # (Unpack Resources): not as the pool made it
    assert io._pool_parts(o) is None
    maps[1].packed_file = object()
    assert io.pool_recycle([("t", [])], None) == []
    assert img.freed == 1 and [im.freed for im in maps] == [1, 1] and all(len(im.packed) == 1 for im in maps)


def test_map_factors_are_written_only_when_they_differ():
    class Sock:
        def __init__(self, v):
            self.v, self.writes = v, 0

        @property
        def default_value(self):
            return self.v

        @default_value.setter
        def default_value(self, v):
            self.v, self.writes = v, self.writes + 1

    strength, rough, metal, emit = Sock(1.0), Sock(1.0), Sock(0.25), Sock((1.0, 1.0, 1.0, 1.0))
    img = types.SimpleNamespace(name="own")
    nodes = Coll([types.SimpleNamespace(name=io.NORMAL_MAP, inputs={"Strength": strength}),
                  types.SimpleNamespace(name=io.MR_ROUGH, inputs=[None, rough]),
                  types.SimpleNamespace(name=io.MR_METAL, inputs=[None, metal]),
                  types.SimpleNamespace(name=io.EMIT_FACTOR, inputs=[None] * 7 + [emit]),
                  types.SimpleNamespace(name=io.MAP_NODE["normal"], image=img)])
    nt = types.SimpleNamespace(nodes=nodes)
    io._set_map_values(nt, {"normal_scale": 1.0, "roughness": 1.0, "metallic": 0.25}, None)
    assert [s.writes for s in (strength, rough, metal, emit)] == [0, 0, 0, 0]
    assert nodes[4].image is img                     # None: a pool object's own images stay
    io._set_map_values(nt, {"normal_scale": 0.5, "roughness": 0.3, "metallic": 0.25, "emissive_factor": (0, 0, 0)}, None)
    assert [s.writes for s in (strength, rough, metal, emit)] == [1, 1, 0, 1] and emit.v == (0.0, 0.0, 0.0, 1.0)
    other = types.SimpleNamespace(name="other")
    io._set_map_values(nt, {}, {"normal": other})
    assert nodes[4].image is other


def test_a_point_tile_built_the_long_way_keeps_hide_viewport(pool):
    o = point_tile(pool, "p")[0]
    del o[io.POOL_KEY]
    io.set_tile_visible("p", False)
    assert o.hide_viewport and o.modifiers[0].show_viewport


def test_point_and_clipped_tiles_go_back_to_the_pool_with_their_modifiers(pool):
    io.MAT_TEMPLATES["points|root|42|"] = "OGC3D Template.001"
    o, me, _mat = point_tile(pool, "p")
    assert io.pool_recycle([("p", [])], None) == [] and me.cleared == 1
    assert io._POOL["points|root|42|"] == [o.name] and [m.name for m in o.modifiers] == ["Points"]
    assert o.eye == {"vl": True} and not o.modifiers[0].show_viewport      # waits hidden, not evaluated
    c = pool_tile(pool, "c", "root|42|10|")[0]
    c.modifiers = Mods([modifier("OGC3D Clip")])
    c[io.POOL_SIG] = io._pool_signature(c, c.data.materials)
    assert io.pool_recycle([("c", [])], None) == []


def test_modifiers_that_are_not_the_pools_keep_a_tile_out(pool):
    io.MAT_TEMPLATES["points|root|42|"] = "OGC3D Template.001"
    for name, mods in (("user", ("Points", "Decimate")), ("none", ()), ("clip only", ("OGC3D Clip",))):
        o = point_tile(pool, name, mods=mods)[0]
        assert io._pool_parts(o) is None, name
    o = point_tile(pool, "no group")[0]
    o.modifiers[0].node_group = None
    assert io._pool_parts(o) is None
    m = pool_tile(pool, "mesh with Points", "root|42|10|")[0]
    m.modifiers = Mods([modifier("Points")])
    assert io._pool_parts(m) is None
    later = point_tile(pool, "later")[0]             # a modifier added after the tile was built
    later.modifiers.append(modifier("OGC3D Clip"))
    assert io.pool_recycle([("later", [])], None) == [("later", [])]


def test_a_splat_tile_from_the_pool_keeps_its_modifier_on_and_goes_back(pool):
    key = "points|splats|root|42|"
    io.MAT_TEMPLATES[key] = "OGC3D Template.002"
    o, me, _mat = point_tile(pool, "s", key=key, mods=("Splats",))
    assert io._pool_parts(o) is not None
    io.set_tile_visible("s", False)
    assert o.eye == {"vl": True} and not o.hide_viewport and o.modifiers[0].show_viewport   # nothing writes its group
    assert io.pool_recycle([("s", [])], None) == [] and io._POOL[key] == [o.name]
    assert io._pool_parts(point_tile(pool, "both", key=key, mods=("Splats", "Decimate"))[0]) is None


def test_a_point_template_key_ends_like_the_others(pool, monkeypatch):
    monkeypatch.setattr(io, "addon_pref", lambda _name, default=None: default)
    scene = types.SimpleNamespace(ogc3dtiles=types.SimpleNamespace())
    root = types.SimpleNamespace(name="root")
    key = io.point_template_key(scene, root, {"points": True, "colors": [1]}, False)
    assert key == "points|root|42|" and "|42|" in key                    # pool_recycle looks for "|signature|"
    # a classified cloud (columns of metadata), with colours or without: the same material
    assert io.point_template_key(scene, root, {"points": True, "colors": [1], "vertex_columns": {"c": 1}}, False) == key
    assert io.point_template_key(scene, root, {"points": True, "vertex_columns": {"c": 1}}, False) == key
    assert io.point_template_key(scene, root, {"points": True}, False) is None           # nothing to colour it by
    assert io.point_template_key(scene, root, {"points": True, "colors": [1], "overlay_uvs": {0: 1}}, False) is None
    assert io.POOL_MATERIALS >= 12


def test_a_tiles_root_is_found_under_a_dataset_empty_and_never_is_the_globe(monkeypatch):
    class O:
        def __init__(self, parent=None, **props):
            self.parent, self.props = parent, props

        def get(self, k, d=None):
            return self.props.get(k, d)

        def __contains__(self, k):
            return k in self.props

    globe = O(ogc3dtiles_globe=True)
    root = O(globe, ogc3dtiles_root=True)
    empty = O(root, ogc3dtiles_dataset="u")
    direct, under = O(root, tile_url="a"), O(empty, tile_url="b")
    assert io.tile_root(direct) is root and io.tile_root(under) is root
    assert io.tile_root(empty) is root and io.tile_root(root) is globe      # (a root is no tile)
    other = O(O(globe, ogc3dtiles_root=True), tile_url="c")
    monkeypatch.setattr(io.bpy, "data", types.SimpleNamespace(objects=[globe, root, empty, direct, under, other]),
                        raising=False)
    assert io.tileset_tiles(root) == [direct, under]             # the ones under a dataset's Empty too
