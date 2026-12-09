"""Scene Origin's one line: where the origin comes from (ui/origin_panel.origin_summary)."""
from types import SimpleNamespace

import pytest

from blender_ogc3dtiles import scene_georef
from blender_ogc3dtiles.ui import origin_panel


def _props(choice="AUTO", valid=True, place="", dataset="", lat=48.8566, lon=2.3522):
    return SimpleNamespace(location_choice=choice, origin_valid=valid, origin_place=place,
                           origin_dataset=dataset, origin_lat=lat, origin_lon=lon)


@pytest.fixture
def no_georef(monkeypatch):
    monkeypatch.setattr(scene_georef, "detect", lambda scene: None)
    monkeypatch.setattr(origin_panel, "_ui",
                        lambda: SimpleNamespace(is_local_origin=lambda p: False))


def test_not_set_says_what_sets_it(no_georef):
    assert origin_panel.origin_summary(None, _props(valid=False)) == \
        ("Not set: the first tileset sets it", False)
    assert origin_panel.origin_summary(None, _props("SEARCH", valid=False))[0] == \
        "Not set: search for a place"


def test_each_choice_has_its_own_line(no_georef):
    assert origin_panel.origin_summary(None, _props())[0] == "Centred on a tileset"
    assert origin_panel.origin_summary(None, _props("SEARCH", place="Paris"))[0] == "Paris"
    assert origin_panel.origin_summary(None, _props("CUSTOM"))[0] == "Entered coordinates"
    assert origin_panel.origin_summary(None, _props("DATASET", dataset="Lyon"))[0] == "Dataset Lyon"


def test_scene_georeference_names_its_crs_not_its_tool(monkeypatch):
    found = scene_georef.Found("crs", "BlenderGIS", crs="EPSG:7856")
    monkeypatch.setattr(scene_georef, "detect", lambda scene: found)
    monkeypatch.setattr(scene_georef, "status", lambda scene, props: ("EPSG:7856 · BlenderGIS", ""))
    text, alert = origin_panel.origin_summary(None, _props("GEOREF"))
    assert (text, alert) == ("Georeference · EPSG:7856", False)
    monkeypatch.setattr(scene_georef, "status", lambda scene, props: ("x", "pyproj is missing"))
    text, alert = origin_panel.origin_summary(None, _props("GEOREF"))
    assert alert and "pyproj is missing" in text and "BlenderGIS" not in text


def test_local_tileset(monkeypatch):
    monkeypatch.setattr(scene_georef, "detect", lambda scene: None)
    monkeypatch.setattr(origin_panel, "_ui",
                        lambda: SimpleNamespace(is_local_origin=lambda p: True))
    assert origin_panel.origin_summary(None, _props())[0] == "Local tileset (not georeferenced)"
