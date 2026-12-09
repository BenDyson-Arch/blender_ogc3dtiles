"""The viewport's streaming lines, from the counts the streaming tick keeps."""
import importlib.util
import pathlib

_spec = importlib.util.spec_from_file_location(
    "viewport_status",
    pathlib.Path(__file__).parent.parent / "src/blender_ogc3dtiles/ui/viewport_status.py")
vs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vs)     # without the ui package, which needs bpy


def test_loading_then_done():
    assert vs.status_lines(38, 82, 2) == ["3D Tiles · Loading 38 / 120 tiles · 2 tilesets"]
    assert vs.status_lines(120, 0, 1) == ["3D Tiles · 120 tiles · 1 tileset"]


def test_paused_and_cache_line():
    lines = vs.status_lines(10, 0, 3, paused=1, cache_bytes=312 * 1048576, cache_mb=1024)
    assert lines == ["3D Tiles · 10 tiles · 3 tilesets · 1 paused",
                     "3D Tiles · Cache 312 / 1024 MB"]


def test_no_cache_line_without_a_figure():
    assert len(vs.status_lines(5, 1, 1, cache_bytes=None, cache_mb=512)) == 1
    assert len(vs.status_lines(5, 1, 1, cache_bytes=0, cache_mb=0)) == 1


class _Props:
    native_cache_mb = 512


def test_update_keeps_the_text_and_redraws_only_when_it_changes(monkeypatch):
    calls = []
    monkeypatch.setattr(vs, "redraw_viewports", lambda: calls.append(1))
    vs.clear()
    streams = {"a": {"backend": object(), "mode": "native", "stats": {"bytes": 100 * 1048576},
                     "cache_mb": 512},
               "b": {"backend": object(), "mode": "python"},
               "c": {"backend": None}}
    vs.update(_Props(), streams, 40, 10)
    assert vs._text == ["3D Tiles · Loading 40 / 50 tiles · 2 tilesets",
                        "3D Tiles · Cache 100 / 512 MB"]
    assert len(calls) == 1
    vs.update(_Props(), streams, 40, 10)          # same text: no redraw
    assert len(calls) == 1
    vs.clear()
    assert vs._text == [] and len(calls) == 2
