"""Which georeference a scene already has (scene_georef.detect), and the origin in a projected CRS
(scene_georef.crs_projection / to_crs / from_crs, origin.read_projected_text), without Blender."""
from types import SimpleNamespace

import pytest

from blender_ogc3dtiles import scene_georef as SG
from blender_ogc3dtiles.tileset import georef as G
from blender_ogc3dtiles.tileset.origin import OriginTextError, read_projected_text

from .test_georef import fake_blendergis

try:
    import pyproj
except ImportError:
    pyproj = None
needs_pyproj = pytest.mark.skipif(pyproj is None, reason="pyproj not installed")


class Scene(dict):
    """A scene's ID properties, and ``scene.geotools`` when GeoTools is enabled."""

    def __init__(self, keys=(), geotools=None):
        super().__init__(keys)
        if geotools is not None:
            self.geotools = geotools


def geotools(mode="LOCAL", **kw):
    fields = dict(crs="", anchor_lat="0", anchor_lon="0", anchor_height="0", heading="0",
                  scene_offset_x="0", scene_offset_y="0", scene_offset_z="0")
    fields.update(kw)
    return SimpleNamespace(placement_mode=mode, **fields)


MGA56 = {"SRID": "EPSG:7856", "crs x": 334000.0, "crs y": 6252000.0}


def test_nothing_found():
    assert SG.detect(Scene()) is None
    # the add-on writes these itself
    assert SG.detect(Scene({"latitude": -27.0, "longitude": 153.0})) is None
    assert SG.detect(Scene(geotools=geotools("LOCAL"))) is None
    # its CRS, but no place
    assert SG.detect(Scene(geotools=geotools("SOURCE_CRS", crs="EPSG:7856"))) is None
    assert SG.scene_crs(Scene(geotools=geotools("SOURCE_CRS", crs="EPSG:7856"))) == "EPSG:7856"


def test_blendergis_keys():
    f = SG.detect(Scene(MGA56))
    assert (f.kind, f.source, f.crs, f.problem) == ("crs", "BlenderGIS", "EPSG:7856", "")
    assert SG.scene_crs(Scene(MGA56)) == "EPSG:7856"
    f = SG.detect(Scene({"SRID": "EPSG:7856", "crs x": 1.0}))
    assert f.kind == "crs" and "incomplete" in f.problem
    assert SG.scene_crs(Scene({"SRID": "EPSG:7856"})) == ""
    f = SG.detect(Scene({"SRID": "EPSG:7856+5711", "crs x": 1.0, "crs y": 2.0}))
    assert "compound" in f.problem


def test_geotools_crs_project_uses_the_same_keys():
    f = SG.detect(Scene({"SRID": "EPSG:32631", "crs x": 448000.0, "crs y": 5411000.0},
                        geotools=geotools("SOURCE_CRS", crs="EPSG:32631")))
    assert (f.kind, f.source, f.crs) == ("crs", "GeoTools", "EPSG:32631")
    f = SG.detect(Scene(MGA56, geotools=geotools("ANCHOR", anchor_lat="1", anchor_lon="2")))
    assert (f.kind, f.source) == ("crs", "BlenderGIS")                               # the keys win


def test_geotools_anchor():
    gt = geotools(
        "ANCHOR",
        anchor_lat=repr(-27.469812345678901),
        anchor_lon=repr(153.0251),
        anchor_height="31.25",
    )
    f = SG.detect(Scene(geotools=gt))
    assert (f.kind, f.source, f.lla, f.note, f.problem) == (
        "anchor",
        "GeoTools",
        (-27.469812345678901, 153.0251, 31.25),
        "",
        "",
    )
    gt.heading = "12.5"
    assert "heading" in SG.detect(Scene(geotools=gt)).note
    gt.anchor_lat = "nan"
    assert "not a number" in SG.detect(Scene(geotools=gt)).problem
    gt.anchor_lat = "95"
    assert "outside" in SG.detect(Scene(geotools=gt)).problem


@pytest.fixture
def no_blendergis(monkeypatch):
    SG._projections.clear()
    monkeypatch.setattr(SG, "blendergis", lambda: None)
    yield
    SG._projections.clear()


@needs_pyproj
@pytest.mark.parametrize(
    "crs, lat, lon",
    [
        ("EPSG:7856", -33.8592617, 151.2055147),
        ("7856", -27.4698, 153.0251),
        ("EPSG:32631", 48.8584, 2.2945),
        ("EPSG:3857", -12.3456789, -45.6789012),
        ("EPSG:2193", -41.2865, 174.7762),
    ],
)
def test_crs_round_trip_pyproj(no_blendergis, crs, lat, lon):
    proj, why = SG.crs_projection(crs)
    assert proj is not None and why == ""
    e, n = SG.to_crs(proj, lat, lon)
    lat2, lon2 = SG.from_crs(proj, e, n)
    assert abs(lat2 - lat) < 1e-10 and abs(lon2 - lon) < 1e-10


@needs_pyproj
def test_crs_known_point(no_blendergis):
    proj, _ = SG.crs_projection("EPSG:7856")
    lat, lon = SG.from_crs(proj, 334000.0, 6252000.0)
    assert abs(lat + 33.8592617) < 1e-6 and abs(lon - 151.2055147) < 1e-6
    with pytest.raises(G.GeorefError):
        SG.from_crs(proj, 1e12, 1e12)
    # degrees: not a projected CRS
    assert SG.crs_projection("EPSG:4326")[0] is None


def test_crs_without_pyproj(monkeypatch, no_blendergis):
    monkeypatch.setattr(G, "_import_pyproj", lambda: None)
    proj, why = SG.crs_projection("EPSG:7856")
    assert proj is None and "no pyproj" in why
    # BlenderGIS's own maths: WGS84 UTM and Web Mercator only
    bgis, made = fake_blendergis()
    monkeypatch.setattr(SG, "blendergis", lambda: bgis)
    proj, why = SG.crs_projection("EPSG:32756")
    assert proj is not None and proj.backend == "BlenderGIS (built-in)"
    e, n = SG.to_crs(proj, -27.5, 153.0)
    assert SG.from_crs(proj, e, n) == pytest.approx((-27.5, 153.0))
    # MGA would need its web service: refused, never built
    proj, why = SG.crs_projection("EPSG:7856")
    assert proj is None and "pyproj" in why and (4326, "EPSG:7856") not in made


def test_read_projected_text():
    assert read_projected_text("334000, 6252000") == (334000.0, 6252000.0, 0.0)
    assert read_projected_text("334000.5 6252000.25 12.5") == (334000.5, 6252000.25, 12.5)
    assert read_projected_text("−120.5; 30") == (-120.5, 30.0, 0.0)
    for text in ("334000", "1 2 3 4", "27.4° S 153 E", "334000 E, 6252000 N", ""):
        with pytest.raises(OriginTextError):
            read_projected_text(text)


def test_may_write_only_over_its_own(monkeypatch):
    """The add-on writes a reference by itself on a scene without one, replaces the one it wrote,
    and never writes over one set by anything else."""
    from blender_ogc3dtiles.tileset import scene_ref
    monkeypatch.setattr(SG, "can_write", lambda: (True, ""))
    assert SG.may_write(Scene()) == (True, "")
    ok, why = SG.may_write(Scene(MGA56))                                    # BlenderGIS's
    assert not ok and "something else" in why
    assert not SG.may_write(Scene({"latitude": -27.0, "longitude": 153.0}))[0]   # half of one
    assert not SG.may_write(Scene(geotools=geotools("ANCHOR", anchor_lat="1", anchor_lon="2")))[0]
    ours = dict(MGA56, latitude=-33.86, longitude=151.21)
    ours[scene_ref.MARK_KEY] = scene_ref.mark_text("EPSG:7856", 334000.0, 6252000.0)
    assert SG.may_write(Scene(ours)) == (True, "")
    monkeypatch.setattr(SG, "can_write", lambda: (False, "no pyproj"))
    assert SG.may_write(Scene()) == (False, "no pyproj")
