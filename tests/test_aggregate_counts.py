"""Dataset counts of 3dtiled aggregate sets: parsing and the session cache, with fake answers (no network)."""
import io
import json
import re
import urllib.error

import pytest

from blender_ogc3dtiles import aggregate as ag
from blender_ogc3dtiles import aggregate_counts as ac
from blender_ogc3dtiles import library

S = "https://3dtiled.example"


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


DEMO = {
    "cities": {"label": "Cities", "count": 3,
               "entries": [{"format": "3dtiles"}, {"format": "i3s"}, {"format": "i3s"}]},
    "open": {"label": "Open", "count": 2402, "include": ["cities"], "entries": [{"format": "3dtiles"}]},
    "broken": {"label": "no count"},
}
INDEX_3DTILES = {"count": 2, "datasets": [{"id": "a", "format": "3dtiles", "radius": 400.0},
                                          {"id": "b", "format": "3dtiles", "radius": 30000.0}]}


def _opener(seen, answers):
    def open_(req, timeout=0):
        url = req.full_url
        seen.append(url)
        if url.endswith("/"):
            return _Resp(b"")
        for part, body in answers.items():
            if part in url:
                if isinstance(body, Exception):
                    raise body
                return _Resp(json.dumps(body).encode())
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)
    return open_


@pytest.fixture(autouse=True)
def _fresh():
    ac.clear()
    ag._alive.clear()
    yield
    ac.clear()


def test_filters_keep_only_what_changes_the_datasets():
    assert ac.filters("nest=geodetic") == ""
    assert ac.filters("?nest=geodetic&format=3dtiles&lean=1&transform=meshopt") == "format=3dtiles"
    assert ac.filters("max_km=20&format=3dtiles&nest=geodetic") == "format=3dtiles&max_km=20"


def test_parse_demo_counts_and_breakdown_of_plain_sets():
    sets = ac.parse_demo(DEMO)
    assert sets["cities"] == {"count": 3, "formats": {"3dtiles": 1, "i3s": 2}}
    assert sets["open"] == {"count": 2402, "formats": None}     # a set of sets lists a sample only
    assert "broken" not in sets
    assert ac.parse_demo([1, 2]) == {}
    assert ac.parse_demo({"s": {"count": 1, "entries": [{"id": "x"}]}})["s"]["formats"] is None   # no format said


def test_parse_index_with_and_without_max_km():
    assert ac.parse_index(INDEX_3DTILES) == {"count": 2, "formats": {"3dtiles": 2}}
    assert ac.parse_index(INDEX_3DTILES, max_km=20.0) == {"count": 1, "formats": {"3dtiles": 1}}
    assert ac.parse_index({"count": 7, "datasets": 7}) == {"count": 7, "formats": None}
    with pytest.raises(ValueError):
        ac.parse_index({"nothing": 1})


def test_refresh_reads_demo_once_and_index_for_filtered_entries():
    seen = []
    op = _opener(seen, {"/aggregate/demo.json": DEMO, "/aggregate/index.json?set=cities&format=3dtiles": INDEX_3DTILES})
    wanted = [("cities", "nest=geodetic", False), ("cities", "nest=geodetic&format=3dtiles", False),
              ("open", "nest=geodetic", False)]
    assert ac.refresh(S, "", wanted, opener=op, wait=True)
    assert ac.get(S, "cities", "nest=geodetic")["count"] == 3
    assert ac.get(S, "cities", "format=3dtiles&nest=geodetic") == {"count": 2, "formats": {"3dtiles": 2}}
    assert ac.get(S, "open", "")["count"] == 2402
    assert sum("demo.json" in u for u in seen) == 1 and sum("index.json" in u for u in seen) == 1
    seen.clear()
    assert ac.refresh(S, "", wanted, opener=op, wait=True)      # everything is known: nothing asked
    assert not [u for u in seen if "/aggregate/" in u]


def test_breakdown_asks_index_when_demo_has_none():
    seen = []
    op = _opener(seen, {"/aggregate/demo.json": DEMO,
                        "/aggregate/index.json?set=open": {"count": 2, "datasets": [{"format": "i3s"}, {"format": "potree"}]}})
    ac.refresh(S, "", [("open", "nest=geodetic", True)], opener=op, wait=True)
    assert ac.get(S, "open")["formats"] == {"i3s": 1, "potree": 1}
    ac._demo_read.clear()
    ac.refresh(S, "", [("cities", "", False)], opener=op, wait=True)   # demo.json again: the breakdown stays
    assert ac.get(S, "open")["formats"] == {"i3s": 1, "potree": 1}


def test_offline_leaves_no_count_and_retries_later(monkeypatch):
    seen = []
    op = _opener(seen, {"/aggregate/": urllib.error.URLError("offline")})
    ac.refresh(S, "", [("cities", "", False)], opener=op, wait=True)
    assert ac.get(S, "cities") is None
    n = len(seen)
    ac.refresh(S, "", [("cities", "", False)], opener=op, wait=True)   # within RETRY_S: not asked again
    assert sum("/aggregate/" in u for u in seen[n:]) == 0
    monkeypatch.setattr(ac, "RETRY_S", 0.0)
    ac.refresh(S, "", [("cities", "", False)], opener=op, wait=True)
    assert sum("/aggregate/" in u for u in seen[n:]) >= 1


def test_a_manifest_finds_its_count_after_start():
    url = ag.set_url(S, "upload-" + "a" * 32, "nest=geodetic")
    ac.started(url, r"\\nas\share\sets.json")
    assert ac.get_name(S, r"\\nas\share\sets.json") == "upload-" + "a" * 32
    ac._store(ac.key(S, "upload-" + "a" * 32, ""), {"count": 5, "formats": None})
    assert ac.get(S, r"\\nas\share\sets.json", "nest=geodetic")["count"] == 5


def test_describe():
    assert ac.describe(None) == ""
    assert ac.describe({"count": 1, "formats": None}) == "1 dataset"
    assert ac.describe({"count": 1031, "formats": {"i3s": 797, "3dtiles": 227, "copc": 1, "potree": 6}}) == \
        "1,031 datasets: 797 I3S, 227 3D Tiles, 6 Potree, 1 COPC"
    assert ac.describe({"count": 109, "formats": {"3dtiles": 109}}, S) == "109 datasets, 3D Tiles (from 3dtiled.example)"


def test_builtin_names_hold_no_count():
    for e in library.BUILTIN_TILESETS:
        if e["kind"] != "AGGREGATE":
            continue
        assert not re.search(r"\(\d[\d,]*|\d+ (datasets|city meshes)", e["name"]), e["name"]
    sets = {e["url"] for e in library.BUILTIN_TILESETS if e.get("kind") == "AGGREGATE"}
    assert "heritage-meshes" in sets and "openheritage3d" in sets
    assert "iconem-public" in sets and "iconem-full" not in sets and "iconem" not in sets   # only the public projects
    # the user's choice, 2026-12-07: these public 3dtiled sets stay out of the built-in library
    assert not sets & {"aerometrex", "buildings-3d", "esri-3d", "flai", "funes"}
    # the worldwide photomeshes come as 3dtiled's two halves by size (2026-12-08); the whole set only as its
    # 3D Tiles only cut (the user's choice, 2026-12-08), its members at their producers' own addresses, with
    # nothing of the 3dtiled server in between (direct=1, the user's choice, 2026-12-09)
    assert {"photomeshes-world-small", "photomeshes-world-large"} <= sets
    whole = [e for e in library.BUILTIN_TILESETS if e["url"] == "photomeshes-world"]
    assert [e["agg_params"] for e in whole] == ["nest=geodetic&direct=1"] and "3D Tiles only" in whole[0]["name"]
    halves = [e for e in library.BUILTIN_TILESETS if e["url"].startswith("photomeshes-world-")]
    assert [e["agg_params"] for e in halves] == ["nest=geodetic"] * 2 and all("50 km" in e["name"] for e in halves)
