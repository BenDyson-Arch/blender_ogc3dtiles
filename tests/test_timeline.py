"""Load timeline (tileset.timeline): redaction and the summary."""
import json

from blender_ogc3dtiles.tileset import timeline as tl


def test_redaction_drops_keys_and_tokens():
    url = "https://tile.googleapis.com/v1/3dtiles/datasets/CgA/files/UlRQ.glb?session=abc&key=SECRET#x"
    assert tl.redact(url) == "https://tile.googleapis.com/v1/3dtiles/datasets/CgA/files/UlRQ.glb"
    assert tl.redact(None) == ""


def test_off_records_nothing():
    tl.configure(False)
    tl.add("request", "u?key=1")
    with tl.span("weld", "u"):
        pass
    assert tl.events() == []


def test_dump_has_no_query_and_a_summary(tmp_path, monkeypatch):
    monkeypatch.delenv("OGC3D_TIMELINE", raising=False)
    tl.configure(True)
    try:
        u = "https://h/t1.glb?key=SECRET"
        tl.add("request", u)
        tl.add("http", u, (1000, 200, 0.05))
        tl.set_current(u)
        with tl.span("prepare"):
            with tl.span("seam"):
                pass
        tl.set_current(None)
        tl.add("ready", u, (3, 1.0))
        with tl.span("build", u):
            pass
        tl.shown(u)
        tl.frame()
        path = tl.dump(str(tmp_path / "t.json"))
    finally:
        tl.configure(False)
    text = open(path).read()
    assert "SECRET" not in text and "key=" not in text
    d = json.loads(text)
    s = d["summary"]
    assert s["final_tiles"] == 1 and set(s["time_to_pct_s"]) == {"10", "50", "90", "100"}
    assert {"prepare", "seam", "build", "http"} <= set(s["stages"])
    assert s["per_tile"]["request→http"]["n"] == 1
    assert [e[2] for e in d["events"]][:2] == ["request", "http"]


def test_cpu_clock_without_thread_time(monkeypatch):
    """Blender's Python on macOS has no time.thread_time: spans must still work (process CPU clock)."""
    import time as _time

    from blender_ogc3dtiles.tileset import timeline
    monkeypatch.delattr(_time, "thread_time", raising=False)
    cpu, name = timeline._probe_thread_cpu()
    assert name == "process" and cpu is _time.process_time
    monkeypatch.setattr(timeline, "_cpu", cpu)
    monkeypatch.setitem(timeline.CONFIG, "enabled", True)
    with timeline.span("weld", "t.glb"):
        pass
