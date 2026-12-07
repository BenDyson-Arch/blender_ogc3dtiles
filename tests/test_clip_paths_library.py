"""Clipping outlines, local / UNC tileset paths, tileset libraries, cache cap."""
import math
import os
import sqlite3
import types

import pytest

from blender_ogc3dtiles import cachectl, clipping, library, paths


# ── clipping ──────────────────────────────────────────────────────────────────

def test_edge_loops_square_and_polyline():
    square = [(0, 1), (1, 2), (2, 3), (3, 0)]
    loops = clipping.edge_loops(square)
    assert len(loops) == 1 and sorted(loops[0]) == [0, 1, 2, 3]
    # open polyline (curve drawn without its closing edge) is closed implicitly
    loops = clipping.edge_loops([(10, 11), (11, 12), (12, 13)])
    assert loops == [[10, 11, 12, 13]]
    # two islands in one object → two polygons
    two = square + [(4, 5), (5, 6), (6, 4)]
    assert sorted(len(lp) for lp in clipping.edge_loops(two)) == [3, 4]


def test_boundary_edges_of_grid():
    # 2 quads sharing edge (1, 4): boundary has 6 edges, the shared one dropped
    faces = [(0, 1, 4, 3), (1, 2, 5, 4)]
    b = clipping.boundary_edges([], faces)
    assert len(b) == 6 and (1, 4) not in b
    loops = clipping.edge_loops(b)
    assert len(loops) == 1 and len(loops[0]) == 6


def test_loops_to_lonlat_around_origin():
    origin = (41.9022, 12.4539, 30.0)
    loop = [(-50, -50, 0), (50, -50, 0), (50, 50, 0), (-50, 50, 0)]
    (poly,) = clipping.loops_to_lonlat([loop], origin)
    lons = [math.degrees(p[0]) for p in poly]
    lats = [math.degrees(p[1]) for p in poly]
    assert abs(sum(lons) / 4 - 12.4539) < 1e-6 and abs(sum(lats) / 4 - 41.9022) < 1e-6
    # 100 m east-west ≈ 0.0012° of longitude at 41.9° N
    assert 0.0011 < max(lons) - min(lons) < 0.0013


def test_clip_specs_masks():
    polys = [[[0, 0], [1, 0], [1, 1]], [[2, 2], [3, 2], [3, 3]]]
    item = types.SimpleNamespace(uid="abc", clip_mode="CUT_ANY")
    uids = ["clip_abc_p0", "clip_abc_p1"]
    for mode in clipping.MODE_OPS:                    # a mode switch needs no new mask
        item.clip_mode = mode
        specs = clipping.clip_specs(item, polys)
        assert [x["uid"] for x in specs] == uids and not any(x["invert"] for x in specs)
    assert clipping.clip_specs(item, []) == []
    many = polys * 5                                  # over the GPU texture budget
    item.clip_mode = "KEEP_ANY"
    (s,) = clipping.clip_specs(item, many)
    assert s["uid"] == "clip_abc_u" and len(s["polygons"]) == 10
    item.clip_mode = "CUT_ALL"                        # an overlap can't use a union
    assert len(clipping.clip_specs(item, many)) == 10


def test_clip_excluders():
    polys = [[[0, 0], [1, 0], [1, 1]], [[2, 2], [3, 2], [3, 3]]]
    item = types.SimpleNamespace(uid="abc", clip_mode="CUT_ANY")
    (s,) = clipping.clip_excluders(item, polys, n_boxes=1)    # cut whatever the box says
    assert not s["invert"] and len(s["polygons"]) == 2
    item.clip_mode = "KEEP_ALL"
    ex = clipping.clip_excluders(item, polys, n_boxes=1)      # outside one is enough
    assert len(ex) == 2 and all(s["invert"] and len(s["polygons"]) == 1 for s in ex)
    item.clip_mode = "KEEP_ANY"
    (s,) = clipping.clip_excluders(item, polys)
    assert s["invert"] and len(s["polygons"]) == 2
    assert not s.get("and")
    (s,) = clipping.clip_excluders(item, polys, n_boxes=1)    # a box may keep the tile
    assert s["and"] and s["invert"]
    item.clip_mode = "CUT_ALL"
    ex = clipping.clip_excluders(item, polys)                 # every polygon must agree
    assert len(ex) == 2 and all(s["and"] and not s["invert"] for s in ex)
    (s,) = clipping.clip_excluders(item, polys[:1])
    assert not s["invert"] and not s.get("and")
    (s,) = clipping.clip_excluders(item, polys[:1], n_boxes=1)
    assert s["and"]
    assert clipping.clip_excluders(item, []) == []


def _inside_from_edges(edges, x, y):
    """The shader group's math (clip_nodes._edge_group), in plain Python."""
    above = [y - e[1] > 0 for e in edges]
    acc = 0.0
    for i, (ex, ey, k) in enumerate(edges):
        acc += (above[i] - above[(i + 1) % len(edges)]) * (x < (y - ey) * k + ex)
    return abs(acc) > 0.5


def test_polygon_edges_match_a_reference():
    concave = [(0, 0), (4, 0), (4, 4), (2, 1), (0, 4)]           # a notch from above
    edges = clipping.polygon_edges(concave)
    assert edges[0] == (0, 0, 0.0)                               # horizontal: never crosses
    cases = {(1, 1): True, (3, 1): True, (2, 0.5): True, (2, 3): False, (5, 1): False,
             (-1, 1): False, (1, -1): False, (0.5, 3): True, (3.5, 3): True}
    for (x, y), want in cases.items():
        assert _inside_from_edges(edges, x, y) is want, (x, y)
    # either winding, and a wide coordinate range with a near-horizontal edge
    big = [(1000.0, 5000.0), (9000.0, 5000.001), (9000.0, 9000.0), (1000.0, 9000.0)]
    for loop in (big, big[::-1]):
        e = clipping.polygon_edges(loop)
        assert _inside_from_edges(e, 5000.0, 7000.0) and not _inside_from_edges(e, 500.0, 7000.0)
        assert not _inside_from_edges(e, 5000.0, 4999.0)


def test_split_polygons():
    n = clipping.POLYGON_SHADER_EDGES
    assert clipping.split_polygons([[(0, 0)] * 3, [(0, 0)] * (n + 1), [(0, 0)] * n]) == ([0, 2], [1])
    # past what the attributes hold, outlines become masks
    many = [[(0, 0)] * n] * (clipping.SHADER_SLOTS // n + 1)
    small, dense = clipping.split_polygons(many)
    assert dense == [len(many) - 1] and small == list(range(len(many) - 1))


def test_padded_edges_keep_the_winding():
    concave = [(0, 0), (4, 0), (4, 4), (2, 1), (0, 4)]
    edges = clipping.padded_edges(concave)
    assert len(edges) == clipping.edge_slots(len(concave)) == 8
    for (x, y), want in {(1, 1): True, (2, 3): False, (5, 1): False, (0.5, 3): True}.items():
        assert _inside_from_edges(edges, x, y) is want, (x, y)
    full = [(float(i), float(i * i % 7)) for i in range(8)]
    assert len(clipping.padded_edges(full)) == 8


I4 = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def test_obb_vs_box():
    box = clipping.ecef_to_unit_box(I4, I4, (10, 0, 0), (2, 3, 4))  # x 8..12, y -3..3, z -4..4
    small = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    assert clipping.obb_vs_box((10, 0, 0), small, box) == 1
    assert clipping.obb_vs_box((12, 0, 0), small, box) == 0         # across a face
    assert clipping.obb_vs_box((20, 0, 0), small, box) == -1
    assert clipping.obb_vs_box((10, 0, 3.5), [[0, 0, 1], [1, 0, 0], [0, 1, 0]], box) == 0
    tall = [[1, 0, 0], [0, 1, 0], [0, 0, 100]]
    assert clipping.obb_vs_box((10, 0, 0), tall, box) == 0          # goes through it
    # the box's own transform is applied: moved 100 up and turned 90 degrees
    turned = [[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 100], [0, 0, 0, 1]]
    box = clipping.ecef_to_unit_box(I4, turned, (10, 0, 0), (2, 3, 4))
    assert clipping.obb_vs_box((0, 10, 100), small, box) == 1
    assert clipping.obb_vs_box((10, 0, 100), small, box) == -1
    # and large ECEF-like coordinates stay exact
    far = [[1, 0, 0, 4.5e6], [0, 1, 0, 1e6], [0, 0, 1, 4.3e6], [0, 0, 0, 1]]
    box = clipping.ecef_to_unit_box(far, I4, (0, 0, 0), (1, 1, 1))
    assert clipping.obb_vs_box((4.5e6 + 0.5, 1e6, 4.3e6), [[.1, 0, 0], [0, .1, 0], [0, 0, .1]], box) == 1


def test_boxes_cut_per_mode():
    a = clipping.ecef_to_unit_box(I4, I4, (0, 0, 0), (2, 2, 2))
    b = clipping.ecef_to_unit_box(I4, I4, (10, 0, 0), (2, 2, 2))
    small = [[.5, 0, 0], [0, .5, 0], [0, 0, .5]]
    in_a, far = (0, 0, 0), (100, 0, 0)
    assert clipping.boxes_cut(in_a, small, [a, b], "CUT_ANY")        # inside one
    assert not clipping.boxes_cut(far, small, [a, b], "CUT_ANY")
    assert not clipping.boxes_cut(in_a, small, [a, b], "CUT_ALL")    # not in both
    assert clipping.boxes_cut(in_a, small, [a, a], "CUT_ALL")
    assert clipping.boxes_cut(far, small, [a, b], "KEEP_ANY")        # outside every one
    assert not clipping.boxes_cut(in_a, small, [a, b], "KEEP_ANY")
    assert clipping.boxes_cut(in_a, small, [a, b], "KEEP_ALL")       # outside one is enough
    assert not clipping.boxes_cut(in_a, small, [a, a], "KEEP_ALL")


def test_clip_mode_semantics():
    """Brute-force each mode on two overlapping intervals + the combine ops."""
    inside = {"A": lambda x: 0 <= x <= 2, "B": lambda x: 1 <= x <= 3}
    expect = {"CUT_ANY": {0.5, 1.5, 2.5}, "CUT_ALL": {1.5},
              "KEEP_ANY": {-1, 4}, "KEEP_ALL": {-1, 0.5, 2.5, 4}}
    for mode, cut_set in expect.items():
        op, outside = clipping.mode_op(mode)
        comb = max if op == "MAXIMUM" else min
        for x in (-1, 0.5, 1.5, 2.5, 4):
            terms = [(not f(x)) if outside else f(x) for f in inside.values()]
            assert bool(comb(terms)) == (x in cut_set), (mode, x)


def test_mode_attrs_match_modes():
    """The material chain (MAX or MIN of inside, then maybe invert) gives the
    same answer as the (op, per-volume term) definition of each mode."""
    cases = [(0, 0), (0, 1), (1, 0), (1, 1)]
    for mode in clipping.MODE_OPS:
        op, outside = clipping.mode_op(mode)
        any_, invert = clipping.mode_attrs(mode)
        for a, b in cases:
            terms = [1 - a, 1 - b] if outside else [a, b]
            want = (max if op == "MAXIMUM" else min)(terms)
            x = max(a, b) if any_ else min(a, b)
            assert abs(x - invert) == want, (mode, a, b)


def test_box_extent():
    c, h = clipping.box_extent([(-1, -2, 0), (3, 2, 0)] * 4)
    assert c == (1, 0, 0) and h[0] == 2 and h[1] == 2 and h[2] == 1e-6


# ── paths ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("src,url", [
    (r"C:\Data\site\tileset.json", "file:///C:/Data/site/tileset.json"),
    ("C:/Data/my site/tileset.json", "file:///C:/Data/my%20site/tileset.json"),
    (r"\\nas\share$\3d tiles\tileset.json", "file:////nas/share$/3d%20tiles/tileset.json"),
    ("https://example.com/s/tok/tileset.json?x=1", "https://example.com/s/tok/tileset.json?x=1"),
    ("file:///C:/x/tileset.json", "file:///C:/x/tileset.json"),
])
def test_path_to_url(src, url):
    assert paths.path_to_url(src) == url


def test_is_local_path():
    assert paths.is_local_path(r"C:\x\tileset.json")
    assert paths.is_local_path(r"\\nas\share\tileset.json")
    assert not paths.is_local_path("https://a/b.json")
    assert not paths.is_local_path("file:///C:/a.json")
    assert not paths.is_local_path("ion://123")


@pytest.mark.skipif(os.name != "nt", reason="Windows path forms")
def test_url_to_path_roundtrip():
    for p in (r"C:\Data\my site\tileset.json", r"\\nas\share\a b\tileset.json"):
        assert paths.url_to_path(paths.path_to_url(p)) == p


# ── library ───────────────────────────────────────────────────────────────────

def test_library_save_read_replace(tmp_path):
    lib = tmp_path / "team" / "tilesets.json"
    ov = types.SimpleNamespace(name="OSM", kind="URL", url="https://t/{z}/{x}/{y}.png", key="",
                               layer="", style="default", matrix_set="", image_format="image/png",
                               min_level=0, max_level=19, detail_px=4.0, enabled=True, alpha=1.0)
    item = types.SimpleNamespace(name="Site A", kind="TILESET", url="https://h/s/TOKEN/a.json",
                                 ion_asset_id=0, ion_token="", use_own_sse=True, max_sse=2.0,
                                 use_overlays=True, overlays=[ov])
    assert library.save_entry(str(lib), library.entry_from_item(item)) is False
    e = library.entry_from_item(item)
    e["group"] = "Rome"
    library.save_entry(str(lib), e)
    item.max_sse = 8.0
    assert library.save_entry(str(lib), library.entry_from_item(item)) is True   # replaced
    (got,) = library.read(str(lib))
    assert got["max_sse"] == 8.0 and got["group"] == "Rome" and got["overlays"][0]["name"] == "OSM"

    target = types.SimpleNamespace(overlays=[])

    def add_ov(it):
        o = types.SimpleNamespace()
        it.overlays.append(o)
        return o
    library.apply_entry(target, got, add_overlay=add_ov)
    assert target.url == item.url and target.overlays[0].url == ov.url
    rows = library.read_all([str(lib), str(tmp_path / "missing.json")])
    assert len(rows) == 1
    assert library.split_paths(' a.json ; "b c.json";') == ["a.json", "b c.json"]


def test_library_overlay_presets_survive_a_save(tmp_path):
    lib = tmp_path / "lib.json"
    lib.write_text('{"version": 1, "tilesets": [{"name": "a", "url": "u"}], '
                   '"overlays": [{"name": "Keyed", "kind": "GOOGLE", "key": "k"}]}', encoding="utf-8")
    assert [e["name"] for e in library.read_overlays(str(lib))] == ["Keyed"]
    names = [e["name"] for e in library.overlay_presets([str(lib), str(tmp_path / "missing.json")])]
    assert names[0] == "OpenStreetMap" and names[-1] == "Keyed"
    library.save_entry(str(lib), {"name": "b", "url": "v"})
    assert [e["name"] for e in library.read(str(lib))] == ["a", "b"]
    assert [e["name"] for e in library.read_overlays(str(lib))] == ["Keyed"]

    class Ov:
        pass
    ov = Ov()
    library.apply_overlay(ov, library.BUILTIN_OVERLAYS[2])
    assert (ov.kind, ov.matrix_set) == ("WMTS", "PM")


def test_library_content_filter():
    splat = {"name": "Interior splat v3", "group": "San Pietro"}
    pts = {"name": "AkYum", "group": "Cambodia point clouds"}
    mesh = {"name": "Bench 50M", "group": "San Pietro meshes (CDN)"}
    told = {"name": "Saint-Roman", "content": "POINTS"}
    unknown = {"name": "Venice flyover"}
    assert [library.content_type(e) for e in (splat, pts, mesh, told, unknown)] == [
        "SPLATS", "POINTS", "MESH", "POINTS", ""]
    # the entry's own field wins over its words, and splats over a mesh2splat's "mesh"
    assert library.content_type({"name": "mesh tiles", "content": "SPLATS"}) == "SPLATS"
    assert library.content_type({"name": "Interior mesh2splat"}) == "SPLATS"
    assert library.content_type({"name": "Voxel mesh test"}) == "VOXELS"
    assert library.matches(splat, "SPLAT pietro") and not library.matches(splat, "splat rome")
    assert library.matches(unknown, "") and not library.matches(unknown, "", ("MESH",))
    assert library.matches(pts, "", ("MESH", "POINTS")) and not library.matches(pts, "", ("SPLATS",))


# ── cache cap ─────────────────────────────────────────────────────────────────

def _make_cache(path, sizes):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE CacheItemTable(key TEXT PRIMARY KEY NOT NULL, expiryTime DATETIME NOT NULL,"
                " lastAccessedTime DATETIME NOT NULL, responseHeaders TEXT NOT NULL,"
                " responseStatusCode INTEGER NOT NULL, responseData BLOB, requestHeader TEXT NOT NULL,"
                " requestMethod TEXT NOT NULL, requestUrl TEXT NOT NULL)")
    for i, n in enumerate(sizes):
        con.execute("INSERT INTO CacheItemTable VALUES(?,?,?,?,?,?,?,?,?)",
                    (f"k{i}", 0, 1000 + i, "{}", 200, b"x" * n, "{}", "GET", f"u{i}"))
    con.commit()
    con.close()


def test_trim_http_cache_lru(tmp_path):
    db = str(tmp_path / "http-cache.sqlite")
    _make_cache(db, [100] * 10)              # k9 most recently used
    assert cachectl.http_cache_bytes(db) == 1000
    removed = cachectl.trim_http_cache(db, 450)
    assert removed == 600 and cachectl.http_cache_bytes(db) == 400
    con = sqlite3.connect(db)
    keys = sorted(r[0] for r in con.execute("SELECT key FROM CacheItemTable"))
    con.close()
    assert keys == ["k6", "k7", "k8", "k9"]
    assert cachectl.trim_http_cache(db, 10_000) == 0


def test_enforce_splits_budget_and_drops_stale_dbs(tmp_path):
    root = str(tmp_path)
    _make_cache(os.path.join(root, "http-cache.sqlite"), [100] * 10)
    for i in range(4):
        (tmp_path / f"{'a' * 39}{i}.glb").write_bytes(b"g" * 250)
    stale = tmp_path / "http-cache-1234.sqlite"
    stale.write_bytes(b"")
    os.utime(stale, (0, 0))
    r = cachectl.enforce(root, 1000)
    assert r["stale_dbs"] == 1 and not stale.exists()
    left = cachectl.http_cache_bytes(os.path.join(root, "http-cache.sqlite")) + sum(
        p.stat().st_size for p in tmp_path.glob("*.glb"))
    assert left <= 1000


def test_the_aggregate_filter_keeps_tilesets_of_tilesets():
    agg = {"name": "open data", "kind": "AGGREGATE", "url": "open"}
    mesh = {"name": "a mesh", "kind": "URL", "url": "x", "content": "MESH"}
    assert library.matches(agg, "", ("AGGREGATE",)) and not library.matches(mesh, "", ("AGGREGATE",))
    assert library.matches(mesh, "", ("MESH", "AGGREGATE")) and library.matches(agg, "", ("MESH", "AGGREGATE"))


def test_library_old_scatter_and_detail_entries():
    """Entries saved with one scatter colour per overlay become one class; per-overlay Raster detail px becomes
    the tileset's (the finest)."""
    class Classes(list):
        def add(self):
            c = types.SimpleNamespace()
            self.append(c)
            return c

    ov = types.SimpleNamespace(scatter_classes=Classes(), scatter=False)
    library.apply_overlay(ov, {"name": "LC", "kind": "URL", "url": "u", "scatter": True,
                               "scatter_color": [0.2, 0.5, 0.1], "scatter_density": 0.01, "scatter_max": 900})
    assert ov.scatter is True and len(ov.scatter_classes) == 1
    c = ov.scatter_classes[0]
    assert c.color == [0.2, 0.5, 0.1] and c.density == 0.01 and c.max_per_tile == 900
    library.apply_overlay(ov, {"name": "LC", "scatter": True, "scatter_classes": [
        {"name": "Trees", "density": 0.004}, {"name": "Shrubs", "density": 0.02}]})
    assert [k.name for k in ov.scatter_classes] == ["Trees", "Shrubs"]
    item = types.SimpleNamespace(overlay_detail_px=4.0, overlays=[])
    library.apply_entry(item, {"name": "a", "url": "v", "overlays": [{"name": "x", "detail_px": 2.0},
                                                                   {"name": "y", "detail_px": 6.0}]})
    assert item.overlay_detail_px == 2.0


def _random_case(rng):
    def unit_box():
        c = [rng.uniform(-30, 30) for _ in range(3)]
        h = [rng.uniform(1, 25) for _ in range(3)]
        a = rng.uniform(0, 6.28)
        turn = [[math.cos(a), -math.sin(a), 0, 0], [math.sin(a), math.cos(a), 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
        return clipping.ecef_to_unit_box(I4, turn, c, h)
    boxes = [unit_box() for _ in range(rng.randint(1, 3))]
    centre = [rng.uniform(-40, 40) for _ in range(3)]
    s = rng.choice((0.5, 3.0, 12.0))
    half = [[rng.uniform(-s, s) for _ in range(3)] for _ in range(3)]
    return centre, half, boxes


def test_the_excluders_fast_box_test_says_what_boxes_cut_says():
    import random
    rng = random.Random(7)
    seen = set()
    for _ in range(4000):
        centre, half, boxes = _random_case(rng)
        for mode in clipping.BOX_RULES:
            want, every = clipping.box_rule(mode)
            asked = []
            got = clipping.boxes_cut_fast(centre, lambda: asked.append(1) or half, boxes, want, every)
            assert got is clipping.boxes_cut(centre, half, boxes, mode), (mode, centre)
            seen.add((mode, got, bool(asked)))
    for mode in ("CUT_ANY", "CUT_ALL"):               # a centre outside every box settles it: no half axes asked for
        assert (mode, False, False) in seen and (mode, True, True) in seen
    assert ("KEEP_ANY", True, True) in seen and ("KEEP_ALL", True, True) in seen


def test_a_box_footprint_holds_the_box_and_keep_modes_need_no_python_excluder():
    from blender_ogc3dtiles.tileset.traversal import build_enu_to_ecef_matrix, ecef_to_geodetic
    enu = build_enu_to_ecef_matrix(41.9, 12.45, 60.0)
    turned = [[0.8, -0.6, 0, 100], [0.6, 0.8, 0, -50], [0, 0, 1, 20], [0, 0, 0, 1]]
    box = clipping.ecef_to_unit_box(enu, turned, (0, 0, 0), (300, 200, 80))
    foot = clipping.box_footprint(box)
    assert 4 <= len(foot) <= 8

    def inside(lon, lat):                             # a convex outline, counter-clockwise
        return all((b[0] - a[0]) * (lat - a[1]) - (b[1] - a[1]) * (lon - a[0]) >= -1e-12
                   for a, b in zip(foot, foot[1:] + foot[:1]))
    import numpy as np
    m = np.linalg.inv(np.vstack([np.asarray(box), [0, 0, 0, 1]]))
    for p in ((0.99, 0.99, 0.99), (-0.99, 0.99, -0.99), (0, 0, 0), (0.5, -0.99, 0.2)):
        lat, lon, _h = ecef_to_geodetic(*(m @ (*p, 1.0))[:3])
        assert inside(math.radians(lon), math.radians(lat)), p
    lat, lon, _h = ecef_to_geodetic(*(m @ (1.2, 1.2, 0.0, 1.0))[:3])        # beyond a corner
    assert not inside(math.radians(lon), math.radians(lat))
    polys = [[[0, 0], [1, 0], [1, 1]]]
    item = types.SimpleNamespace(uid="abc", clip_mode="KEEP_ANY")
    specs, left = clipping.keep_box_excluders("KEEP_ANY", "abc", clipping.clip_excluders(item, polys, n_boxes=1), [box])
    assert left == [] and len(specs) == 1 and specs[0]["invert"] and not specs[0].get("and")
    assert len(specs[0]["polygons"]) == 2             # outside the union of the polygon and the box
    item.clip_mode = "KEEP_ALL"
    specs, left = clipping.keep_box_excluders("KEEP_ALL", "abc", clipping.clip_excluders(item, polys, n_boxes=1), [box, box])
    assert left == [] and len(specs) == 3 and all(s["invert"] and len(s["polygons"]) == 1 for s in specs)
    assert len({s["uid"] for s in specs}) == 3
    for mode in ("CUT_ANY", "CUT_ALL"):               # inside needs the heights: the box stays with Python
        item.clip_mode = mode
        before = clipping.clip_excluders(item, polys, n_boxes=1)
        assert clipping.keep_box_excluders(mode, "abc", before, [box]) == (before, [box])
    assert clipping.keep_box_excluders("KEEP_ANY", "abc", [], []) == ([], [])
    # a binding with a box excluder in C++: the boxes stay boxes in the keep modes too
    assert clipping.keep_box_excluders("KEEP_ALL", "abc", [], [box], native=True) == ([], [box])
    assert clipping.keep_box_excluders("KEEP_ANY", "abc", [], [box], native=True) == ([], [box])
    assert clipping.keep_box_excluders("KEEP_ANY", "abc", [], [box], native=False)[1] == []
    item.clip_mode = "KEEP_ANY"                       # with polygons, "outside them all" is one outline again
    mixed = clipping.clip_excluders(item, polys, n_boxes=1)
    assert clipping.keep_box_excluders("KEEP_ANY", "abc", mixed, [box], native=True)[1] == []
    item.clip_mode = "KEEP_ALL"                       # outside one volume is enough: the polygons' excluders and the box's
    mixed = clipping.clip_excluders(item, polys, n_boxes=1)
    assert clipping.keep_box_excluders("KEEP_ALL", "abc", mixed, [box], native=True) == (mixed, [box])
    clipping.KEEP_BOXES_NATIVE = False                # switched off (measurements)
    try:
        assert clipping.keep_box_excluders("KEEP_ALL", "abc", [], [box], native=True)[1] == []
    finally:
        clipping.KEEP_BOXES_NATIVE = True


def test_clip_boxes_go_to_the_bindings_box_excluder_when_it_has_one(monkeypatch):
    from blender_ogc3dtiles.tileset import native_backend as nb

    class Base:
        pass

    made = []

    class Box:
        def __init__(self, boxes, inside=True, all=False):
            made.append((boxes.shape, inside, all))

    def backend(sel):
        b = nb.CesiumNativeBackend.__new__(nb.CesiumNativeBackend)
        b._cs = types.SimpleNamespace(tiles=types.SimpleNamespace(selection=sel))
        b._asys, b._excluders, b._ds_excluder = None, {}, None
        b._tileset = types.SimpleNamespace(options=types.SimpleNamespace(excluders=None))
        return b

    box = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
    new = types.SimpleNamespace(ITileExcluder=Base, RasterizedPolygonsTileExcluder=lambda o: ("poly", o), BoxTileExcluder=Box)
    old = types.SimpleNamespace(ITileExcluder=Base, RasterizedPolygonsTileExcluder=lambda o: ("poly", o))
    b = backend(new)
    assert b.has_box_excluder() and not backend(old).has_box_excluder()
    for mode, inside, every in (("CUT_ANY", True, False), ("CUT_ALL", True, True), ("KEEP_ANY", False, True),
                                ("KEEP_ALL", False, False)):
        b.set_excluders([], [box, box], mode)
        assert made[-1] == ((2, 3, 4), inside, every)
        assert isinstance(b._excluders["boxes"], Box) and b._tileset.options.excluders == [b._excluders["boxes"]]
    b = backend(old)                                  # an older wheel: the excluder written in Python
    b.set_excluders([], [box], "CUT_ANY")
    assert isinstance(b._excluders["boxes"], Base) and len(made) == 4
    monkeypatch.setattr(nb, "BOX_EXCLUDER", False)    # switched off (measurements)
    b = backend(new)
    b.set_excluders([], [box], "CUT_ANY")
    assert isinstance(b._excluders["boxes"], Base) and len(made) == 4


def test_the_python_box_excluder_reads_the_tiles_half_axes_as_the_binding_gives_them():
    import numpy as np
    from blender_ogc3dtiles.tileset import native_backend as nb

    class Base:
        pass

    box = [[1 / 20, 0.0, 0.0, 0.0], [0.0, 1 / 20, 0.0, 0.0], [0.0, 0.0, 1 / 20, 0.0]]     # |x|, |y|, |z| <= 20
    # a tile 12 long along y, 2 along x and z, at x = 15: inside the box. The binding's array has one half axis
    # per row (a glm matrix, column by column); read as columns the tile would be 12 long along x, and across
    obb = types.SimpleNamespace(center=np.array([15.0, 0.0, 0.0]),
                                half_axes=np.array([[0.0, 6.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]))
    tile = types.SimpleNamespace(bounding_volume=types.SimpleNamespace(as_oriented_bounding_box=lambda: obb))
    assert nb._volume_excluder(Base, [box], "CUT_ANY", []).should_exclude(tile)
    assert not nb._volume_excluder(Base, [box], "KEEP_ANY", []).should_exclude(tile)
    obb.center = np.array([15.0, 16.0, 0.0])          # now it sticks out along y
    assert not nb._volume_excluder(Base, [box], "CUT_ANY", []).should_exclude(tile)



def test_geojson_style_fields_and_presets_in_the_library():
    assert {"geojson_color", "geojson_stroke", "line_width"} <= set(library.OVERLAY_FIELDS)
    assert "overlay_opacity" in library.ITEM_FIELDS
    names = {e["name"]: e for e in library.BUILTIN_OVERLAYS}
    ne = names["Natural Earth II (TMS)"]
    assert ne["kind"] == "TMS" and ne["url"].endswith("/Assets/Textures/NaturalEarthII") and ne["max_level"] == 2
    assert names["Venice 1729, Allmaps (XYZ)"]["url"].startswith("https://allmaps.xyz/{z}/{x}/{y}.png?url=")


def test_demo_samples_are_public_and_credited():
    demos = [e for e in library.BUILTIN_TILESETS if e.get("group") == "Demo samples"]
    assert len(demos) >= 8
    assert {library.content_type(e) for e in demos} == {"MESH", "POINTS", "SPLATS", "VOXELS"}
    keyed = []
    for e in demos:
        assert e["kind"] == "TILESET" and e["url"].startswith("https://")
        assert not e.get("ion_token") and not e.get("ion_asset_id")
        url = e["url"].lower()
        assert "token=" not in url and "access_token" not in url
        assert "AIza" not in e["url"] and "AIza" not in e["notes"]          # never a real Google key
        if "key=" in url:                       # only ever the placeholder, which Start refuses with a message
            assert e["url"].endswith("key=" + library.API_KEY_PLACEHOLDER), e["name"]
            assert library.placeholder_error(e["url"]), e["name"]
            keyed.append(e)
        else:
            assert not library.placeholder_error(e["url"]), e["name"]
        assert set(e) <= set(library.ITEM_FIELDS) | {"group", "notes", "content"}
        notes = e["notes"]
        if e not in keyed:
            assert any(lic in notes for lic in ("CC BY", "CC0", "Licence Ouverte", "dl-de/by-2-0",
                                                "Apache-2.0")), e["name"]
        assert "https://" in notes, e["name"]                  # the licence or terms page
    assert [e["name"] for e in keyed] == ["Google Photorealistic 3D Tiles (your key)"]
    assert library.placeholder_error("https://tile.googleapis.com/v1/3dtiles/root.json?key=AIzaFAKEGOOGLEKEY123") == ""
    assert len(library.placeholder_error("https://x/?key=YOUR_API_KEY")) <= 60   # the panel shows 60 characters


def test_picker_label_puts_the_count_before_the_name():
    g = "3dtiled aggregate sets"
    assert library.clip_label(g, "3dtiled city photomeshes worldwide", "(1,031) ") == \
        "3dtiled aggregate sets / (1,031) 3dtiled city photomeshes worldwide"
    assert library.clip_label("", "Helsinki photomesh 2024") == "Helsinki photomesh 2024"
    long = library.clip_label(g, "3dtiled city photomeshes worldwide, 3D Tiles only, and more words", "(227) ")
    assert len(long) == 74 and "(227) 3dtiled city" in long and long.startswith("3dtiled agg…")
    assert long.split(" / ")[0].endswith("…") and len(long.split(" / ")[0]) == library.LABEL_GROUP_MIN
    very = library.clip_label(g, "x" * 100, "(5) ")
    assert len(very) == 74 and "(5) xxx" in very and "…" in very.split("(5) ")[1]


def test_demo_entries_keep_their_notes_on_the_item():
    class Item:
        pass
    it = Item()
    for f in library.ITEM_FIELDS:
        setattr(it, f, "")
    it.notes = "old"
    e = next(e for e in library.BUILTIN_TILESETS if e["name"].startswith("Lyon"))
    library.apply_entry(it, e)
    assert "Licence Ouverte" in it.notes and "tool=upgrade" in it.url
    assert library.entry_from_item(it)["notes"] == it.notes
    library.apply_entry(it, {"name": "bare", "kind": "TILESET", "url": "https://example.org/tileset.json"})
    assert it.notes == "" and "notes" not in library.entry_from_item(it)
