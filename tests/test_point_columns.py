"""feature_meta.point_columns: application attributes of point tiles, without the metadata extension."""
import types

import numpy as np

from blender_ogc3dtiles.tileset import feature_meta


def _read(values):
    return lambda model, index, keep_integers=False: values[index]


def _prim(mode, attributes):
    return types.SimpleNamespace(mode=mode, attributes=attributes)


def test_underscore_attribute_is_a_column(monkeypatch):
    monkeypatch.setattr(feature_meta, "_structural", lambda model: None)
    values = {1: np.arange(4, dtype=np.uint16).reshape(-1, 1), 2: np.zeros((4, 2), np.float32), 3: np.zeros((4, 1))}
    prim = _prim(0, {"POSITION": 0, "_INTENSITY": 1, "_CESIUMOVERLAY_0": 2, "_BATCHID": 3})
    columns = feature_meta.point_columns(object(), prim, 4, _read(values))
    assert list(columns) == ["intensity"]
    assert columns["intensity"][0].tolist() == [0, 1, 2, 3]


def test_mesh_attributes_are_left_alone(monkeypatch):
    monkeypatch.setattr(feature_meta, "_structural", lambda model: None)
    prim = _prim(4, {"_INTENSITY": 1})
    assert feature_meta.point_columns(object(), prim, 4, _read({1: np.zeros((4, 1))})) == {}


def test_robust_range_ignores_rare_huge_values():
    registry = feature_meta.ColumnRegistry() if hasattr(feature_meta, "ColumnRegistry") else type(feature_meta.REGISTRY)()
    values = np.r_[np.linspace(100.0, 200.0, 2000), [65535.0]]
    registry.note_range("intensity", values, robust=True)
    assert registry.get("intensity").hi < 300.0


def test_byte_attribute_with_few_values_is_a_class_column(monkeypatch):
    """A LiDAR classification byte gets palette codes; 16-bit intensity stays a number."""
    monkeypatch.setattr(feature_meta, "_structural", lambda model: None)
    registry = type(feature_meta.REGISTRY)()
    values = {1: np.array([2, 5, 6, 2], np.uint8).reshape(-1, 1),
              2: np.array([10, 20, 30, 40], np.float32).reshape(-1, 1)}
    prim = _prim(0, {"_CLASSIFICATION": 1, "_INTENSITY": 2})
    columns = feature_meta.point_columns(object(), prim, 4, _read(values))
    out = feature_meta.vertex_columns([(4, columns)], 4, registry)
    assert registry.get("classification").kind == "class"
    assert registry.get("intensity").kind == "number"
    assert out[feature_meta.attribute_name("classification")].tolist() == [3, 6, 7, 3]   # code = value + 1
    assert dict(registry.classes("classification")) == {"2 Ground": 3, "5 High vegetation": 6, "6 Building": 7}


def test_user_defined_las_classes_keep_their_number(monkeypatch):
    monkeypatch.setattr(feature_meta, "_structural", lambda model: None)
    registry = type(feature_meta.REGISTRY)()
    prim = _prim(0, {"_CLASSIFICATION": 1})
    columns = feature_meta.point_columns(object(), prim, 2, _read({1: np.array([[64], [9]], np.uint8)}))
    feature_meta.vertex_columns([(2, columns)], 2, registry)
    assert dict(registry.classes("classification")) == {"9 Water": 10, "64": 65}


def test_tile_level_and_error_are_number_columns():
    from blender_ogc3dtiles.tileset import feature_meta
    registry = feature_meta.Registry()
    root = feature_meta.note_tile(0, 512.0, registry=registry)
    leaf = feature_meta.note_tile(9, 0.0, registry=registry)          # leaves declare no error
    assert (root[feature_meta.TILE_LEVEL], root[feature_meta.TILE_ERROR]) == (0.0, 9.0)
    assert leaf[feature_meta.TILE_ERROR] == -10.0
    columns = {name: (kind, lo, hi) for name, kind, lo, hi, _n in registry.columns()}
    assert columns[feature_meta.TILE_LEVEL] == ("number", 0.0, 9.0)
    assert columns[feature_meta.TILE_ERROR] == ("number", -10.0, 9.0)
    assert feature_meta.tile_values(3, float("inf"))[feature_meta.TILE_ERROR] == -10.0
    # a palette class per tile, the same one whenever that tile comes back
    a = feature_meta.note_tile(4, 2.0, "tiles/a.glb", registry)[feature_meta.TILE_RANDOM]
    again = feature_meta.note_tile(4, 2.0, "tiles/a.glb", registry)[feature_meta.TILE_RANDOM]
    assert a == again and 1 <= a <= feature_meta.TILE_COLORS + 1
    assert dict((n, k) for n, k, *_ in registry.columns())[feature_meta.TILE_RANDOM] == "class"


def test_unit_colors_one_pass_matches_the_old_conversion():
    import numpy as np
    from blender_ogc3dtiles.tileset.native_mesh import unit_colors
    rng = np.random.default_rng(1)
    for dtype, top in ((np.uint8, 255), (np.uint16, 65535)):
        for k in (3, 4):
            a = rng.integers(0, top + 1, (500, k)).astype(dtype)
            old = a.astype(np.float32) / float(top)
            if k == 3:
                old = np.concatenate([old, np.ones((len(old), 1), np.float32)], axis=1)
            old = np.clip(old, 0.0, 1.0).astype(np.float32)
            new = unit_colors(a)
            assert new.dtype == np.float32 and new.shape == (500, 4) and new.flags.c_contiguous
            assert np.array_equal(new, old)
    f = np.array([[-0.5, 0.25, 2.0], [0.0, 1.0, 0.5]], np.float32)
    assert np.array_equal(unit_colors(f), np.array([[0.0, 0.25, 1.0, 1.0], [0.0, 1.0, 0.5, 1.0]], np.float32))
    assert unit_colors(np.zeros((3, 2), np.uint8)) is None          # not a colour
    assert unit_colors(np.zeros((3, 3), np.int8)) is None           # signed: the slower way reads it
    assert unit_colors(a[::2]).shape == (250, 4)                    # a view with a stride
