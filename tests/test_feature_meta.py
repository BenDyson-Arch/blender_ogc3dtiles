"""feature_meta: table rows to per-vertex attributes, shared class codes."""
import json

import numpy as np

from blender_ogc3dtiles.tileset import feature_meta as fm


class _Acc:
    def __init__(self, vals):
        self.vals = vals

    def __getitem__(self, i):
        if isinstance(self.vals, str):
            raise TypeError(self.vals)
        return self.vals[i]


class _Table:
    def __init__(self, cols):
        self.properties = {k: None for k in cols}
        self.count = max(len(v) for v in cols.values() if not isinstance(v, str))
        self.cols = cols


class _Cs:
    class gltf:
        @staticmethod
        def PropertyTableView(_model, table):
            return {k: _Acc(v) for k, v in table.cols.items()}


class _Model:
    def __init__(self, *tables):
        class Ext:
            property_tables = list(tables)
        self.ext_structural_metadata = Ext()


def _combine(cols, ids, reg):
    ids = np.asarray(ids, np.int64)
    return fm.combine(_Cs, _Model(_Table(cols)), [(len(ids), (ids, 0))], len(ids), reg)


def test_numbers_and_classes_become_vertex_attributes():
    reg = fm.Registry()
    got = _combine({"year": [2024, None], "type": ["house", "shed"]}, [0, 0, 1], reg)
    attrs = fm.vertex_attributes(got["feature_id"], got["table"], ["year", "type"], reg)
    year = attrs["meta_year"]
    assert year.dtype == np.float32 and year.tolist() == [2024.0, 2024.0, 0.0]
    assert attrs["meta_type"].tolist() == [1, 1, 2]
    assert got["feature_id"].tolist() == [0, 0, 1]
    assert got["table"]["columns"] == ["type", "year"]
    assert got["table"]["rows"][1] == ["shed", None]
    assert reg.get("year").lo == 2024.0


def test_class_codes_are_shared_between_tiles():
    reg = fm.Registry()
    a = _combine({"type": ["house", "shed"]}, [0, 1], reg)
    b = _combine({"type": ["shed", "barn"]}, [0, 1], reg)
    per_tile = [fm.vertex_attributes(t["feature_id"], t["table"], ["type"], reg) for t in (a, b)]
    assert per_tile[0]["meta_type"].tolist() == [1, 2]
    assert per_tile[1]["meta_type"].tolist() == [2, 3]
    assert reg.classes("type") == [("house", 1), ("shed", 2), ("barn", 3)]


def test_identifier_columns_stay_lookup_only():
    reg = fm.Registry()
    ids = [f"uuid-{i}" for i in range(8)]
    got = _combine({"uuid": ids}, list(range(8)), reg)
    assert fm.vertex_attributes(got["feature_id"], got["table"], ["uuid"], reg) == {}
    assert got["table"]["rows"][3] == ["uuid-3"]
    assert reg.columns() == []


def test_too_many_classes_drop_the_column():
    reg = fm.Registry()
    assert reg.codes_for("c", [str(i) for i in range(fm.MAX_CLASSES)]) is not None
    assert reg.codes_for("c", ["one more"]) is None
    assert reg.columns() == []


def test_blank_text_and_out_of_range_ids_have_no_class():
    reg = fm.Registry()
    got = _combine({"type": ["\n\t\t", "shed"]}, [0, 1, 7, -1], reg)
    attrs = fm.vertex_attributes(got["feature_id"], got["table"], ["type"], reg)
    assert attrs["meta_type"].tolist() == [0, 1, 0, 0]
    assert got["feature_id"].tolist() == [0, 1, -1, -1]


def test_no_data_text_is_not_a_class():
    reg = fm.Registry()
    _combine({"h": ["null", "NULL", "tall"]}, [0, 1, 2], reg)
    assert reg.classes("h") == [("tall", 1)]


def test_no_data_text_does_not_hide_a_number_column():
    reg = fm.Registry()
    got = _combine({"h": ["null", 4.5]}, [0, 1], reg)
    assert fm.vertex_attributes(got["feature_id"], got["table"], ["h"], reg)["meta_h"].tolist() == [0.0, 4.5]
    assert reg.get("h").kind == "number"


def test_tiles_disagreeing_on_a_type_keep_the_first():
    reg = fm.Registry()
    _combine({"h": ["tall", "low"]}, [0, 1], reg)
    got = _combine({"h": [3.5, 4.5]}, [0, 1], reg)
    assert fm.vertex_attributes(got["feature_id"], got["table"], ["h"], reg) == {}
    assert reg.classes("h") == [("tall", 1), ("low", 2)]


def test_best_column_is_the_fullest_with_a_few_classes():
    reg = fm.Registry()
    _combine({"usage": [None, None, "farm", "barn"], "kind": ["a", "b", "a", "b"], "year": [1, 2, 3, 4]},
             [0, 1, 2, 3], reg)
    assert reg.best_column() == "kind"


def test_columns_the_binding_cannot_read_are_left_out():
    reg = fm.Registry()
    got = _combine({"vec": "cannot convert", "h": [1.5, 2.5]}, [0, 1], reg)
    assert got["table"]["columns"] == ["h"]


def test_no_features_gives_nothing():
    assert fm.combine(_Cs, _Model(), [(3, None)], 3, fm.Registry()) is None


def test_attribute_names_are_sanitised():
    assert fm.attribute_name("Roof Height (m)") == "meta_Roof_Height_m_"


class TestVertexColumns:
    def _reg(self):
        return fm.Registry()

    def test_classification_is_a_class(self):
        reg = self._reg()
        arr = np.array([2, 2, 5], np.uint8)
        out = fm.vertex_columns([(3, {"Classification": (arr, {})})], 3, reg)
        codes = out["meta_Classification"]
        assert codes.dtype.kind == "i" and codes[0] == codes[1] != codes[2]
        assert [t for t, _c in reg.classes("Classification")] == ["2", "5"]

    def test_enum_names_win(self):
        reg = self._reg()
        arr = np.array([0.0, 1.0], np.float32)
        fm.vertex_columns([(2, {"kind": (arr, {0: "Buildings", 1: "Trees"})})], 2, reg)
        assert [t for t, _c in reg.classes("kind")] == ["Buildings", "Trees"]

    def test_intensity_is_a_number(self):
        reg = self._reg()
        arr = np.array([0.25, 0.75], np.float32)
        out = fm.vertex_columns([(2, {"intensity": (arr, {})})], 2, reg)
        assert out["meta_intensity"].tolist() == [0.25, 0.75]
        assert (reg.get("intensity").lo, reg.get("intensity").hi) == (0.25, 0.75)

    def test_many_whole_numbers_are_numbers(self):
        reg = self._reg()
        arr = np.arange(100, dtype=np.uint16)
        fm.vertex_columns([(100, {"intensity": (arr, {})})], 100, reg)
        assert reg.get("intensity").kind == "number"

    def test_primitive_without_the_column_gets_zero(self):
        reg = self._reg()
        arr = np.array([3.5], np.float32)
        out = fm.vertex_columns([(2, {}), (1, {"h": (arr, {})})], 3, reg)
        assert out["meta_h"].tolist() == [0.0, 0.0, 3.5]

    def test_first_tile_decides(self):
        reg = self._reg()
        fm.vertex_columns([(2, {"c": (np.array([1, 2], np.uint8), {})})], 2, reg)
        out = fm.vertex_columns([(1, {"c": (np.array([7], np.uint8), {})})], 1, reg)
        assert out["meta_c"].dtype.kind == "i"


class TestTilesetMetadata:
    DOC = {
        "metadata": {"class": "t", "properties": {"author": "Cesium", "tileCount": 3}},
        "groups": [{"class": "g", "properties": {"layer": "buildings"}}],
        "root": {
            "metadata": {"class": "x", "properties": {"district": "A"}},
            "content": {"uri": "a.glb", "group": 0},
            "children": [
                {"metadata": {"properties": {"population": 9}},
                 "content": {"uri": "sub/b.glb", "metadata": {"properties": {"triangles": 12}}}},
                {"contents": [{"uri": "c.glb"}, {"uri": "d.glb", "group": 0}]},
            ],
        },
    }

    def _noted(self):
        meta = fm.TilesetMetadata()
        meta.note("https://x/y/tileset.json", self.DOC)
        return meta

    def test_tileset_level(self):
        assert self._noted().tileset == {"author": "Cesium", "tileCount": 3}

    def test_group_and_tile(self):
        assert self._noted().by_content["https://x/y/a.glb"] == {"district": "A", "layer": "buildings"}

    def test_child_inherits_and_content_adds(self):
        assert self._noted().by_content["https://x/y/sub/b.glb"] == {
            "district": "A", "population": 9, "triangles": 12}

    def test_multiple_contents(self):
        got = self._noted().by_content
        assert got["https://x/y/c.glb"] == {"district": "A"}
        assert got["https://x/y/d.glb"] == {"district": "A", "layer": "buildings"}

    def test_note_ignores_other_json(self):
        fm.TILESET_METADATA.clear()
        fm.note_tileset_json("https://x/s.json", b'{"tileAvailability": {}}')
        fm.note_tileset_json("https://x/t.json", b'{"metadata": 1, "root": broken')
        assert fm.TILESET_METADATA.tileset == {}


class TestStableCodes:
    def test_whole_numbers_keep_their_code_in_any_order(self):
        a, b = fm.Registry(), fm.Registry()
        a.codes_for("c", ["7", "0"])
        b.codes_for("c", ["0", "3", "7"])
        assert dict(a.classes("c"))["7"] == dict(b.classes("c"))["7"] == 8

    def test_text_never_takes_a_used_code(self):
        reg = fm.Registry()
        reg.codes_for("c", ["0", "roof", "1", "wall"])
        codes = [c for _t, c in reg.classes("c")]
        assert len(set(codes)) == 4 and min(codes) == 1


class TestTexels:
    def test_channels_make_one_integer(self):
        pixels = np.array([[[1, 2, 0, 255]]], np.uint8)
        assert fm._channel_value(pixels, [0]).tolist() == [[1]]
        assert fm._channel_value(pixels, [0, 1]).tolist() == [[1 + (2 << 8)]]
        assert fm._channel_value(pixels, [7]) is None

    def test_few_whole_numbers_are_classes(self):
        reg = fm.Registry()
        grid = fm._number_or_codes("c", np.array([[0.0, 7.0]]), True, {}, reg)
        assert reg.get("c").kind == "class"
        assert grid.tolist() == [[1.0, 8.0]]

    def test_enum_names(self):
        reg = fm.Registry()
        fm._number_or_codes("c", np.array([[1.0]]), True, {1: "roof"}, reg)
        assert [t for t, _c in reg.classes("c")] == ["roof"]

    def test_normalized_values_are_numbers(self):
        reg = fm.Registry()
        grid = fm._number_or_codes("n", np.array([[0.25, 0.5]]), False, {}, reg)
        assert reg.get("n").kind == "number" and grid.tolist() == [[0.25, 0.5]]

    def test_values_from_ids_and_a_table(self):
        reg = fm.Registry()
        texel = {"columns": {}, "ids": np.array([[0, 1], [-1, 9]], np.int32),
                 "table": {"columns": ["h"], "rows": [[3.5], [7.5]]}}
        assert fm.texel_values(texel, "h", reg).tolist() == [[3.5, 7.5], [0.0, 0.0]]
        assert fm.texel_values(texel, "other", reg) is None

    def test_values_from_a_property_texture(self):
        grid = np.array([[1.0]], np.float32)
        assert fm.texel_values({"columns": {"t": grid}, "ids": None, "table": None}, "t") is grid


def test_registry_restore_from_saved_columns():
    """A reopened .blend rebuilds the registry from the panel's columns and classes."""
    from blender_ogc3dtiles.tileset.feature_meta import Registry
    reg = Registry()
    reg.restore([("intensity", "number", 0.0, 0.63), ("classification", "class", 0.0, -1.0),
                 ("old", "number", 0.0, -1.0)],
                [("classification", "Buildings", 1), ("classification", "Trees", 2)])
    col = reg.get("intensity")
    assert col.kind == "number" and (col.lo, col.hi) == (0.0, 0.63)
    assert reg.classes("classification") == [("Buildings", 1), ("Trees", 2)]
    assert reg.get("old").hi < reg.get("old").lo          # no range stored: none invented
    # new tiles extend what was restored, and keep the saved codes
    assert list(reg.codes_for("classification", ["Trees", "Water"])) == [2, 3]
    reg.note_range("intensity", __import__("numpy").array([0.9]))
    assert reg.get("intensity").hi == 0.9
    # a column already seen is not overwritten
    reg.restore([("intensity", "number", 5.0, 6.0)], [])
    assert reg.get("intensity").lo == 0.0


def test_content_key_ignores_an_appended_query():
    from blender_ogc3dtiles.tileset.feature_meta import content_key
    assert content_key("https://x/a/tileset.json?set=cities") == content_key("https://x/a/tileset.json")
    a = content_key("https://c/stream/tileset.json?format=potree&url=https%3A%2F%2Fd%2Fone%2Fcloud.js")
    b = content_key("https://c/stream/tileset.json?url=https%3A%2F%2Fd%2Ftwo%2Fcloud.js&set=up")
    assert a != b
    assert a == content_key("https://c/stream/tileset.json?url=https%3A%2F%2Fd%2Fone%2Fcloud.js&set=up")


def test_an_aggregate_lists_its_datasets():
    from blender_ogc3dtiles.tileset.feature_meta import TilesetMetadata
    doc = {"root": {"boundingVolume": {"sphere": [0, 0, 0, 7e6]}, "children": [
        {"boundingVolume": {"region": [0.0, 0.8, 0.002, 0.802, 0, 100]}, "content": {"uri": "a/tileset.json"},
         "metadata": {"class": "dataset", "properties": {"name": "A", "project": "P"}}},
        {"boundingVolume": {"sphere": [10, 0, 0, 5]}, "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100, 0, 0, 1],
         "content": {"uri": "https://y/b.json?k=1"}},
        {"boundingVolume": {"sphere": [0, 0, 0, 5]}, "content": {"uri": "cell.json"}, "extras": {"cell": {"key": "1"}}},
        {"boundingVolume": {"sphere": [0, 0, 0, 5]}, "content": {"uri": "tile.glb"}}]}}
    m = TilesetMetadata()
    m.note("https://x/agg/tileset.json", doc, asked_url="https://x/agg/tileset.json?set=s")
    rows = m.datasets_of("https://x/agg/tileset.json?set=s")
    assert [r["url"] for r in rows] == ["https://x/agg/a/tileset.json", "https://y/b.json?k=1"]
    assert rows[0]["props"] == {"name": "A", "project": "P"} and 6.3e6 < sum(v * v for v in rows[0]["centre"]) ** 0.5 < 6.4e6
    assert rows[1]["centre"] == (110.0, 0.0, 0.0) and rows[1]["radius"] == 5.0
    assert m.by_key["https://x/agg/a/tileset.json"]["name"] == "A"


def test_name_semantic_names_a_dataset():
    doc = {
        "schema": {"classes": {"dataset": {"properties": {"titre": {"type": "STRING", "semantic": "NAME"},
                                                         "name": {"type": "STRING"}}}}},
        "root": {"children": [
            {"metadata": {"class": "dataset", "properties": {"titre": "Sacré-Cœur 2024", "name": "sc_2024_v3"}},
             "content": {"uri": "a/tileset.json"}},
            {"metadata": {"class": "other", "properties": {"titre": "x"}}, "content": {"uri": "b/tileset.json"}},
        ]},
    }
    meta = fm.TilesetMetadata()
    meta.note("https://x/y/tileset.json", doc)
    assert meta.names["https://x/y/a/tileset.json"] == "Sacré-Cœur 2024"
    assert "https://x/y/b/tileset.json" not in meta.names


def test_a_region_a_quarter_of_the_globe_wide_is_no_dataset():
    # 3dtiled's buildings of the whole Earth: a quadtree of external .json files, each a region of the globe
    doc = {"asset": {"version": "1.1"}, "root": {"boundingVolume": {"region": [-3.14, -1.48, 3.14, 1.48, 0, 500]}, "children": [
        {"boundingVolume": {"region": [-0.0245, 1.151, 1.595, 1.484, 40, 545]}, "content": {"uri": "2/2/0.json"}},
        {"boundingVolume": {"region": [0.0401, 0.8527, 0.0411, 0.8532, 0, 100]}, "content": {"uri": "paris/tileset.json"}},
    ]}}
    meta = fm.TilesetMetadata()
    meta.note("http://h/buildings/tileset.json", doc)
    assert [d["url"] for d in meta.datasets_of("http://h/buildings/tileset.json")] == ["http://h/buildings/paris/tileset.json"]
    assert fm.region_too_wide([-0.0245, 1.151, 1.595, 1.484])
    assert fm.region_too_wide([2.9, 0.0, -2.9, 0.1])              # across the antimeridian, 3,000 km
    assert not fm.region_too_wide([0.0, 0.8, 0.2, 0.9])           # 600 km: a country's LiDAR
    assert not fm.region_too_wide(None)


class _Reply:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _schema_doc():
    return {"schemaUri": "meta/schema.json", "root": {"children": [
        {"metadata": {"class": "dataset", "properties": {"titre": "Sacré-Cœur 2024", "name": "sc_v3"}},
         "content": {"uri": "a/tileset.json"}}]}}


def test_name_semantic_from_a_schema_uri(monkeypatch):
    schema = {"classes": {"dataset": {"properties": {"titre": {"type": "STRING", "semantic": "NAME"}}}}}
    asked = []

    def opener(req, timeout=None):
        asked.append((req.full_url, dict(req.header_items())))
        return _Reply(json.dumps(schema).encode())

    meta = fm.TilesetMetadata()
    monkeypatch.setattr(fm, "TILESET_METADATA", meta)
    monkeypatch.setattr(fm, "_schemas", {})
    data = json.dumps(_schema_doc()).encode()
    fm.note_tileset_json("https://x/y/tileset.json?key=K", data, {"Authorization": "Bearer T"}, opener)
    assert meta.names["https://x/y/a/tileset.json"] == "Sacré-Cœur 2024"
    # the tileset's query and headers go along to its own server; one request per schema for the session
    assert asked[0][0] == "https://x/y/meta/schema.json?key=K" and asked[0][1]["Authorization"] == "Bearer T"
    fm.note_tileset_json("https://x/y/tileset.json?key=K", data, None, opener)
    assert len(asked) == 1


def test_schema_uri_on_another_server_gets_no_key_and_a_failure_is_asked_once(monkeypatch):
    assert fm.schema_url("https://x/y/tileset.json?key=K", "https://other/s.json") == ("https://other/s.json", False)
    assert fm.schema_url("https://x/y/tileset.json?key=K", "s.json?v=2") == ("https://x/y/s.json?v=2", True)
    asked = []

    def opener(req, timeout=None):
        asked.append(dict(req.header_items()))
        raise OSError("down")

    meta = fm.TilesetMetadata()
    monkeypatch.setattr(fm, "TILESET_METADATA", meta)
    monkeypatch.setattr(fm, "_schemas", {})
    doc = _schema_doc(); doc["schemaUri"] = "https://other/s.json"
    for _ in range(2):
        fm.note_tileset_json("https://x/y/tileset.json", json.dumps(doc).encode(), {"Authorization": "Bearer T"}, opener)
    assert len(asked) == 1 and "Authorization" not in asked[0]
    assert meta.names == {}                               # no schema: the Empty falls back to `name`


def test_no_schema_request_without_metadata(monkeypatch):
    monkeypatch.setattr(fm, "_schemas", {})
    doc = {"schemaUri": "s.json", "root": {"content": {"uri": "a/tileset.json"}}}
    fm.note_tileset_json("https://x/tileset.json", json.dumps(doc).encode(), None,
                         lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
