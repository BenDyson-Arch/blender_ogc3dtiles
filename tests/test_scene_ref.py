"""The scene's one georeference (tileset/scene_ref.py): the UTM zone, when the add-on writes a
reference, never half of one, and the confirmation's wording. Without Blender."""
import math

import pytest

from blender_ogc3dtiles import scene_georef as SG
from blender_ogc3dtiles.tileset import georef as G
from blender_ogc3dtiles.tileset import scene_ref as R

try:
    import pyproj
except ImportError:
    pyproj = None
needs_pyproj = pytest.mark.skipif(pyproj is None, reason="pyproj not installed")


# ── the UTM zone
# ───────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("lat, lon, epsg", [
    (48.8584, 2.2945, "EPSG:32631"),          # Paris
    (-33.8568, 151.2153, "EPSG:32756"),       # Sydney
    (40.6892, -74.0445, "EPSG:32618"),        # New York
    (0.0, 0.0, "EPSG:32631"),                 # the equator is north
    (-0.0001, 0.0, "EPSG:32731"),
    (10.0, -180.0, "EPSG:32601"),
    (10.0, 180.0, "EPSG:32660"),              # the antimeridian, east side
    (10.0, 179.9999, "EPSG:32660"),
    # Bergen: zone 32 widened over Norway (plain formula: 31)
    (60.39, 5.32, "EPSG:32632"),
    (60.39, 2.9, "EPSG:32631"),               # west of 3° E, still 31
    (55.9, 5.32, "EPSG:32631"),               # south of 56° N, plain
    (64.1, 5.32, "EPSG:32631"),               # north of 64° N, plain
    (78.22, 15.65, "EPSG:32633"),             # Longyearbyen, Svalbard
    (78.0, 8.9, "EPSG:32631"),
    (78.0, 9.0, "EPSG:32633"),
    (78.0, 21.0, "EPSG:32635"),
    (78.0, 33.0, "EPSG:32637"),
    (78.0, 42.0, "EPSG:32638"),               # east of Svalbard's zones, plain
    (71.9, 8.0, "EPSG:32632"),                # south of 72° N, plain
    (84.0, 0.0, "EPSG:32631"),
    (-80.0, 0.0, "EPSG:32731"),
])
def test_utm_epsg(lat, lon, epsg):
    assert R.utm_epsg(lat, lon) == epsg


@pytest.mark.parametrize("lat", [84.01, -80.01, 90.0, float("nan")])
def test_utm_refuses_the_poles(lat):
    with pytest.raises(R.OutsideUTM):
        R.utm_epsg(lat, 0.0)


def test_utm_code_zone():
    assert R.utm_code_zone("EPSG:32633") == (33, True)
    assert R.utm_code_zone("epsg:32756") == (56, False)
    assert R.utm_code_zone("EPSG:7856") is None
    assert R.utm_code_zone("EPSG:32661") is None          # UPS north, not a UTM zone


# ── what the scene has
# ─────────────────────────────────────────────────────────────────────────────────────────
def test_state():
    assert R.state({}) == "none"
    assert R.state({"latitude": 1.0, "longitude": 2.0}) == "latlon"
    assert R.state({"SRID": "EPSG:32633"}) == "partial"
    assert R.state({"SRID": "EPSG:32633", "crs x": 1.0, "crs y": 2.0}) == "complete"
    assert R.state(None) == "none"


def fake_project(srid, lat, lon):
    """A 'projection' good enough to test the decision: metres east / north of (0, 0) in any CRS."""
    if srid == "EPSG:9999":
        raise G.GeorefError("pyproj does not know EPSG:9999")
    return lon * 111_000.0, lat * 111_000.0


# ── the decision
# ───────────────────────────────────────────────────────────────────────────────────────────────
def test_empty_scene_writes_a_full_reference():
    d = R.decide({}, 48.0, 15.0, allowed=True, project=fake_project)
    assert d.write == R.Reference("EPSG:32633", 15.0 * 111_000.0, 48.0 * 111_000.0, 48.0, 15.0)
    assert not d.replaces and not d.needs_confirm


def test_other_objects_need_confirmation():
    d = R.decide({}, 48.0, 15.0, allowed=False, project=fake_project)
    assert d.write is None and d.needs_confirm and "confirmation" in d.why


@pytest.mark.parametrize("keys", [
    # an older version's half reference
    {"latitude": 1.0, "longitude": 2.0},
    {"SRID": "EPSG:32633"},                                                 # someone's partial one
    {"SRID": "EPSG:32633", "crs x": 0.0, "crs y": 0.0},                     # a complete one
])
def test_keys_there_are_never_replaced_unasked(keys):
    d = R.decide(keys, 48.0, 15.0, allowed=False, project=fake_project)
    assert d.write is None and d.needs_confirm and d.replaces
    d = R.decide(keys, 48.0, 15.0, allowed=True, project=fake_project)
    assert d.write is not None and d.replaces


def test_same_reference_is_not_rewritten():
    keys = {"SRID": "EPSG:32633", "crs x": 15.0 * 111_000.0, "crs y": 48.0 * 111_000.0}
    d = R.decide(keys, 48.0, 15.0, allowed=False, project=fake_project, parse=G.parse_srid)
    assert d.same and d.write is None and not d.needs_confirm


def test_replacing_keeps_the_crs_where_it_holds():
    keys = {"SRID": "7856", "crs x": 0.0, "crs y": 0.0}
    inside = R.decide(keys, -33.0, 151.0, allowed=True, project=fake_project, parse=G.parse_srid,
                      contains=lambda srid, lat, lon: srid == "EPSG:7856" and lon > 150.0)
    assert inside.write.srid == "EPSG:7856" and inside.old_srid == "EPSG:7856"
    outside = R.decide(keys, 48.0, 15.0, allowed=True, project=fake_project, parse=G.parse_srid,
                       contains=lambda srid, lat, lon: srid == "EPSG:7856" and lon > 150.0)
    assert outside.write.srid == "EPSG:32633"


def test_no_projection_writes_nothing_and_says_why():
    def none(srid, lat, lon):
        raise G.GeorefError("no pyproj, and BlenderGIS is not enabled")
    d = R.decide({}, 48.0, 15.0, allowed=True, project=none)
    assert d.write is None and "pyproj" in d.why and not d.needs_confirm


def test_polar_origin_writes_nothing():
    d = R.decide({}, 89.0, 0.0, allowed=True, project=fake_project)
    assert d.write is None and "UTM" in d.why


# ── writing: all five keys, or none
# ────────────────────────────────────────────────────────────────────────────
def test_write_is_whole():
    keys = {"latitude": 1.0, "longitude": 2.0}
    ref = R.Reference("EPSG:32633", 500000.0, 5316000.0, 48.0, 15.0)
    R.write(keys, ref)
    assert {k: keys[k] for k in R.ALL_KEYS} == ref.as_keys()
    assert R.written_by_us(keys)
    keys["crs x"] = 500001.0                              # moved by another tool: no longer ours
    assert not R.written_by_us(keys)


@pytest.mark.parametrize("ref", [
    R.Reference("", 1.0, 2.0, 48.0, 15.0),
    R.Reference("EPSG:32633", math.nan, 2.0, 48.0, 15.0),
    R.Reference("EPSG:32633", 1.0, 2.0, 95.0, 15.0),
])
def test_write_refuses_without_touching_the_scene(ref):
    keys = {}
    with pytest.raises(ValueError):
        R.write(keys, ref)
    assert keys == {}


def test_detect_names_this_addon():
    keys = {}
    R.write(keys, R.Reference("EPSG:32633", 500000.0, 5316000.0, 48.0, 15.0))
    f = SG.detect(keys)
    assert (f.kind, f.source, f.crs) == ("crs", SG.OURS, "EPSG:32633")
    assert SG.source_label(f) == "from this add-on"
    keys["SRID"] = "EPSG:32634"
    assert SG.detect(keys).source == "BlenderGIS"


@needs_pyproj
def test_with_pyproj():
    d = SG.decide({}, 48.2082, 16.3738, True)                       # Vienna
    assert d.write.srid == "EPSG:32633"
    tr = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32633", always_xy=True)
    x, y = tr.transform(16.3738, 48.2082)
    assert abs(d.write.x - x) < 1e-6 and abs(d.write.y - y) < 1e-6
    keys = d.write.as_keys()
    lat, lon, h = G.georef_origin(G.read_keys(keys), SG._projection("EPSG:32633"))
    assert abs(lat - 48.2082) < 1e-9 and abs(lon - 16.3738) < 1e-9 and h == 0.0
    mga = {"SRID": "EPSG:7856", "crs x": 334000.0, "crs y": 6252000.0}
    # Sydney stays in MGA 56
    assert SG.decide(mga, -33.86, 151.21, True).write.srid == "EPSG:7856"
    assert SG.decide(mga, 48.2082, 16.3738, True).write.srid == "EPSG:32633"  # Vienna does not
    assert SG._contains("EPSG:32633", 48.0, 16.0) and not SG._contains("EPSG:32633", 48.0, 30.0)


# ── the confirmation
# ───────────────────────────────────────────────────────────────────────────────────────────
def test_distance_and_wording():
    h, v = R.distance((48.0, 15.0, 0.0), (48.0, 15.1, 0.0))
    assert 7400 < h < 7500 and v == 0.0
    assert R.length_text(0.4) == "less than 1 m"
    assert R.length_text(350.2) == "350 m"
    assert R.length_text(7438.0) == "7.4 km"
    assert R.length_text(16_990_000.0) == "16 990 km"
    assert R.move_text(0.0, 35.0) == "35 m up"
    assert R.move_text(12_000.0, -35.0) == "12 km and 35 m down"


def test_confirm_lines_name_no_tool():
    lines = R.confirm_lines(
        move=(12_000.0, 0.0),
        tiles=True,
        reference=True,
        new_srid="EPSG:32633",
        old_srid="EPSG:7856",
    )
    text = " ".join(lines)
    assert "12 km" in text and "Blender coordinates" in text and "reload" in text
    assert "EPSG:32633 (was EPSG:7856)" in text and "Other tools" in text
    assert "GeoTools" not in text and "BlenderGIS" not in text
    quiet = R.confirm_lines(
        move=None, when="to the centre of the first tileset", tiles=False, reference=False
    )
    assert "first tileset" in quiet[0] and not any(
        "reload" in s or "Other tools" in s for s in quiet
    )
