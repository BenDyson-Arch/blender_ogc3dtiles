import io
import json

import pytest

from blender_ogc3dtiles import aggregate as ag


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(seen, name="upload-" + "a" * 32):
    def open_(req, timeout=0):
        seen.append((req.full_url, req.get_method(), json.loads(req.data.decode("utf-8"))))
        return _Resp(json.dumps({"set": name, "count": 1}).encode())
    return open_


def test_a_bare_word_is_a_set_name():
    assert ag.is_set_name("opendata") and ag.is_set_name("iconem-open")
    assert not ag.is_set_name("sets.json")
    assert not ag.is_set_name(r"\\nas\share\iconem.json")
    assert not ag.is_set_name("C:/data/iconem.json")


def test_set_url():
    assert ag.set_url("https://h.example/", "opendata") == "https://h.example/aggregate/tileset.json?set=opendata"
    assert ag.set_url("", "opendata", "&nest=geodetic").startswith(ag.DEFAULT_SERVER + "/aggregate/tileset.json?set=opendata&nest=geodetic")
    assert ag.tileset_url("https://h.example", "opendata", "nest=flat") == "https://h.example/aggregate/tileset.json?set=opendata&nest=flat"
    assert ag.tileset_url("https://h.example", "  ") == ""


def test_a_manifest_is_posted_on_start_only(tmp_path):
    f = tmp_path / "team.json"
    f.write_text(json.dumps({"label": "Team", "entries": [{"url": "https://x.example/a/cloud.js", "format": "potree"}]}))
    seen = []
    assert ag.tileset_url("https://h.example", str(f), opener=_opener(seen)) == ""      # never sent yet
    assert not seen
    url = ag.tileset_url("https://h.example", str(f), "nest=geodetic", post=True, opener=_opener(seen))
    assert url == "https://h.example/aggregate/tileset.json?set=upload-" + "a" * 32 + "&nest=geodetic"
    assert seen[0][0] == "https://h.example/aggregate/set" and seen[0][1] == "POST"
    assert seen[0][2]["entries"][0]["format"] == "potree"
    assert ag.tileset_url("https://h.example", str(f), "nest=geodetic", opener=_opener(seen)) == url   # remembered
    assert len(seen) == 1


def test_a_bad_manifest_says_why(tmp_path):
    f = tmp_path / "bad.json"
    f.write_text("{}")
    with pytest.raises(ValueError, match="entries"):
        ag.tileset_url("https://h.example", str(f), post=True, opener=_opener([]))
    f.write_text(json.dumps([{"url": "ftp://x"}]))
    with pytest.raises(ValueError, match="entry 0"):
        ag.read_manifest(str(f))
    with pytest.raises(ValueError, match="not found"):
        ag.tileset_url("https://h.example", str(tmp_path / "none.json"), post=True, opener=_opener([]))


def test_max_km_hides_the_wide_datasets():
    index = {"datasets": [{"id": "small", "radius": 4000.0}, {"id": "wide", "radius": 30000.0},
                          {"id": "unknown"}, {"id": "edge", "radius": 10000.0}]}
    assert ag.wide_ids(index, 20.0) == ["wide", "unknown"]       # no known size: no known place either
    assert ag.split_max_km("nest=geodetic&max_km=20") == ("nest=geodetic", 20.0)
    assert ag.split_max_km("&nest=geodetic") == ("nest=geodetic", None)
    seen = []

    def open_(req, timeout=0):
        seen.append(req.full_url)
        return _Resp(json.dumps(index).encode())
    assert ag.tileset_url("https://k.example", "open", "nest=geodetic&max_km=20", opener=open_) == ""   # not read yet
    url = ag.tileset_url("https://k.example", "open", "nest=geodetic&max_km=20", post=True, opener=open_)
    assert seen == ["https://k.example/aggregate/index.json?set=open&nest=geodetic"]
    assert url == "https://k.example/aggregate/tileset.json?set=open&nest=geodetic&hide=wide,unknown"
    assert ag.tileset_url("https://k.example", "open", "nest=geodetic&max_km=20", opener=open_) == url
    assert len(seen) == 1


def test_the_fallback_server_is_used_when_the_server_does_not_answer():
    import urllib.error
    ag._alive.clear()
    asked = []

    def open_(req, timeout=0):
        asked.append(req.full_url)
        if "down.example" in req.full_url:
            raise urllib.error.URLError("timed out")
        if "proxy.example" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 502, "Bad gateway", {}, None)
        return _Resp(b"ok")

    assert ag.pick_server("https://up.example", "http://localhost:3001", opener=open_) == "https://up.example"
    assert ag.pick_server("https://down.example/", "http://localhost:3001", opener=open_) == "http://localhost:3001"
    assert ag.pick_server("https://proxy.example", "http://localhost:3001", opener=open_) == "http://localhost:3001"
    n = len(asked)
    assert ag.pick_server("https://down.example", "http://localhost:3001", probe=False) == "http://localhost:3001"
    assert ag.pick_server("https://down.example", "http://localhost:3001", opener=open_) == "http://localhost:3001"
    assert len(asked) == n                            # remembered: a step never waits for a server
    assert ag.pick_server("https://down.example", "", opener=open_) == "https://down.example"
    assert ag.pick_server("https://never.example", "http://localhost:3001", probe=False) == "https://never.example"
    ag._alive.clear()


def test_buildings_are_asked_lean_by_what_the_scene_reads_and_meshopt():
    b = "https://3dtiled.iconem.com/buildings/tileset.json"
    assert ag.buildings_url(b, read_metadata=False) == b + "?lean=1&transform=meshopt"
    assert ag.buildings_url(b, read_metadata=True) == b + "?lean=normals&transform=meshopt"   # feature ids and table stay
    assert ag.buildings_url(b + "?transform=meshopt", False) == b + "?transform=meshopt&lean=1"
    assert ag.buildings_url("  " + b + " ", False) == b + "?lean=1&transform=meshopt"
    # the desktop app, and the servers of the preferences
    assert ag.buildings_url("http://localhost:3001/buildings/tileset.json", False).endswith("?lean=1&transform=meshopt")
    mine = "https://tiles.example:8443/buildings/tileset.json"
    assert ag.buildings_url(mine, False) == mine
    assert ag.buildings_url(mine, False, servers=("https://tiles.example:8443/", "")) == mine + "?lean=1&transform=meshopt"


def test_buildings_url_keeps_what_the_url_says():
    b = "https://3dtiled.iconem.com/buildings/tileset.json"
    # lean said: kept, meshopt still added; transform said (even empty: uncompressed): kept, lean still added
    assert ag.buildings_url(b + "?lean=0", False) == b + "?lean=0&transform=meshopt"
    assert ag.buildings_url(b + "?lean=ids", True) == b + "?lean=ids&transform=meshopt"
    assert ag.buildings_url(b + "?transform=", True) == b + "?transform=&lean=normals"
    for q in ("?transform=meshopt&LEAN=normals", "?lean&transform", "?lean=0&transform="):   # both said: as it is
        assert ag.buildings_url(b + q, False) == b + q
        assert ag.buildings_url(b + q, True) == b + q
    for other in ("https://3dtiled.iconem.com/aggregate/tileset.json?set=opendata",
                  "https://3dtiled.iconem.com/buildings/2/0/0.json?release=1",
                  "https://example.com/buildings/tileset.json",                      # somebody else's buildings
                  "file:///C:/data/buildings/tileset.json", "C:/data/buildings/tileset.json",
                  "ion://96188", "globe://wgs84", ""):
        assert ag.buildings_url(other, False) == other
        assert ag.buildings_url(other, True) == other


def test_an_aggregate_passes_the_stream_settings_on_when_asked():
    a = "https://3dtiled.iconem.com/aggregate/tileset.json?set=cities&nest=geodetic"
    assert ag.forward_url(a, read_metadata=False) == a + "&lean=1&transform=meshopt"
    assert ag.forward_url(a, read_metadata=True) == a + "&lean=normals&transform=meshopt"
    assert ag.forward_url(a, False, meshopt=False) == a + "&lean=1"
    # the entry's own Parameters win
    assert ag.forward_url(a + "&lean=0", False) == a + "&lean=0&transform=meshopt"
    assert ag.forward_url(a + "&transform=draco", True) == a + "&transform=draco&lean=normals"
    # any server (the fallback, a team's own), the max_km cut's hide= kept
    local = "http://localhost:3001/aggregate/tileset.json?set=open&nest=geodetic&hide=ab12,cd34"
    assert ag.forward_url(local, False) == local + "&lean=1&transform=meshopt"
    # nothing else: a manifest not sent yet, the buildings, an index
    for other in ("aggregate:C:/sets/ours.json", "", "https://3dtiled.iconem.com/buildings/tileset.json",
                  "https://3dtiled.iconem.com/aggregate/index.json?set=open", "file:///C:/aggregate/tileset.json"):
        assert ag.forward_url(other, False) == other


def test_forward_url_lean_is_its_own_choice():
    a = "https://3dtiled.iconem.com/aggregate/tileset.json?set=photomeshes-world"
    assert ag.forward_url(a, False, meshopt=True, lean=False) == a + "&transform=meshopt"
    assert ag.forward_url(a, True, meshopt=False, lean=False) == a
    assert ag.forward_url(a, True, meshopt=False, lean=True) == a + "&lean=normals"
