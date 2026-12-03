"""native_mesh, feature_meta: a tile's arrays converted in fewer passes (round 10) hold the values the chains
of numpy calls they replace gave. Each old chain is written out here and compared."""
import numpy as np
import pytest

from blender_ogc3dtiles.tileset import feature_meta
from blender_ogc3dtiles.tileset import native_mesh as nm

YUP = nm._YUP_TO_ZUP3


def _transforms():
    rng = np.random.default_rng(7)
    eye = np.eye(4)
    moved = np.eye(4)
    moved[:3, 3] = (4.5e6, -1.25e5, 4.4e6)
    turned = np.eye(4)
    turned[:3, :3] = np.linalg.qr(rng.standard_normal((3, 3)))[0] * 1.7
    turned[:3, 3] = (12.5, -3.0, 870.25)
    return {"none": eye, "translation": moved, "rotation, scale, translation": turned}


@pytest.mark.parametrize("kind", list(_transforms()))
@pytest.mark.parametrize("n", [1, 7, 500, 9000])
def test_positions_match_the_two_matrix_products(kind, n):
    """The same numbers as ``(pos @ R.T + t) @ Y-up-to-Z-up``: float32 as stored without a node transform,
    float64 with one (rounded to float32 once the centroid is subtracted, see the next test)."""
    T = _transforms()[kind]
    pos = ((np.random.default_rng(n).random((n, 3), dtype=np.float32) - 0.5) * 400).astype(np.float32)
    old = (pos.astype(np.float64) @ T[:3, :3].T + T[:3, 3]) @ YUP.T
    new = nm.zup_positions(pos, T)
    assert new.dtype == (np.float32 if kind == "none" else np.float64)
    assert new.flags.c_contiguous and new.flags.owndata
    assert np.array_equal(new, old)
    assert nm.zup_positions(pos[::2], T).shape == (len(pos[::2]), 3)          # a view with a stride


def test_a_node_translation_the_size_of_the_earth_costs_no_precision():
    """A Google Photorealistic tile: positions within 200 m of the tile's origin, and a node translation of
    4,600 km. Rounded to float32 before the centroid was subtracted (until round 10), each vertex moved by
    up to 0.4 m; now by less than a hundredth of a millimetre."""
    rng = np.random.default_rng(41)
    T = np.eye(4)
    T[:3, :3] = np.linalg.qr(rng.standard_normal((3, 3)))[0]
    T[:3, 3] = (4_642_640.3, 1_028_772.6, -4_236_011.9)
    pos = ((rng.random((4000, 3), dtype=np.float32) - 0.5) * 400).astype(np.float32)
    exact = (pos.astype(np.float64) @ T[:3, :3].T + T[:3, 3]) @ YUP.T
    p = nm.finalize_payload({"verts": nm.zup_positions(pos, T), "faces": np.zeros((0, 3), np.int32), "points": True,
                             "materials": []})
    now = np.abs(p["verts"].astype(np.float64) + p["offset"] - exact).max()
    before = exact.astype(np.float32).astype(np.float64)
    before = np.abs((before - before.mean(axis=0)).astype(np.float32) + before.mean(axis=0) - exact).max()
    assert now < 2e-5 and before > 0.2
    assert p["verts"].dtype == np.float32 and np.abs(p["verts"]).max() < 400


@pytest.mark.parametrize("n", [0, 1, 2, 63, 64, 1000, 8193, 50_000])
def test_centred_vertices_and_their_centroid_to_the_bit(n):
    rng = np.random.default_rng(n + 1)
    for dtype in (np.float32, np.float64):
        stored = ((rng.random((n, 3)) - 0.5) * 3000 + (1e5, -40.0, 7.0)).astype(dtype)
        V = np.asarray(stored, dtype=np.float64)
        offset = V.mean(axis=0) if len(V) else np.zeros(3)
        old = (V - offset).astype(np.float32)
        new, new_offset = nm.centred(stored)
        assert new.dtype == np.float32 and new.flags.c_contiguous
        assert new_offset.tobytes() == np.asarray(offset, np.float64).tobytes()
        assert new.tobytes() == old.tobytes()


@pytest.mark.parametrize("n", [64, 65, 100, 101, 999, 4096, 30_001])
def test_spread_is_numpys_percentile_to_the_bit(n):
    rng = np.random.default_rng(n)
    for dtype in (np.float32, np.float64):
        stored = ((rng.random((n, 3)) - 0.5) * rng.choice([1.0, 250.0, 1e4])).astype(dtype)
        stored[:, 1] = np.round(stored[:, 1] * 8) / 8 + 3.0      # ties
        V = np.asarray(stored, dtype=np.float64)
        offset = V.mean(axis=0)
        old = np.percentile(V - offset, [5.0, 95.0], axis=0)
        assert nm.spread_5_95(stored, offset).tobytes() == old.tobytes()
    stored[3, 2] = np.nan                                        # numpy: no percentile for that column
    new = nm.spread_5_95(stored, offset)
    assert np.isnan(new[:, 2]).all() and np.isfinite(new[:, :2]).all()


def test_point_spacing_of_a_point_tile_unchanged():
    rng = np.random.default_rng(3)
    stored = (rng.random((5000, 3), dtype=np.float32) * (80.0, 60.0, 2.0)).astype(np.float32)
    V = stored.astype(np.float64)
    V = V - V.mean(axis=0)
    lo, hi = np.percentile(V, [5.0, 95.0], axis=0)
    ext = np.sort(hi - lo)[::-1]
    old = float(np.sqrt(max(ext[0] * ext[1], 1e-9) / (0.9 * len(V))))
    p = nm.finalize_payload({"verts": stored, "faces": np.zeros((0, 3), np.int32), "points": True, "materials": []})
    assert p["point_spacing"] == old
    assert p["verts"].tobytes() == V.astype(np.float32).tobytes()


@pytest.mark.parametrize("kind", list(_transforms()))
def test_normals_match_both_normalisations(kind):
    T = _transforms()[kind]
    rng = np.random.default_rng(11)
    nrm = rng.standard_normal((4000, 3)).astype(np.float32)
    nrm[5] = 0.0                                                 # a zero normal points up
    nrm[6] = (0.0, 3.0, 0.0)
    R = T[:3, :3]
    nn = nrm.astype(np.float64) @ np.linalg.inv(R).T.T @ YUP.T
    norms = np.linalg.norm(nn, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    first = (nn / norms).astype(np.float32)
    length = np.linalg.norm(first, axis=1, keepdims=True)
    old = np.where(length > 1e-8, first / np.maximum(length, 1e-8), np.float32((0.0, 0.0, 1.0)))
    old = np.ascontiguousarray(old, dtype=np.float32)
    new = nm.unit_zup_normals(nrm, T)
    assert new.dtype == np.float32 and new.flags.c_contiguous
    assert np.array_equal(new, old)
    assert new[5].tolist() == [0.0, 0.0, 1.0]


def test_triangles_checked_without_a_copy_when_none_goes():
    rng = np.random.default_rng(5)
    for dtype in (np.uint8, np.uint16, np.uint32, np.int64):
        n = 200
        tris = rng.integers(0, n, (3000, 3)).astype(dtype)
        tris[10] = (4, 4, 9)                                     # uses a vertex twice
        tris[11] = (1, 2, 1)
        wide = tris.astype(np.int64)
        if dtype is not np.uint8:
            wide[12] = tris[12] = (0, 1, n + 3)                  # a vertex that is not there
        ok = (wide[:, 0] != wide[:, 1]) & (wide[:, 1] != wide[:, 2]) & (wide[:, 0] != wide[:, 2])
        ok &= (wide < n).all(axis=1)
        new = nm.checked_triangles(tris, n)
        assert new.dtype == np.int64 and np.array_equal(new, wide[ok])
    clean = np.array([[0, 1, 2], [2, 1, 3]], np.uint16)
    assert np.array_equal(nm.checked_triangles(clean, 4), clean)
    assert len(nm.checked_triangles(np.zeros((0, 3), np.uint16), 4)) == 0


def test_loop_uvs_match_index_then_flip():
    rng = np.random.default_rng(9)
    uv = rng.random((700, 2), dtype=np.float32) * 3 - 1
    corners = rng.integers(0, 700, 5000 * 3).astype(np.int64)
    old = uv[corners]
    old[:, 1] = 1.0 - old[:, 1]
    new = nm.loop_uvs(uv, corners)
    assert new.dtype == np.float32 and new.flags.c_contiguous
    assert new.tobytes() == old.tobytes()


@pytest.mark.parametrize("factor", [1.0, 2.5])
def test_splat_rotation_and_scale_to_the_bit(factor):
    rng = np.random.default_rng(13)
    for dtype in (np.float32, np.float64):
        rot = rng.standard_normal((3000, 4)).astype(dtype)
        rot[4] = 0.0                                             # no rotation given: left as it is
        scl = (rng.random((3000, 3)) * 0.2).astype(dtype)
        r = rot.astype(np.float64)
        s = scl.astype(np.float64) * factor
        r = r[:, [0, 2, 1, 3]] * np.array([1.0, -1.0, 1.0, 1.0])
        s = s[:, [0, 2, 1]]
        norm = np.linalg.norm(r, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        old_rot = (r / norm)[:, [3, 0, 1, 2]].astype(np.float32)
        new_rot, new_scl = nm.splat_rotation_scale(rot, scl, factor)
        assert new_rot.tobytes() == old_rot.tobytes()
        assert new_scl.tobytes() == s.astype(np.float32).tobytes()
        assert new_rot.flags.c_contiguous and new_scl.flags.c_contiguous


def test_splat_base_to_the_bit():
    rng = np.random.default_rng(17)
    n = 2000
    cols = rng.random((n, 4), dtype=np.float32)
    old = np.empty((n, 4), dtype=np.float32)
    np.subtract(cols[:, :3], 0.5, out=old[:, :3])
    old[:, :3] /= nm.SPLAT_SH_C0
    old[:, 3] = cols[:, 3]
    p = {"verts": np.zeros((n, 3), np.float32), "splats": True, "colors": cols,
         "splat_rotation": np.zeros((n, 4), np.float32), "splat_scale": np.ones((n, 3), np.float32)}
    nm._splat_ready(p)
    assert p["splat_base"].tobytes() == old.tobytes()


def _old_vertex_columns(parts, n_total, registry):
    """feature_meta.vertex_columns as it was before round 10."""
    names = {name for _n, cols in parts for name in cols}
    out = {}
    for name in sorted(names):
        known = registry.get(name)
        values = np.zeros(n_total, np.float64)
        has = np.zeros(n_total, bool)
        enum, at, integers = {}, 0, True
        for n, cols in parts:
            if name in cols:
                arr, names_of = cols[name]
                values[at:at + n] = arr
                has[at:at + n] = True
                enum = enum or names_of
                integers = integers and arr.dtype.kind in "iu"
            at += n
        uniq = np.unique(values[has])
        as_class = known.kind == "class" if known is not None else bool(enum) or (
            integers and len(uniq) <= feature_meta._MAX_POINT_CLASSES)
        if not as_class:
            registry.note_range(name, values[has], robust=True)
            known = registry.get(name)
            if known is not None and known.kind == "number":
                out[feature_meta.attribute_name(name)] = values.astype(np.float32)
            continue
        codes = registry.codes_for(name, [enum.get(int(v), str(int(v))) for v in uniq])
        if codes is None:
            continue
        coded = np.zeros(n_total, np.int32)
        coded[has] = codes[np.searchsorted(uniq, values[has])]
        out[feature_meta.attribute_name(name)] = coded
    return out


def _columns(rng, n):
    return {"classification": (rng.choice(np.array([2, 5, 6, 9, 64], np.uint8), n), feature_meta._LAS_NAMES),
            "returns": (rng.integers(1, 5, n).astype(np.uint8), {}),
            "source": (rng.integers(0, 40_000, n).astype(np.uint16), {}),        # too many values: a number
            "intensity": (rng.integers(0, 65535, n).astype(np.float32), {}),
            "gps": (rng.random(n) * 1e5, {}),
            "signed": (rng.integers(-3, 4, n).astype(np.int8), {})}


@pytest.mark.parametrize("split", [False, True])
def test_point_columns_as_before(split):
    """One primitive (the fast way: no mask, counting for small integers) and two, one of them without a
    column; twice over, so that the second tile finds the columns known."""
    rng = np.random.default_rng(21)
    old_reg, new_reg = feature_meta.Registry(), feature_meta.Registry()
    for _tile in range(2):
        n = 3000
        cols = _columns(rng, n)
        if split:
            a = {k: (v[:1000], e) for k, (v, e) in cols.items()}
            b = {k: (v[1000:], e) for k, (v, e) in cols.items() if k != "returns"}
            parts = [(1000, a), (2000, b)]
        else:
            parts = [(n, cols)]
        old = _old_vertex_columns(parts, n, old_reg)
        new = feature_meta.vertex_columns(parts, n, new_reg)
        assert sorted(old) == sorted(new) and len(new) == 6
        for name in old:
            assert new[name].dtype == old[name].dtype and new[name].flags.c_contiguous, name
            assert new[name].tobytes() == old[name].tobytes(), name
        assert old_reg.columns() == new_reg.columns()
        for name, kind, *_ in old_reg.columns():
            assert old_reg.classes(name) == new_reg.classes(name)
            assert old_reg.get(name).filled == new_reg.get(name).filled


def test_the_build_gets_arrays_it_takes_without_a_copy():
    """What Blender's ``foreach_set`` copies at once: contiguous, float32 or C int."""
    rng = np.random.default_rng(23)
    V = rng.random((400, 3))
    F = rng.integers(0, 400, (900, 3)).astype(np.int32)
    p = nm.finalize_payload({"verts": V, "faces": F, "face_mat": np.zeros(900, np.int32), "materials": [],
                             "normals": rng.standard_normal((400, 3))})
    for key, kind in (("verts", "f"), ("normals", "f"), ("faces", "i"), ("face_mat", "i"), ("edges", "i"),
                      ("corner_edge", "i"), ("loop_start", "I")):
        a = p[key]
        assert a.flags.c_contiguous and a.dtype.char == kind, key


def _old_edges(F, n_verts):
    """native_mesh._topology's edges as they were before round 10: a stable argsort of the edge keys."""
    a = F.astype(np.int64)
    b = np.roll(a, -1, axis=1)
    key = (np.minimum(a, b) << 32 | np.maximum(a, b)).ravel()
    order = np.argsort(key, kind="stable")
    ks = key[order]
    first = np.empty(len(ks), dtype=bool)
    first[0] = True
    np.not_equal(ks[1:], ks[:-1], out=first[1:])
    uniq = ks[first]
    corner_edge = np.empty(len(ks), dtype=np.intc)
    corner_edge[order] = np.cumsum(first) - 1
    edges = np.empty((len(uniq), 2), dtype=np.intc)
    edges[:, 0] = uniq >> 32
    edges[:, 1] = uniq & 0xFFFFFFFF
    return edges, corner_edge


@pytest.mark.parametrize("normals", [False, True])
def test_edges_from_sorted_keys_match_the_stable_argsort(normals, monkeypatch):
    """A closed-ish random mesh, edges shared by one, two and more faces; and the same through the argsort
    (a tile too large for the packed keys)."""
    rng = np.random.default_rng(31)
    n = 1500
    V = rng.random((n, 3)) * 50
    F = rng.integers(0, n, (6000, 3)).astype(np.int32)
    F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])]
    F = np.concatenate([F, F[:500, ::-1], F[:200]])              # edges of two and of four faces
    out = []
    for bits in (nm._EDGE_VERTEX_BITS, 4):                       # 4 bits: 16 vertices at most, so the argsort
        monkeypatch.setattr(nm, "_EDGE_VERTEX_BITS", bits)
        p = {"verts": V.astype(np.float32), "faces": F.copy(), "points": False}
        if normals:
            p["normals"] = np.zeros((n, 3), np.float32)
        nm._topology(p)
        edges, corner_edge = _old_edges(F, n)
        assert p["edges"].tobytes() == edges.tobytes() and p["corner_edge"].tobytes() == corner_edge.tobytes()
        assert ("sharp_edge" in p) == (not normals)
        out.append(p)
    if not normals:
        assert out[0]["sharp_edge"].tobytes() == out[1]["sharp_edge"].tobytes() and out[0]["sharp_edge"].any()


def test_feature_columns_from_the_load_thread_match_the_ones_worked_out_at_the_build():
    """vertex_attributes with the values per row that combine() keeps: the same arrays as from the table's
    rows, for numbers, text classes, a column of unique texts (no attribute) and vertices without a feature."""
    rng = np.random.default_rng(51)
    n_rows = 300
    table = {"columns": ["height", "use", "id", "year"],
             "rows": [[float(rng.random() * 30) if i % 9 else None, ["home", "office", "shed", ""][i % 4], "id-%04d" % i,
                       int(1900 + i % 120)] for i in range(n_rows)]}
    for with_holes in (False, True):
        ids = rng.integers(0, n_rows, 5000).astype(np.int32)
        if with_holes:
            ids[::7] = -1
        old_reg, new_reg = feature_meta.Registry(), feature_meta.Registry()
        cells = {c: [r[i] for r in table["rows"]] for i, c in enumerate(table["columns"])}
        per_row = {}
        for name in table["columns"]:                            # what combine() does in the load thread
            feature_meta.column_values(name, cells[name], old_reg)
            values = feature_meta.column_values(name, cells[name], new_reg)
            if values is not None:
                per_row[name] = values
        assert sorted(per_row) == ["height", "use", "year"]      # unique texts: lookup only
        old = feature_meta.vertex_attributes(ids, table, table["columns"], old_reg)
        new = feature_meta.vertex_attributes(ids, table, table["columns"], new_reg, per_row=per_row)
        assert sorted(old) == sorted(new) and len(new) == 3
        for name in old:
            assert new[name].dtype == old[name].dtype and new[name].tobytes() == old[name].tobytes(), name
        assert old_reg.classes("use") == new_reg.classes("use")
