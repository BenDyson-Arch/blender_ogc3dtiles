"""EXT_mesh_gpu_instancing on the fast path (native_mesh): what cesium-native makes of an i3dm tile, and glTF 1.1
content that carries it. The instances' matrices are read from their accessors (floats, normalized integers),
composed with the node's matrix in float64, and handed to Blender relative to the instances' centre."""
from types import SimpleNamespace as NS

import numpy as np

from blender_ogc3dtiles.tileset import native_mesh as nm

YUP4 = nm._YUP_TO_ZUP4
EARTH_T = (4_642_640.3, 1_028_772.6, -4_236_011.9)


def _rot(seed):
    R = np.linalg.qr(np.random.default_rng(seed).standard_normal((3, 3)))[0]
    return R if np.linalg.det(R) > 0 else -R


def _quat(R):
    w = np.sqrt(max(0.0, 1 + R[0, 0] + R[1, 1] + R[2, 2])) / 2
    return [(R[2, 1] - R[1, 2]) / (4 * w), (R[0, 2] - R[2, 0]) / (4 * w), (R[1, 0] - R[0, 1]) / (4 * w), w]


class _Model:
    """Just what native_mesh reads of a cesium-native Model: accessors over one buffer, nodes, meshes, scenes."""

    def __init__(self):
        self.data = bytearray()
        self.accessors, self.buffer_views = [], []
        self.nodes, self.meshes, self.scenes, self.scene = [], [], [], 0

    @property
    def buffers(self):
        return [NS(cesium=NS(data=np.frombuffer(bytes(self.data), np.uint8)))]

    def add(self, arr, ctype, typ, normalized=False):
        arr = np.ascontiguousarray(arr)
        while len(self.data) % 4:
            self.data.append(0)
        self.buffer_views.append(NS(buffer=0, byte_offset=len(self.data), byte_stride=0))
        self.data += arr.tobytes()
        self.accessors.append(NS(component_type=ctype, type=typ, normalized=normalized, count=len(arr),
                                 buffer_view=len(self.buffer_views) - 1, byte_offset=0))
        return len(self.accessors) - 1


def _node(attrs=None, mesh=0, t=None, r=None, s=None, children=()):
    ext = NS(attributes=attrs) if attrs is not None else None
    return NS(matrix=None, translation=t, rotation=r, scale=s, mesh=mesh, children=list(children),
              ext_mesh_gpu_instancing=ext)


def _trs(t, R, s):
    M = np.eye(4)
    M[:3, :3] = R @ np.diag(s)
    M[:3, 3] = t
    return M


def test_trs_matrices_compose_translation_rotation_scale():
    rng = np.random.default_rng(1)
    Rs = [_rot(i) for i in range(5)]
    t = rng.standard_normal((5, 3)) * 100
    s = rng.random((5, 3)) + 0.5
    M = nm.instance_trs_matrices(t, np.array([_quat(R) for R in Rs]), s)
    for i in range(5):
        assert np.allclose(M[i], _trs(t[i], Rs[i], s[i]), atol=1e-12)
    # each attribute is optional
    only_t = nm.instance_trs_matrices(t=t)
    assert np.allclose(only_t[:, :3, :3], np.eye(3)) and np.allclose(only_t[:, :3, 3], t)
    assert np.allclose(nm.instance_trs_matrices(s=s)[2, :3, :3], np.diag(s[2]))
    assert nm.instance_trs_matrices(t=t, s=s[:3]) is None          # counts that differ
    # a quantized rotation, a little off unit length, is renormalised
    q = np.array([_quat(Rs[0])]) * 1.01
    assert np.allclose(nm.instance_trs_matrices(r=q)[0, :3, :3], Rs[0], atol=1e-12)


def test_node_instance_matrices_read_floats_and_normalized_integers():
    m = _Model()
    t = np.array([[1.5, -2.0, 3.25], [10.0, 20.0, 30.0], [0.0, 0.0, 0.0]], np.float32)
    R = [_rot(7), _rot(8), np.eye(3)]
    q = np.array([_quat(x) for x in R])
    q16 = np.round(q * 32767).astype(np.int16)                      # ROTATION as normalized signed shorts
    s8 = np.array([[255, 128, 64], [255, 255, 255], [51, 102, 204]], np.uint8)   # SCALE as normalized bytes
    attrs = {"TRANSLATION": m.add(t, 5126, "VEC3"),
             "ROTATION": m.add(q16, 5122, "VEC4", normalized=True),
             "SCALE": m.add(s8, 5121, "VEC3", normalized=True)}
    M = nm.node_instance_matrices(m, attrs)
    assert M.shape == (3, 4, 4) and M.dtype == np.float64
    for i in range(3):
        assert np.allclose(M[i], _trs(t[i], R[i], s8[i] / 255.0), atol=2e-4)
    assert nm.node_instancing(_node(attrs)) == attrs
    assert nm.node_instancing(_node(None)) is None
    assert nm.node_instancing(_node({"_FEATURE_ID_0": 3})) is None   # ids alone are not instancing


def _tile(m, node_T_kwargs, n=4):
    rng = np.random.default_rng(2)
    t = (rng.standard_normal((n, 3)) * 50).astype(np.float32)
    q = np.array([_quat(_rot(10 + i)) for i in range(n)], np.float32)
    s = (rng.random((n, 3)) + 0.5).astype(np.float32)
    attrs = {"TRANSLATION": m.add(t, 5126, "VEC3"), "ROTATION": m.add(q, 5126, "VEC4"),
             "SCALE": m.add(s, 5126, "VEC3")}
    m.nodes = [_node(None, mesh=None, children=[1], **node_T_kwargs), _node(attrs, mesh=0)]
    m.meshes = [NS(primitives=["box"])]
    m.scenes = [NS(nodes=[0])]
    return t, q, s


def test_instanced_tile_in_blender_axes_with_the_node_matrix():
    m = _Model()
    R0 = _rot(3)
    t, q, s = _tile(m, {"t": list(EARTH_T), "r": _quat(R0), "s": [2.0, 2.0, 2.0]})
    prims = list(nm._iter_primitives(m, with_node=True))
    got = nm._instanced_tile(None, m, prims, read_metadata=False)
    node_T = _trs(EARTH_T, R0, (2.0, 2.0, 2.0))
    for i in range(len(t)):
        local = _trs(t[i], nm.instance_trs_matrices(r=q[i:i + 1])[0, :3, :3], s[i])
        assert np.allclose(got["instance_world"][i], YUP4 @ node_T @ local @ YUP4.T, rtol=0, atol=1e-6)


def _two_part_tile(m, plain=True):
    """Two instanced nodes (4 and 3 instances) under an Earth-sized root, and with ``plain`` a plain node (a
    b3dm beside two i3dm in a composite, which cesium-native merges into one model)."""
    rng = np.random.default_rng(5)
    nodes = [_node(None, mesh=None, children=[1, 2] + ([3] if plain else []), t=list(EARTH_T))]
    for n, mesh in ((4, 0), (3, 1)):
        t = (rng.standard_normal((n, 3)) * 50).astype(np.float32)
        q = np.array([_quat(_rot(20 + i)) for i in range(n)], np.float32)
        nodes.append(_node({"TRANSLATION": m.add(t, 5126, "VEC3"), "ROTATION": m.add(q, 5126, "VEC4")}, mesh=mesh))
    if plain:
        nodes.append(_node(None, mesh=2, t=[10.0, 0.0, -5.0]))
    m.nodes = nodes
    m.meshes = [NS(primitives=["box"]), NS(primitives=["cone"]), NS(primitives=["house", "roof"])]
    m.scenes = [NS(nodes=[0])]


def test_instanced_tile_of_several_parts():
    """Instanced nodes beside plain ones, or several instanced nodes: a part per instanced node, and the plain
    nodes one more part, drawn once by an identity instance. Nothing is instanced: None."""
    m = _Model()
    _two_part_tile(m)
    prims = list(nm._iter_primitives(m, with_node=True))
    got = nm._instanced_tile(None, m, prims, read_metadata=False)
    assert "instance_world" not in got
    by_prim = dict(zip((p for p, _T, _ni in prims), got["prim_part"]))
    box, cone = by_prim["box"], by_prim["cone"]
    assert by_prim["house"] == by_prim["roof"] == got["plain_part"] == 2 and {box, cone} == {0, 1}
    assert len(got["instance_parts"][box]) == 4 and len(got["instance_parts"][cone]) == 3
    assert np.array_equal(got["instance_parts"][2], np.eye(4)[None])
    root = _trs(EARTH_T, np.eye(3), (1, 1, 1))
    assert np.allclose(got["instance_parts"][box][:, :3, 3],
                       (YUP4 @ root @ nm.node_instance_matrices(m, m.nodes[1].ext_mesh_gpu_instancing.attributes)
                        @ YUP4.T)[:, :3, 3], rtol=0, atol=1e-6)
    m2 = _Model()
    _two_part_tile(m2, plain=False)
    got = nm._instanced_tile(None, m2, list(nm._iter_primitives(m2, with_node=True)), False)
    assert sorted(len(w) for w in got["instance_parts"]) == [3, 4] and got["plain_part"] is None
    m.nodes[1].ext_mesh_gpu_instancing = m.nodes[2].ext_mesh_gpu_instancing = None
    assert nm._instanced_tile(None, m, list(nm._iter_primitives(m, with_node=True)), False) is None


def test_instance_cap_counts_every_part(monkeypatch):
    m = _Model()
    _two_part_tile(m)
    prims = list(nm._iter_primitives(m, with_node=True))
    monkeypatch.setattr(nm, "INSTANCES_MAX", 6)
    assert nm._instanced_tile(None, m, prims, False) is False         # 4 + 3 instances
    monkeypatch.setattr(nm, "INSTANCES_MAX", 7)
    assert nm._instanced_tile(None, m, prims, False) is not None


def test_parts_far_from_the_origin_keep_their_place():
    """A tile of three parts 4,600 km from the Earth's centre, each part's vertices off its own origin: each part
    is centred on its own centroid, the object sits at the plain part's centre (that part draws exactly as a
    plain tile would), and every vertex of every instance lands within a hundredth of a millimetre of float64."""
    m = _Model()
    _two_part_tile(m)
    prims = list(nm._iter_primitives(m, with_node=True))
    got = nm._instanced_tile(None, m, prims, read_metadata=False)
    rng = np.random.default_rng(3)
    counts = [len(w) for w in got["instance_parts"]]
    first = np.cumsum([0] + counts)
    sizes, parts_v = (30, 20, 50), []
    for k, n in enumerate(sizes):
        pv = (rng.random((n, 3)) - 0.5) * 8 + (3.0 * k, 40.0, -2.0)
        if k == 2:                                                    # the plain part: already in tile space
            pv = pv + np.array(EARTH_T)[[0, 2, 1]] * (1, -1, 1)
        parts_v.append(pv)
    verts = np.concatenate(parts_v)
    vpart = np.repeat(np.arange(3, dtype=np.int32), sizes)
    p = nm.finalize_payload({"verts": verts, "faces": np.zeros((0, 3), np.int32), "points": False,
                             "materials": [], "instance_parts": got["instance_parts"],
                             "plain_part": got["plain_part"], "vertex_part": vpart}, topology=False, textures=False)
    X, ip, V = p["instance_matrices"], p["instance_part"], p["verts"].astype(np.float64)
    assert X.dtype == np.float32 and X.shape == (8, 4, 4)
    assert list(ip) == [k for k, c in enumerate(counts) for _ in range(c)]
    assert np.array_equal(p["vertex_part"], vpart)
    assert np.abs(X[:, :3, 3]).max() < 1e4
    assert np.array_equal(X[7], np.eye(4, dtype=np.float32))          # the plain part: exact, as a plain tile
    for i in range(8):
        k = ip[i]
        sel = vpart == k
        drawn = (np.c_[V[sel], np.ones(sel.sum())] @ X[i].astype(np.float64).T)[:, :3] + p["offset"]
        W = got["instance_parts"][k][i - first[k]]
        exact = (np.c_[parts_v[k], np.ones(sel.sum())] @ W.T)[:, :3]
        assert np.abs(drawn - exact).max() < 2e-5


def test_parts_without_vertices_are_dropped():
    """A part whose primitives gave no vertex goes with its instances, and the parts after it are numbered on
    (Split to Instances numbers only the groups it finds)."""
    parts = [np.tile(np.eye(4), (2, 1, 1)), np.tile(np.eye(4), (3, 1, 1)), np.eye(4)[None]]
    verts = np.random.default_rng(1).random((10, 3))
    vpart = np.array([0] * 4 + [2] * 6, np.int32)
    got = nm.instance_parts_offsets(verts, vpart, parts)
    assert list(got["instance_part"]) == [0, 0, 1]
    assert list(got["vertex_part"]) == [0] * 4 + [1] * 6
    assert list(got["kept"]) == [True, True, False, False, False, True]


def test_instances_far_from_the_origin_keep_their_place():
    """An instanced tile 4,600 km from the Earth's centre: the vertices go to Blender as float32 relative to the
    prototype's centroid, the instance matrices as float32 relative to the instances' centre, and every vertex of
    every instance lands within a hundredth of a millimetre of where float64 puts it."""
    m = _Model()
    t, q, s = _tile(m, {"t": list(EARTH_T), "r": _quat(_rot(4))}, n=50)
    prims = list(nm._iter_primitives(m, with_node=True))
    world = nm._instanced_tile(None, m, prims, read_metadata=False)["instance_world"]
    rng = np.random.default_rng(9)
    proto = ((rng.random((200, 3)) - 0.5) * 8 + (3.0, 40.0, -2.0)).astype(np.float32)   # off its own origin
    zup = nm.zup_positions(proto, np.eye(4))
    p = nm.finalize_payload({"verts": zup, "faces": np.zeros((0, 3), np.int32), "points": False, "materials": [],
                             "instance_world": world}, topology=False, textures=False)
    assert "instance_world" not in p
    X = p["instance_matrices"]
    assert X.dtype == np.float32 and X.shape == (50, 4, 4)
    assert np.abs(X[:, :3, 3]).max() < 1e4                          # small numbers: the offset carries the rest
    V = p["verts"].astype(np.float64)
    h = np.c_[V, np.ones(len(V))]
    drawn = np.einsum("nij,vj->nvi", X.astype(np.float64), h)[..., :3] + p["offset"]
    exact = np.einsum("nij,vj->nvi", world, np.c_[zup.astype(np.float64), np.ones(len(V))])[..., :3]
    assert np.abs(drawn - exact).max() < 2e-5


def test_instance_feature_ids_explicit_and_implicit():
    """Per-instance feature ids: a ``_FEATURE_ID_0`` instance attribute (glTF 1.1 content), or none at all, when
    the instance index is the id (what cesium-native writes for an i3dm batch table). Without the binding's
    ``Node.ext_instance_features`` (older wheels), the model must use the extension and have exactly one
    property table."""
    m = _Model()
    _tile(m, {}, n=4)
    m.extensions_used = ["EXT_mesh_gpu_instancing", "EXT_instance_features", "EXT_structural_metadata"]
    m.ext_structural_metadata = NS(property_tables=[NS(count=4)])
    node = m.nodes[1]
    attrs = dict(node.ext_mesh_gpu_instancing.attributes)
    ids, table = nm._instance_features(None, m, node, attrs, 4)
    assert table == 0 and ids.tolist() == [0, 1, 2, 3]                 # implicit: the instance index
    attrs["_FEATURE_ID_0"] = m.add(np.array([[3], [3], [1], [0]], np.uint16), 5123, "SCALAR")
    ids, table = nm._instance_features(None, m, node, attrs, 4)
    assert table == 0 and ids.tolist() == [3, 3, 1, 0]
    del attrs["_FEATURE_ID_0"]
    m.ext_structural_metadata = NS(property_tables=[NS(count=5)])      # a row count that is not the instances'
    assert nm._instance_features(None, m, node, attrs, 4) is None
    m.ext_structural_metadata = NS(property_tables=[NS(count=4)])
    m.extensions_used = ["EXT_mesh_gpu_instancing"]                    # no EXT_instance_features: no guess
    assert nm._instance_features(None, m, node, attrs, 4) is None
    # with the node's extension at hand (a binding that exposes it), it decides
    node.ext_instance_features = NS(feature_ids=[NS(attribute=None, property_table=0)])
    assert nm._instance_features(None, m, node, attrs, 4)[0].tolist() == [0, 1, 2, 3]


def test_instance_feature_ids_from_the_node_extension():
    """``Node.ext_instance_features`` names the attribute and the table: the second of two tables, the first
    feature id without a table skipped, and no property-table guess needed."""
    m = _Model()
    _tile(m, {}, n=4)
    m.extensions_used = ["EXT_mesh_gpu_instancing"]
    m.ext_structural_metadata = NS(property_tables=[NS(count=2), NS(count=4)])
    node = m.nodes[1]
    attrs = dict(node.ext_mesh_gpu_instancing.attributes)
    attrs["_FEATURE_ID_0"] = m.add(np.array([[0], [0], [0], [0]], np.uint16), 5123, "SCALAR")
    attrs["_FEATURE_ID_1"] = m.add(np.array([[2], [3], [1], [0]], np.uint16), 5123, "SCALAR")
    node.ext_instance_features = NS(feature_ids=[NS(attribute=0, property_table=None),
                                                 NS(attribute=1, property_table=1)])
    ids, table = nm._instance_features(None, m, node, attrs, 4)
    assert table == 1 and ids.tolist() == [2, 3, 1, 0]
    m.extensions_used = ["EXT_mesh_gpu_instancing", "EXT_instance_features"]
    m.ext_structural_metadata = NS(property_tables=[NS(count=4)])
    node.ext_instance_features = None                                  # the getter finds no extension: no guess
    assert nm._instance_features(None, m, node, attrs, 4) is None
    del node.ext_instance_features                                     # an older wheel: the guess
    assert nm._instance_features(None, m, node, attrs, 4)[0].tolist() == [0, 0, 0, 0]
