"""Blender's Allow Online Access: what counts as the internet, and what is refused while it is off."""
import pytest

from blender_ogc3dtiles import geosearch, online


def test_remote_is_http_off_this_computer():
    assert online.is_remote("https://3dtiled.iconem.com/aggregate/tileset.json?set=open")
    assert online.is_remote("http://example.org/tileset.json")
    for local in ("http://localhost:3001/aggregate/tileset.json", "http://127.0.0.1:8080/t.json", "http://[::1]/t.json",
                  "C:/data/tileset.json", "/data/tileset.json", "file:///data/tileset.json", "", "ion://1", "globe:"):
        assert not online.is_remote(local), local


def test_entries_that_need_the_internet():
    n = online.needs_online
    assert n("TILESET", "https://x/tileset.json") and not n("TILESET", "D:/tiles/tileset.json")
    assert n("ION", "") and n("GOOGLE", "")
    assert not n("GLOBE", "") and n("GLOBE", "", [("URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")])
    assert not n("GLOBE", "", [("DEBUG", ""), ("GEOJSON", "C:/a.geojson")]) and n("GLOBE", "", [("BING", "")])
    assert n("AGGREGATE", "", server="https://3dtiled.iconem.com")
    assert not n("AGGREGATE", "", server="http://localhost:3001")      # the 3D Tiled desktop app


def test_check_raises_only_offline_and_only_for_the_internet(monkeypatch):
    assert online.allowed()                               # outside Blender: nothing is refused
    online.check("https://example.org/a")
    monkeypatch.setattr(online, "allowed", lambda: False)
    online.check("http://localhost:3001/a")
    online.check("C:/a.json")
    with pytest.raises(online.Offline, match="Allow Online Access is off.*example.org"):
        online.check("https://example.org/a")
    with pytest.raises(online.Offline):                   # place search asks nothing
        geosearch._get("https://photon.komoot.io/api/?q=x")


def test_a_failed_first_request_is_said_without_the_address():
    t = online.load_error_text("200: Received status code 400 for tileset https://tile.example.com/root.json?key=SECRET")
    assert t == "Did not load: HTTP 400 (refused, check the key or the address)"
    assert "SECRET" not in online.load_error_text("0: could not resolve https://h.example/t.json?key=SECRET now")
    assert online.load_error_text("503: Received status code 503 for tileset x") == "Did not load: HTTP 503 (server error)"
    assert online.load_error_text("") == "Did not load"
