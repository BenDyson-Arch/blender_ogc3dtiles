"""The red "Vertical off" warning advises Reset Globe, not Reset Vertical (the user's choice, 2026-12-07).
globe_nav needs bpy, so the source is read instead of imported."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "blender_ogc3dtiles" / "globe_nav.py"
TREE = ast.parse(SRC.read_text(encoding="utf-8"))


def _function(name):
    return next(n for n in ast.walk(TREE) if isinstance(n, ast.FunctionDef) and n.name == name)


def _operator_calls(node):
    """(idname, keywords) of each layout.operator("...") call under ``node``."""
    out = []
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "operator"
                and n.args and isinstance(n.args[0], ast.Constant)):
            out.append((n.args[0].value, {k.arg: k.value for k in n.keywords}))
    return out


def test_first_panel_warning_offers_reset_globe_only():
    calls = _operator_calls(_function("draw_tilt_warning"))
    assert [c[0] for c in calls] == ["ogc3dtiles.globe_reset"]
    assert calls[0][1]["text"].value == "Reset Globe"


def test_globe_panel_highlights_reset_globe_not_reset_vertical():
    panel = next(n for n in ast.walk(TREE) if isinstance(n, ast.FunctionDef)
                 and {"ogc3dtiles.globe_level", "ogc3dtiles.globe_reset"} <= {c[0] for c in _operator_calls(n)})
    calls = dict(_operator_calls(panel))
    assert "depress" not in calls["ogc3dtiles.globe_level"]
    assert "depress" in calls["ogc3dtiles.globe_reset"]


def test_tooltips_point_to_reset_globe():
    docs = {n.name: ast.get_docstring(n) for n in ast.walk(TREE) if isinstance(n, ast.ClassDef)}
    assert "Reset Globe" in docs["OGC3D_OT_GlobeLevel"]
    assert "vertical leans" in docs["OGC3D_OT_GlobeReset"]


def test_nothing_is_added_to_blenders_view_menu():
    assert "VIEW3D_MT_view" not in SRC.read_text(encoding="utf-8")
