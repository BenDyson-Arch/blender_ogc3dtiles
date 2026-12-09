"""Per-machine settings read and written through the scene, kept in the add-on preferences
(tileset.props._pref_backed)."""
from types import SimpleNamespace

from blender_ogc3dtiles.tileset import props


def test_get_and_set_go_to_the_preferences(monkeypatch):
    prefs = SimpleNamespace(max_concurrent_requests=48)
    monkeypatch.setattr(props, "_prefs", lambda: prefs)
    gs = props._pref_backed("max_concurrent_requests", 20)
    scene = object()
    assert gs["get"](scene) == 48
    gs["set"](scene, 12)
    assert prefs.max_concurrent_requests == 12


def test_enum_by_index(monkeypatch):
    prefs = SimpleNamespace(tile_shaders="ON_USE")
    monkeypatch.setattr(props, "_prefs", lambda: prefs)
    gs = props._pref_backed("tile_shaders", "ALWAYS", ["ALWAYS", "ON_USE"])
    assert gs["get"](None) == 1
    gs["set"](None, 0)
    assert prefs.tile_shaders == "ALWAYS"


def test_default_without_preferences(monkeypatch):
    monkeypatch.setattr(props, "_prefs", lambda: None)
    gs = props._pref_backed("native_cache_mb", 512)
    assert gs["get"](None) == 512
    gs["set"](None, 1024)                    # nothing to write to, nothing raised
    assert gs["get"](None) == 512


def test_the_machine_settings_are_the_ones_moved():
    assert set(props.PREF_BACKED) == {
        "max_concurrent_requests", "native_cache_mb", "use_disk_cache", "imports_per_tick",
        "nav_build_ms", "gather_ms", "idle_batches", "max_elements_m", "tile_shaders",
        "max_loaded_tiles"}
