"""feature_meta.py — per-feature metadata of a tile → per-vertex arrays  (no bpy).

cesium-native exposes ``EXT_structural_metadata`` property tables, and converts
b3dm / pnts batch tables to them on load.  ``_FEATURE_ID_n`` says which row of a
table each vertex belongs to, so a column becomes a vertex attribute by a lookup:

* numbers: the value itself (a float attribute);
* text: an integer class code, shared by all tiles and tilesets of the session
  (a per-tile code could not drive one shared shader).  Columns that look like
  identifiers (every row different) get no code, they stay in the lookup table.

A tile keeps its feature ids and its table, a per-tile lookup by feature id.
Only the columns in use become attributes: all of them cost 0.8 GB on 440 tiles
of swissBUILDINGS3D (9.5 M vertices, 22 columns), one costs 40 MB.

Point clouds have one value per point instead, as property attributes or as a
table without ids: millions of rows would not fit a Python table, so these numeric
columns are read straight from the buffer and always become attributes.

Textures hold them per pixel: a feature id texture points at table rows, a property
texture holds the values. A tile keeps these grids and only the column in use becomes
an image, sampled in its material (``texel_values``).

Tileset, group, tile and content metadata live in tileset.json: ``note_tileset_json``
collects them as the JSON comes in, by content URL.
"""
from __future__ import annotations

import json
import re
import threading
from urllib.parse import parse_qs, urljoin, urlsplit

import numpy as np

ATTR_PREFIX = "meta_"
FEATURE_ID_ATTR = "ogc3d_feature"
MAX_CLASSES = 255        # code 0 means "no class"; see materials.palette
_MIN_ROWS_FOR_ID_TEST = 8
_NO_DATA_TEXT = {"", "null", "none", "nan"}   # batch tables written by converters
_MAX_POINT_CLASSES = 32


class Column:
    __slots__ = ("name", "kind", "codes", "lo", "hi", "dropped", "filled")

    def __init__(self, name, kind):
        self.name = name
        self.kind = kind        # "number" or "class"
        self.codes = {}         # text -> code (1..MAX_CLASSES)
        self.lo = float("inf")
        self.hi = float("-inf")
        self.dropped = False    # more classes than a palette holds
        self.filled = 0         # rows with a value


def _free_code(taken, text):
    """A class code: from the value for whole numbers ("6", or "6 Building"), so that
    a class keeps its color from one session to the next whatever tile a worker
    finishes first."""
    number = text.split(" ", 1)[0]
    if number.isdecimal() and 0 <= int(number) < MAX_CLASSES and int(number) + 1 not in taken.values():
        return int(number) + 1
    used = set(taken.values())
    return next(c for c in range(1, MAX_CLASSES + 1) if c not in used)


class Registry:
    """Columns seen so far. Written from cesium-native's worker threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._columns = {}
        self.version = 0

    def clear(self):
        with self._lock:
            self._columns = {}
            self.version += 1

    def _column(self, name, kind):
        """The column, or None when tiles disagree on its type: batch tables
        have a per-tile type, so the first tile decides."""
        col = self._columns.get(name)
        if col is None:
            col = self._columns[name] = Column(name, kind)
            self.version += 1
        return col if col.kind == kind else None

    def codes_for(self, name, values):
        """Integer code per value (0 for None), or None once the column has too
        many classes."""
        with self._lock:
            col = self._column(name, "class")
            if col is None or col.dropped:
                return None
            col.filled += sum(v is not None for v in values)
            out = np.zeros(len(values), np.int32)
            for i, v in enumerate(values):
                if v is None:
                    continue
                code = col.codes.get(v)
                if code is None:
                    if len(col.codes) >= MAX_CLASSES:
                        col.dropped = True
                        self.version += 1
                        return None
                    code = col.codes[v] = _free_code(col.codes, v)
                    self.version += 1
                out[i] = code
            return out

    def note_range(self, name, values, robust=False):
        """``robust``: 1st to 99th percentile, as LiDAR intensity has rare huge values."""
        ok = np.isfinite(values)
        finite = values if ok.all() else values[ok]         # (a mask that keeps everything is still a copy)
        if not len(finite):
            return
        if robust and len(finite) >= 1000:
            lo, hi = (float(v) for v in np.percentile(finite, (1.0, 99.0)))
        else:
            lo, hi = float(finite.min()), float(finite.max())
        with self._lock:
            col = self._column(name, "number")
            if col is None:
                return
            col.filled += len(finite)
            if lo < col.lo or hi > col.hi:
                col.lo, col.hi = min(col.lo, lo), max(col.hi, hi)
                self.version += 1

    def columns(self):
        """[(name, kind, lo, hi, n_classes)] of the usable columns, sorted."""
        with self._lock:
            return sorted((c.name, c.kind, c.lo, c.hi, len(c.codes))
                          for c in self._columns.values() if not c.dropped)

    def best_column(self):
        """The likeliest "building type": the fullest text column with a few
        classes, else the fullest column."""
        with self._lock:
            usable = [c for c in self._columns.values() if not c.dropped]
            typed = [c for c in usable if c.kind == "class" and 1 < len(c.codes) <= 32]
            pool = typed or usable
            return max(pool, key=lambda c: c.filled).name if pool else ""

    def classes(self, name):
        """[(text, code)] of a class column."""
        with self._lock:
            col = self._columns.get(name)
            return sorted(col.codes.items(), key=lambda kv: kv[1]) if col is not None else []

    def get(self, name):
        with self._lock:
            return self._columns.get(name)

    def restore(self, columns, classes):
        """Columns saved in a .blend, back into an empty registry.
        ``columns``: [(name, kind, lo, hi)], hi < lo when no range is known;
        ``classes``: [(column, text, code)]. Columns already seen are kept."""
        with self._lock:
            for name, kind, lo, hi in columns:
                if name in self._columns or kind not in ("number", "class"):
                    continue
                col = self._columns[name] = Column(name, kind)
                if kind == "number" and hi >= lo:
                    col.lo, col.hi = float(lo), float(hi)
            for column, text, code in classes:
                col = self._columns.get(column)
                if col is not None and col.kind == "class" and code > 0:
                    col.codes.setdefault(text, int(code))
            self.version += 1


REGISTRY = Registry()

# One value per tile, from the tileset's hierarchy rather than from its content
TILE_LEVEL = "tile level"                 # depth below the root, 0 = root
TILE_ERROR = "tile error (log2 m)"        # log2 of the geometric error: it halves per level
TILE_RANDOM = "tile (random color)"       # one of TILE_COLORS palette classes, from the tile's key
TILE_COLUMNS = (TILE_LEVEL, TILE_ERROR, TILE_RANDOM)
TILE_COLORS = 24
_MIN_ERROR_M = 1.0 / 1024.0               # leaves declare 0: shown as about a millimetre


def tile_values(level, geometric_error) -> dict:
    """{column: value} of one tile."""
    import math
    error = float(geometric_error)
    if not math.isfinite(error):
        error = 0.0
    return {TILE_LEVEL: float(level), TILE_ERROR: math.log2(max(error, _MIN_ERROR_M))}


def note_tile(level, geometric_error, key="", registry=REGISTRY) -> dict:
    values = tile_values(level, geometric_error)
    for name, value in values.items():
        registry.note_range(name, np.asarray([value], np.float64))
    import zlib
    pick = "%02d" % (zlib.crc32(str(key).encode("utf-8")) % TILE_COLORS + 1)   # stable per tile
    codes = registry.codes_for(TILE_RANDOM, [pick])
    if codes is not None:
        values[TILE_RANDOM] = float(codes[0])
    return values


def attribute_name(column: str) -> str:
    return ATTR_PREFIX + re.sub(r"[^0-9A-Za-z_]+", "_", column)


def _plain(v):
    """A table cell as JSON-friendly data."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, np.generic):
        return v.item()
    try:
        return [_plain(x) for x in v]
    except TypeError:
        return str(v)


def read_table(cs, model, index):
    """{column: [cell, ...]} of a property table. Cells the binding cannot
    convert (vector columns on v0.59) leave the column out."""
    ext = model.ext_structural_metadata
    ext = ext() if callable(ext) else ext
    if ext is None or not 0 <= index < len(ext.property_tables):
        return None
    table = ext.property_tables[index]
    view = cs.gltf.PropertyTableView(model, table)
    count = int(table.count)
    out = {}
    for name in table.properties.keys():
        try:
            acc = view[name]
            # the column walked by the binding's own iterator: the same cells as ``acc[i]`` for each row
            # (None where the table has no data), a quarter of the time. A 3D BAG tile has 960 buildings and
            # 42 columns: 100 ms cell by cell in a load thread, 25 ms this way (medians of 60 tiles). The
            # binding's array of a column is quicker still but holds the no-data numbers as they are stored
            cells = [_plain(v) for v in acc]
            if len(cells) != count:
                cells = [_plain(acc[i]) for i in range(count)]
            out[name] = cells
        except Exception:      # noqa: BLE001
            continue
    return out


def _feature_ids(cs, model, prim):
    """(per-vertex feature ids, property table index) of a primitive, or None.
    Only attribute feature ids with a table: texture ids need per-pixel work."""
    ext = prim.ext_mesh_features
    ext = ext() if callable(ext) else ext
    if ext is None:
        return None
    for fid in ext.feature_ids:
        if fid.attribute is None or fid.property_table is None or fid.property_table < 0:
            continue
        try:
            ids = np.asarray(cs.gltf.get_feature_id_accessor_view(model, prim, fid.attribute))
        except Exception:      # noqa: BLE001
            return None
        return ids.astype(np.int64), int(fid.property_table)
    return None


def primitive_features(cs, model, prim, n_verts):
    """(ids, table index) of a primitive when they cover every vertex."""
    got = _feature_ids(cs, model, prim)
    if got is None or len(got[0]) != n_verts:
        return None
    return got


def combine(cs, model, parts, n_total, registry=REGISTRY):
    """Payload entry for a tile. ``parts`` is one (vertex count, features or
    None) per primitive, in vertex order. None when no primitive has features."""
    if not any(f is not None for _n, f in parts):
        return None
    tables, rows_base, n_rows = {}, {}, 0
    for _n, f in parts:
        if f is not None and f[1] not in tables:
            t = read_table(cs, model, f[1])
            if t is None:
                continue
            tables[f[1]] = t
            rows_base[f[1]] = n_rows
            n_rows += len(next(iter(t.values()))) if t else 0
    if not n_rows:
        return None

    names = sorted({name for t in tables.values() for name in t})
    cells = {name: [None] * n_rows for name in names}
    for idx, t in tables.items():
        for name, vals in t.items():
            cells[name][rows_base[idx]:rows_base[idx] + len(vals)] = vals

    # per-vertex row, -1 where no feature
    row = np.full(n_total, -1, np.int64)
    at = 0
    for n, f in parts:
        if f is not None and f[1] in tables:
            ids = f[0]
            size = len(next(iter(tables[f[1]].values()))) if tables[f[1]] else 0
            ok = (ids >= 0) & (ids < size)
            row[at:at + n][ok] = ids[ok] + rows_base[f[1]]
        at += n

    # each column's value per row, as an attribute takes it. They were worked out here for the registry alone
    # and thrown away, then again on Blender's main thread for the columns shown, in Python over every row
    # (0.7 ms a column of numbers for 1,000 rows, 1.1 ms a column of text): the build now takes these
    per_row = {}
    for name in names:
        values = column_values(name, cells[name], registry)
        if values is not None:
            per_row[name] = values
    table = {"columns": names, "rows": [[cells[n][i] for n in names] for i in range(n_rows)]}
    out = {"feature_id": row.astype(np.int32), "table": table, "per_row": per_row}
    try:                                    # the text the tile's object keeps (io.FEATURES_PROP), written here
        out["table_json"] = json.dumps(table, separators=(",", ":"))    # and not on Blender's main thread
    except (TypeError, ValueError):
        pass
    return out


_COMPONENT_DTYPE = {"INT8": np.int8, "UINT8": np.uint8, "INT16": np.int16, "UINT16": np.uint16,
                    "INT32": np.int32, "UINT32": np.uint32, "FLOAT32": np.float32, "FLOAT64": np.float64}


def _structural(model):
    ext = model.ext_structural_metadata
    return ext() if callable(ext) else ext


def _class_property(ext, class_name, name):
    schema = ext.schema
    cls = schema.classes.get(class_name) if schema is not None else None
    return cls.properties.get(name) if cls is not None else None


def _enum_names(ext, class_property):
    """{integer value: name} of an enum property."""
    enum = ext.schema.enums.get(class_property.enum_type) if class_property.enum_type else None
    return {v.value: v.name for v in enum.values} if enum is not None else {}


def _plain_table_columns(model, ext, table):
    """{name: (values, enum names)} of the numeric scalar columns of a table."""
    out = {}
    for name, prop in table.properties.items():
        spec = _class_property(ext, table.class_property, name)
        if spec is None or str(spec.type).rsplit(".", 1)[-1].upper() != "SCALAR" or spec.array:
            continue
        dtype = _COMPONENT_DTYPE.get(str(spec.component_type or "").rsplit(".", 1)[-1].upper())
        if dtype is None or not 0 <= prop.values < len(model.buffer_views):
            continue
        view = model.buffer_views[prop.values]
        data = np.asarray(model.buffers[view.buffer].cesium.data, np.uint8)
        out[name] = (np.frombuffer(data, dtype, int(table.count), int(view.byte_offset)), _enum_names(ext, spec))
    return out


_NOT_COLUMNS = ("_CESIUMOVERLAY_", "_FEATURE_ID_", "_BATCHID", "_ROTATION", "_SCALE")

# ASPRS LAS 1.4 standard point classes (point formats 6 to 10). 64 and above are
# user-defined, so they keep their number.
LAS_CLASSES = {
    0: "Never classified", 1: "Unclassified", 2: "Ground", 3: "Low vegetation",
    4: "Medium vegetation", 5: "High vegetation", 6: "Building", 7: "Low noise",
    9: "Water", 10: "Rail", 11: "Road surface", 13: "Wire guard", 14: "Wire conductor",
    15: "Transmission tower", 16: "Wire connector", 17: "Bridge deck", 18: "High noise",
    19: "Overhead structure", 20: "Ignored ground", 21: "Snow", 22: "Temporal exclusion",
}
LAS_COLUMN = "classification"
_LAS_NAMES = {code: f"{code} {text}" for code, text in LAS_CLASSES.items()}


def _plain_attributes(model, prim, n_verts, read_accessor):
    """Scalar application attributes (glTF's leading underscore), metadata extension or not:
    ``_INTENSITY`` as written by point cloud tilers is the column ``intensity``. Mesh tiles
    are left out: their extra attributes are mostly feature ids."""
    if prim.mode != 0:
        return {}
    out = {}
    for name, index in prim.attributes.items():
        if not name.startswith("_") or name.startswith(_NOT_COLUMNS):
            continue
        arr = read_accessor(model, index, keep_integers=True)
        if arr is not None and len(arr) == n_verts and arr.shape[1] == 1:
            column = name[1:].lower()
            out[column] = (arr[:, 0], _LAS_NAMES if column == LAS_COLUMN else {})
    return out


def point_columns(model, prim, n_verts, read_accessor):
    """{column: (per-vertex values, enum names)} of a primitive, from its property
    attributes and from tables with one implicit row per vertex."""
    out = _plain_attributes(model, prim, n_verts, read_accessor)
    ext = _structural(model)
    if ext is None:
        return out
    prim_ext = prim.ext_structural_metadata
    prim_ext = prim_ext() if callable(prim_ext) else prim_ext
    for i in (prim_ext.property_attributes if prim_ext is not None else ()):
        if not 0 <= i < len(ext.property_attributes):
            continue
        spec = ext.property_attributes[i]
        for name, prop in spec.properties.items():
            index = prim.attributes.get(prop.attribute)
            arr = read_accessor(model, index, keep_integers=True) if index is not None else None
            if arr is None or len(arr) != n_verts or arr.shape[1] != 1:
                continue
            cls = _class_property(ext, spec.class_property, name)
            out[name] = (arr[:, 0], _enum_names(ext, cls) if cls is not None else {})
    features = prim.ext_mesh_features
    features = features() if callable(features) else features
    for fid in (features.feature_ids if features is not None else ()):
        if fid.attribute is not None or fid.texture is not None or fid.property_table is None:
            continue
        if not 0 <= fid.property_table < len(ext.property_tables):
            continue
        table = ext.property_tables[fid.property_table]
        if int(table.count) == n_verts:
            out.update(_plain_table_columns(model, ext, table))
    return out


def vertex_columns(parts, n_total, registry=REGISTRY):
    """{attribute name: per-vertex array} from ``parts``, one (vertex count, columns)
    per primitive. Whole numbers with few values, or an enum, are classes, as in
    point classification; the first tile decides.

    The values are what they were; what a tile no longer pays for (round 10, 100,000 points, Blender 5.3's
    numpy): a sort of every value to count the distinct ones, when the column is already known as a number
    (LiDAR intensity: 2.2 ms); copies through a mask that keeps everything, when every primitive has the
    column; and for a column of small unsigned integers (classification), the sort and the search of each
    value in the sorted ones, done by counting (``np.bincount``) and a table."""
    names = {name for _n, cols in parts for name in cols}
    out = {}
    for name in sorted(names):
        known = registry.get(name)
        enum, integers = {}, True
        small = None                                # the column as stored, when small unsigned integers
        if len(parts) == 1 and parts[0][0] == n_total and len(parts[0][1][name][0]) == n_total:
            # one primitive, which has the column: no mask
            arr, enum = parts[0][1][name]
            enum = enum or {}
            arr = np.asarray(arr)
            integers = arr.dtype.kind in "iu"
            values = arr.astype(np.float64)
            given = values
            if arr.dtype.kind == "u" and arr.dtype.itemsize <= 2 and arr.ndim == 1:
                small = arr
            has = None
        else:
            values = np.zeros(n_total, np.float64)
            has = np.zeros(n_total, bool)
            at = 0
            for n, cols in parts:
                if name in cols:
                    arr, names_of = cols[name]
                    values[at:at + n] = arr
                    has[at:at + n] = True
                    enum = enum or names_of
                    integers = integers and arr.dtype.kind in "iu"
                at += n
            given = values[has]
        uniq = counts = None

        def distinct():
            """The sorted distinct values, worked out when something asks for them."""
            nonlocal uniq, counts
            if uniq is None:
                if small is not None:
                    counts = np.bincount(small)
                    uniq = np.flatnonzero(counts).astype(np.float64)
                else:
                    uniq = np.unique(given)
            return uniq

        if known is not None:
            as_class = known.kind == "class"
        else:
            as_class = bool(enum) or (integers and len(distinct()) <= _MAX_POINT_CLASSES)
        if not as_class:
            registry.note_range(name, given, robust=True)
            known = registry.get(name)
            if known is not None and known.kind == "number":
                out[attribute_name(name)] = values.astype(np.float32)
            continue
        codes = registry.codes_for(name, [enum.get(int(v), str(int(v))) for v in distinct()])
        if codes is None:
            continue
        if counts is not None:                      # a table from value to code, read by every point
            table = np.zeros(len(counts), np.int32)
            table[uniq.astype(np.intp)] = codes
            coded = np.take(table, small)
        else:
            coded = np.zeros(n_total, np.int32)
            if has is None:
                coded[:] = codes[np.searchsorted(uniq, given)]
            else:
                coded[has] = codes[np.searchsorted(uniq, given)]
        out[attribute_name(name)] = coded
    return out


def _pixels(model, texture_index):
    """(height, width, channels) bytes of a glTF texture, top row first, or None."""
    if not 0 <= texture_index < len(model.textures):
        return None
    source = model.textures[texture_index].source
    if source is None or not 0 <= source < len(model.images):
        return None
    asset = model.images[source].asset
    asset = asset() if callable(asset) else asset
    if asset is None or asset.bytes_per_channel != 1 or int(asset.compressed_pixel_format) != 0:
        return None
    data = np.asarray(asset.pixel_data, np.uint8)
    size = asset.height * asset.width * asset.channels
    return data[:size].reshape(asset.height, asset.width, asset.channels) if data.size >= size else None


def _channel_value(pixels, channels):
    """An integer per pixel from one or more channels, low byte first."""
    value = np.zeros(pixels.shape[:2], np.int64)
    for shift, channel in enumerate(channels):
        if not 0 <= channel < pixels.shape[2]:
            return None
        value |= pixels[..., channel].astype(np.int64) << (8 * shift)
    return value


def _number_or_codes(name, values, is_integer, enum, registry):
    """Per-pixel values as a float32 grid: class codes or numbers. 0 means no class."""
    known = registry.get(name)
    uniq = np.unique(values)
    as_class = known.kind == "class" if known is not None else bool(enum) or (is_integer and len(uniq) <= _MAX_POINT_CLASSES)
    if as_class:
        codes = registry.codes_for(name, [enum.get(int(v), str(int(v))) for v in uniq])
        return None if codes is None else codes[np.searchsorted(uniq, values)].astype(np.float32)
    registry.note_range(name, values.astype(np.float64).ravel())
    known = registry.get(name)
    return values.astype(np.float32) if known is not None and known.kind == "number" else None


def texel_features(cs, model, prim, registry=REGISTRY):
    """What a primitive's textures hold, or None: {"columns": {name: grid},
    "ids": feature id grid or None, "table": its table or None}. Texture coordinate 0
    only, the one a tile's mesh keeps."""
    ext = _structural(model)
    columns, ids, table = {}, None, None
    prim_ext = prim.ext_structural_metadata
    prim_ext = prim_ext() if callable(prim_ext) else prim_ext
    for i in (prim_ext.property_textures if prim_ext is not None and ext is not None else ()):
        if not 0 <= i < len(ext.property_textures):
            continue
        spec = ext.property_textures[i]
        for name, prop in spec.properties.items():
            cls = _class_property(ext, spec.class_property, name)
            pixels = _pixels(model, prop.index) if prop.tex_coord == 0 else None
            if pixels is None or cls is None or str(cls.type).rsplit(".", 1)[-1].upper() != "SCALAR":
                continue
            value = _channel_value(pixels, list(prop.channels))
            if value is None:
                continue
            numeric = value.astype(np.float64)
            if cls.normalized:
                numeric = numeric / float((1 << (8 * len(prop.channels))) - 1)
            grid = _number_or_codes(name, numeric, not cls.normalized, _enum_names(ext, cls), registry)
            if grid is not None:
                columns[name] = grid
    features = prim.ext_mesh_features
    features = features() if callable(features) else features
    for fid in (features.feature_ids if features is not None else ()):
        texture = fid.texture
        if texture is None or ids is not None or texture.tex_coord != 0:
            continue
        pixels = _pixels(model, texture.index)
        value = _channel_value(pixels, list(texture.channels)) if pixels is not None else None
        if value is None:
            continue
        if fid.null_feature_id is not None:
            value = np.where(value == fid.null_feature_id, -1, value)
        if fid.property_table is None or fid.property_table < 0:
            name = fid.label or "feature id"
            valid = value[value >= 0]
            uniq = np.unique(valid)
            codes = registry.codes_for(name, [str(int(v)) for v in uniq])
            if codes is not None and len(uniq):
                grid = np.zeros(value.shape, np.float32)
                grid[value >= 0] = codes[np.searchsorted(uniq, valid)]
                columns[name] = grid
            continue
        cells = read_table(cs, model, fid.property_table)
        if cells:
            names = sorted(cells)
            rows = [[cells[n][i] for n in names] for i in range(len(cells[names[0]]))]
            for n in names:
                column_values(n, cells[n], registry)
            ids, table = value.astype(np.int32), {"columns": names, "rows": rows}
    return {"columns": columns, "ids": ids, "table": table} if columns or ids is not None else None


def texel_values(texel, name, registry=REGISTRY):
    """Float32 grid of a column in a primitive's textures, None when it has none."""
    if name in texel["columns"]:
        return texel["columns"][name]
    table = texel.get("table")
    if table is None or name not in table["columns"]:
        return None
    i = table["columns"].index(name)
    per_row = column_values(name, [r[i] for r in table["rows"]], registry)
    if per_row is None:
        return None
    ids = texel["ids"]
    has = (ids >= 0) & (ids < len(per_row))
    out = np.zeros(ids.shape, np.float32)
    out[has] = per_row[ids[has]]
    return out


def content_key(url: str) -> str:
    """One key for a content URL however a client spells its query: scheme, host and path, plus the `url`
    parameter of a converter link (…/stream/tileset.json?url=<source>), which is what tells two of them apart.
    cesium-native appends the parent's query to a child's URL, so the full URL is no key."""
    try:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.scheme else parts.path
        inner = parse_qs(parts.query).get("url")
        return f"{base}?url={inner[0]}" if inner else base
    except ValueError:
        return url.split("?", 1)[0]


def _mat4(flat):
    """A 3D Tiles transform (16 numbers, column-major) as a 4x4, or None."""
    if not isinstance(flat, (list, tuple)) or len(flat) != 16:
        return None
    return np.asarray(flat, dtype=np.float64).reshape(4, 4).T


# A dataset has a place on the surface (native_backend._dataset_of). A box or a sphere hundreds of kilometres
# wide shows it by its centre, which lies deep under the surface. A region's centre is worked out on the
# ellipsoid, at its middle latitude and longitude, so its width has to be asked: wider than this from its centre
# to a corner, the middle of its chord is as deep as the 6,300 km from the Earth's centre asked of the others.
DATASET_MAX_REGION_M = 990_000.0


def region_too_wide(region) -> bool:
    """Is a 3D Tiles region (west, south, east, north in radians, ...) too wide to be a dataset? A tileset of
    the whole Earth that pages itself through external files (3dtiled's buildings: a quadtree of .json files)
    has such regions, a quarter of the globe each. Taken for datasets, each got an Empty at its centre,
    thousands of kilometres from its tiles, and Blender's grab (G) moves at the speed of its pivot's depth."""
    try:
        w, s, e, n = (float(v) for v in region[:4])
    except (TypeError, ValueError):
        return False
    if e < w:                                          # across the antimeridian
        e += 2.0 * np.pi
    half = 6_378_137.0 * 0.5 * float(np.hypot(n - s, (e - w) * np.cos((s + n) / 2.0)))
    return half > DATASET_MAX_REGION_M


def volume_centre_radius(bv, transform=None):
    """(ECEF centre, radius in metres) of a tileset.json boundingVolume, or None. Boxes and spheres are in the
    tile's frame (``transform``: its accumulated 4x4), regions are on the ellipsoid."""
    if not isinstance(bv, dict):
        return None
    try:
        if "region" in bv:
            from .traversal import geodetic_to_ecef
            w, s, e, n, lo, hi = (float(v) for v in bv["region"][:6])
            lat, lon = (s + n) / 2.0, (w + e) / 2.0
            c = geodetic_to_ecef(float(np.degrees(lat)), float(np.degrees(lon)), (lo + hi) / 2.0)
            r = 6_378_137.0 * 0.5 * float(np.hypot(n - s, (e - w) * np.cos(lat)))
            return tuple(float(v) for v in c), max(r, abs(hi - lo) / 2.0)
        if "sphere" in bv:
            c, r = np.array([*bv["sphere"][:3], 1.0], dtype=np.float64), float(bv["sphere"][3])
            axes = np.eye(3) * r
        elif "box" in bv:
            b = [float(v) for v in bv["box"][:12]]
            c = np.array([*b[:3], 1.0], dtype=np.float64)
            axes = np.array(b[3:12], dtype=np.float64).reshape(3, 3)
            r = float(np.sqrt((axes ** 2).sum()))
        else:
            return None
        if transform is not None:
            c = transform @ c
            r *= float(np.cbrt(abs(np.linalg.det(transform[:3, :3])))) or 1.0
        return tuple(float(v) for v in c[:3]), r
    except (TypeError, ValueError, IndexError):
        return None


FOOTPRINT_MAX_POINTS = 20_000             # per dataset: a footprint is an outline, not a survey


def parse_footprint(geom):
    """The rings of a dataset's ``extras.footprint`` (a GeoJSON Polygon or MultiPolygon in degrees) as a tuple of
    tuples of (lon, lat), or None. Holes are rings too: all of them are outlines. A ring needs 3 points."""
    if not isinstance(geom, dict):
        return None
    kind, coords = geom.get("type"), geom.get("coordinates")
    polys = [coords] if kind == "Polygon" else coords if kind == "MultiPolygon" else None
    if not isinstance(polys, list):
        return None
    rings, n = [], 0
    for poly in polys:
        for ring in poly if isinstance(poly, list) else ():
            try:
                pts = tuple((float(p[0]), float(p[1])) for p in ring)
            except (TypeError, ValueError, IndexError):
                continue
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts = pts[:-1]                         # GeoJSON closes its rings
            if len(pts) < 3 or not all(-360.0 <= x <= 360.0 and -90.0 <= y <= 90.0 for x, y in pts):
                continue
            n += len(pts)
            if n > FOOTPRINT_MAX_POINTS:
                break
            rings.append(pts)
    return tuple(rings) or None


def parse_heights(v):
    """``extras.heights`` ([min, max] metres) as a tuple of two floats, or None."""
    try:
        lo, hi = float(v[0]), float(v[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    return (lo, hi) if np.isfinite(lo) and np.isfinite(hi) else None


class TilesetMetadata:
    """Metadata of tileset.json files seen so far. Written from a Python thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self.tileset = {}        # {"name": value}
        self.by_content = {}     # content URL -> {"name": value}
        self.by_key = {}         # content_key(content URL) -> {"name": value}
        self.datasets = {}       # tileset.json URL -> [{url, key, props, centre, radius, footprint, heights}]
        self.footprints = {}     # content_key of a dataset's URL -> (rings of (lon, lat) degrees, heights or None)
        self.names = {}          # content URL, and content_key of it -> the value of its `NAME` semantic
        self.titles = {}         # tileset.json URL (as asked, and without its query) -> the tileset's own name
        self.version = 0         # goes up with every tileset.json that lists datasets

    def clear(self):
        with self._lock:
            self.tileset, self.by_content, self.by_key, self.datasets, self.names = {}, {}, {}, {}, {}
            self.titles, self.footprints = {}, {}
            self.version += 1

    def datasets_of(self, url) -> list:
        """The external tilesets a tileset.json lists (an aggregate's datasets), by the URL it was asked with."""
        with self._lock:
            return list(self.datasets.get(url) or self.datasets.get(url.split("?", 1)[0]) or ())

    def footprint_of(self, url):
        """(rings of (lon, lat) in degrees, (min, max) heights or None) of a dataset by its URL, or None."""
        with self._lock:
            return self.footprints.get(content_key(url))

    def title_of(self, url) -> str:
        """The name a tileset.json gives itself (tileset_title), by the URL it was asked with, or ""."""
        with self._lock:
            return self.titles.get(url) or self.titles.get(url.split("?", 1)[0]) or ""

    def note(self, url, doc, asked_url=None):
        groups = doc.get("groups") or []
        found = {}
        listed = []
        named = {}
        # 3D Tiles 1.1: a class property can carry the semantic NAME, whatever the property is called. A schema
        # behind a schemaUri is put in ``doc`` by note_tileset_json before this runs
        classes = ((doc.get("schema") or {}).get("classes") or {}) if isinstance(doc.get("schema"), dict) else {}
        name_prop = {c: p for c, d in classes.items() if isinstance(d, dict)
                     for p, pd in (d.get("properties") or {}).items()
                     if isinstance(pd, dict) and pd.get("semantic") == "NAME"}

        def semantic_name(entity):
            if not isinstance(entity, dict):
                return ""
            v = (entity.get("properties") or {}).get(name_prop.get(entity.get("class"), ""))
            return str(v).strip() if isinstance(v, (str, int)) else ""

        def dataset(tile, props, transform):
            """A tile that is another tileset: 3D Tiles metadata of class `dataset`, or a .json content that is
            not a cell of the same tree. True when it is one, or when it has content of its own to draw."""
            content = tile.get("content") or {}
            uri = content.get("uri") or content.get("url")
            if not uri:
                return bool(tile.get("contents"))
            meta = tile.get("metadata") if isinstance(tile.get("metadata"), dict) else {}
            extras = tile.get("extras") if isinstance(tile.get("extras"), dict) else {}
            external = urlsplit(uri).path.lower().endswith(".json")
            if not (meta.get("class") == "dataset" or (external and "cell" not in extras)):
                return not external
            bv = tile.get("boundingVolume")
            if isinstance(bv, dict) and "region" in bv and region_too_wide(bv["region"]):
                return not external                  # the same tileset paging itself over the whole Earth
            where = volume_centre_radius(tile.get("boundingVolume"), transform)
            if where is None:
                return True
            full = urljoin(url, uri)
            listed.append({"url": full, "key": content_key(full), "props": props, "centre": where[0],
                           "radius": where[1], "footprint": parse_footprint(extras.get("footprint")),
                           "heights": parse_heights(extras.get("heights"))})
            return True

        def walk(tile, inherited, transform, below=False):
            own = {**inherited, **_entity_properties(tile.get("metadata"))}
            local = _mat4(tile.get("transform"))
            if local is not None:
                transform = local if transform is None else transform @ local
            # an aggregate's datasets hang from grouping tiles alone: below a tile that draws something, or
            # below a dataset, a .json content is the same tileset paging itself (Google, a large mesh)
            below = below or dataset(tile, own, transform)
            tile_name = semantic_name(tile.get("metadata"))
            for content in ([tile["content"]] if tile.get("content") else []) + list(tile.get("contents") or []):
                nm = semantic_name(content.get("metadata")) or tile_name
                if nm and content.get("uri"):
                    named[urljoin(url, content["uri"])] = nm
                props = dict(own)
                group = content.get("group")
                if isinstance(group, int) and 0 <= group < len(groups):
                    props.update(_entity_properties(groups[group]))
                props.update(_entity_properties(content.get("metadata")))
                if props and content.get("uri"):
                    found[urljoin(url, content["uri"])] = props
            for child in tile.get("children") or []:
                walk(child, own, transform, below)

        if isinstance(doc.get("root"), dict):
            walk(doc["root"], {}, None)
        top = _entity_properties(doc.get("metadata"))
        title = semantic_name(doc.get("metadata"))[:TITLE_MAX] or tileset_title(doc)
        with self._lock:
            if title:
                self.titles.setdefault(url, title)
                if asked_url:
                    self.titles.setdefault(asked_url, title)
            self.tileset.update(top)
            self.by_content.update(found)
            self.by_key.update({content_key(k): v for k, v in found.items()})
            self.names.update(named)
            self.names.update({content_key(k): v for k, v in named.items()})
            if listed:
                self.footprints.update({d["key"]: (d["footprint"], d["heights"]) for d in listed if d["footprint"]})
                self.datasets[url] = listed
                if asked_url:
                    self.datasets[asked_url] = listed
                self.version += 1


TITLE_GENERIC = {"tileset", "untitled", "cloud", "root", "scene", "layer", "default", "name"}
TITLE_MAX = 40


def _low(d) -> dict:
    return {str(k).lower(): v for k, v in d.items()} if isinstance(d, dict) else {}


def tileset_title(doc) -> str:
    """The name a tileset.json gives itself, or "". The same rule as the 3dtiled project's ``datasetTitle``, so
    that both name a dataset alike: the first text of 2 to 80 characters that is not a generic word
    (TITLE_GENERIC: "tileset", "root", "scene"...), looked for in this order, keys in any case:

    1. ``asset.extras``: ``name``, ``title``, ``label``, then ``builder.name`` (3dtiled's aggregate builder
       names the tileset it writes there);
    2. the top level: ``name``, ``title``, ``label``;
    3. ``properties``: ``name``, ``title``;
    4. the tileset metadata, ``metadata.properties``: ``name``, ``title``;
    5. ``asset``: ``title``, ``name``; then ``schema.name``, and the first of ``layers``: ``name``, ``alias``;
    6. a description: ``asset.extras.description``, then the top-level ``description``.

    The semantic NAME comes before all of these: the caller reads it, since it knows the schema. Kept short
    (TITLE_MAX): the list entry, the root Empty and the collection are named after it."""
    if not isinstance(doc, dict):
        return ""
    top = _low(doc)
    asset = _low(top.get("asset"))
    extras = _low(asset.get("extras"))
    builder = _low(extras.get("builder"))
    props = _low(top.get("properties"))
    meta = _low(_entity_properties(top.get("metadata")))
    schema = _low(top.get("schema"))
    layers = top.get("layers")
    layer = _low(layers[0]) if isinstance(layers, list) and layers else {}
    for v in (extras.get("name"), extras.get("title"), extras.get("label"), builder.get("name"),
              top.get("name"), top.get("title"), top.get("label"),
              props.get("name"), props.get("title"),
              meta.get("name"), meta.get("title"),
              asset.get("title"), asset.get("name"), schema.get("name"),
              layer.get("name"), layer.get("alias"),
              extras.get("description"), top.get("description")):
        if not isinstance(v, str):
            continue
        t = " ".join(v.split())
        if 2 <= len(t) <= 80 and t.lower() not in TITLE_GENERIC:
            return t[:TITLE_MAX]
    return ""


def _entity_properties(entity):
    return dict(entity.get("properties") or {}) if isinstance(entity, dict) else {}


TILESET_METADATA = TilesetMetadata()


SCHEMA_TIMEOUT_S = 8.0     # the tileset.json waits for its schema file this long at most
SCHEMA_MAX_BYTES = 4 << 20
_schemas = {}              # schema URL -> its JSON (a dict), or None when it could not be read: asked once
_schemas_lock = threading.Lock()


def schema_url(base: str, uri: str):
    """(URL of a ``schemaUri`` seen from the tileset.json at ``base``, same server?). A relative URI without a
    query takes the tileset's own (a key or a signature there covers the files beside it)."""
    full = urljoin(base, uri)
    b, f = urlsplit(base), urlsplit(full)
    same = (b.scheme, b.netloc) == (f.scheme, f.netloc)
    if same and b.query and not f.query and not urlsplit(uri).netloc:
        full = f._replace(query=b.query).geturl()
    return full, same


def fetch_schema(base: str, uri: str, headers=None, opener=None):
    """The 3D Tiles 1.1 schema a tileset.json points to with ``schemaUri``, or None. One request per schema URL
    for the session, failures included. The tileset's request headers go along to its own server only."""
    full, same = schema_url(base, uri)
    if urlsplit(full).scheme not in ("http", "https"):
        return None
    from ..online import allowed, is_remote
    if is_remote(full) and not allowed():            # Blender's Allow Online Access
        return None
    with _schemas_lock:
        if full in _schemas:
            return _schemas[full]
    schema = None
    try:
        import urllib.request
        h = {"User-Agent": "blender_ogc3dtiles (cesium-native)"}
        if same:
            h.update({str(k): str(v) for k, v in dict(headers or {}).items()
                      if str(k).lower() not in ("accept-encoding", "host", "content-length")})
        req = urllib.request.Request(full, headers=h)
        with (opener or urllib.request.urlopen)(req, timeout=SCHEMA_TIMEOUT_S) as r:    # noqa: S310
            got = json.loads(r.read(SCHEMA_MAX_BYTES + 1)[:SCHEMA_MAX_BYTES])
        if isinstance(got, dict) and isinstance(got.get("classes"), dict):
            schema = got
    except Exception:                                # noqa: BLE001 — no schema: names fall back to `name`
        schema = None
    with _schemas_lock:
        _schemas[full] = schema
    return schema


def note_tileset_json(url, data, headers=None, opener=None):
    """Collect the metadata of a tileset.json. Anything else is left alone. A schema kept in another file
    (``schemaUri``) is fetched when the tileset uses metadata, for the NAME semantic: this waits for it."""
    if b'"root"' not in data or (b'"metadata"' not in data and b'.json' not in data
                                 and b'"name"' not in data and b'"title"' not in data
                                 and b'"label"' not in data and b'"description"' not in data):
        return
    try:
        doc = json.loads(data)
    except ValueError:
        return
    if isinstance(doc, dict):
        if (b'"metadata"' in data and not isinstance(doc.get("schema"), dict)
                and isinstance(doc.get("schemaUri"), str) and doc["schemaUri"].strip()):
            schema = fetch_schema(url, doc["schemaUri"].strip(), headers, opener)
            if schema is not None:
                doc["schema"] = schema
        TILESET_METADATA.note(url.split("?", 1)[0], doc, asked_url=url)


def _clean_text(v):
    if not isinstance(v, str):
        return None
    t = v.strip()
    return None if t.lower() in _NO_DATA_TEXT else t


def column_values(name, cells, registry=REGISTRY):
    """Per-row values of a column as an array (float32 numbers, int32 class
    codes), registering what it finds. None when it can't be an attribute."""
    cells = [None if isinstance(v, str) and _clean_text(v) is None else v for v in cells]
    present = [v for v in cells if v is not None]
    if not present:
        return None
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present):
        col = np.array([np.nan if v is None else float(v) for v in cells], np.float64)
        registry.note_range(name, col)
        known = registry.get(name)
        if known is None or known.kind != "number":
            return None
        return np.nan_to_num(col, nan=0.0).astype(np.float32)
    if all(isinstance(v, str) for v in present):
        texts = [_clean_text(v) for v in cells]
        kept = [t for t in texts if t is not None]
        if not kept:
            return None
        known = registry.get(name)
        if known is None and len(kept) >= _MIN_ROWS_FOR_ID_TEST and len(set(kept)) == len(kept):
            return None        # UUIDs and such: lookup only
        return registry.codes_for(name, texts)
    return None


def vertex_attributes(feature_ids, table, wanted, registry=REGISTRY, per_row=None):
    """{attribute name: per-vertex array} of the ``wanted`` columns of a tile.
    Vertices without a feature get 0: no class, below any number range.
    ``per_row``: {column: value per row} already worked out for this table (``combine``, in the load thread);
    a column it lacks is worked out here from the table's rows."""
    ids = np.asarray(feature_ids, np.int64)
    has = ids >= 0
    everyone = bool(has.all())
    rows_of = None if everyone else ids[has]         # once, not once per column
    out = {}
    for name in wanted:
        if name not in table["columns"]:
            continue
        values = per_row.get(name) if per_row else None
        if values is None:
            i = table["columns"].index(name)
            values = column_values(name, [r[i] for r in table["rows"]], registry)
        if values is None:
            continue
        if everyone:
            per_vert = values[ids]
        else:
            per_vert = np.zeros(len(ids), values.dtype)
            per_vert[has] = values[rows_of]
        out[attribute_name(name)] = per_vert
    return out
