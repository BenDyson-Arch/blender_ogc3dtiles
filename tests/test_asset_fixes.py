"""Tileset JSON fix: tiles without content refine to their children."""
import json

from blender_ogc3dtiles.tileset import asset_fixes


def _tile(ge, children=(), **extra):
    t = {"boundingVolume": {"box": [0] * 12}, "geometricError": ge, "children": list(children)}
    t.update(extra)
    if not t["children"]:
        del t["children"]
    return t


def _tileset(root):
    return json.dumps({"asset": {"version": "1.1"}, "geometricError": root["geometricError"],
                       "root": root}).encode()


def test_empty_levels_take_the_parent_error():
    leaf = _tile(1.0, content={"uri": "a.glb"})
    data = _tileset(_tile(8.0, [_tile(4.0, [_tile(2.0, [leaf])])]))
    out = json.loads(asset_fixes.refine_through_empty_tiles(data))
    l1 = out["root"]["children"][0]
    l2 = l1["children"][0]
    assert out["root"]["geometricError"] == 8.0          # the root keeps its own
    assert l1["geometricError"] == 8.0 and l2["geometricError"] == 8.0
    assert l2["children"][0]["geometricError"] == 1.0    # content tiles are untouched


def test_tiles_with_content_keep_their_error():
    data = _tileset(_tile(8.0, [
        _tile(4.0, [_tile(2.0, content={"uri": "a.glb"})], content={"uri": "b.glb"}),
        _tile(4.0, [_tile(2.0, content={"uri": "c.glb"})], contents=[{"uri": "d.glb"}]),
        _tile(4.0, content={"uri": "ext.json"}),
        _tile(4.0, [_tile(2.0)], implicitTiling={"subdivisionScheme": "QUADTREE"}),
    ]))
    out = asset_fixes.refine_through_empty_tiles(data)
    assert out is data


def test_empty_leaves_and_larger_errors_are_left_alone():
    data = _tileset(_tile(8.0, [_tile(4.0), _tile(9.0, [_tile(1.0, content={"uri": "a.glb"})])]))
    assert asset_fixes.refine_through_empty_tiles(data) is data


def test_non_tileset_json_passes_through():
    for raw in (b'{"tileAvailability": {"constant": 1}}', b"not json", b'{"root": 3}'):
        assert asset_fixes.refine_through_empty_tiles(raw) is raw


def test_network_file_urls():
    from blender_ogc3dtiles.tileset.asset_fixes import is_network_file_url
    assert is_network_file_url("file:////nas/share/tiles/tileset.json")
    assert is_network_file_url("file://nas/share/tiles/tileset.json")
    assert not is_network_file_url("file:///C:/tiles/tileset.json")   # a local drive
    assert not is_network_file_url("file://localhost/C:/tiles/tileset.json")
    assert not is_network_file_url("https://example.com/tileset.json")


def test_serve_file_etag_and_304(tmp_path):
    import os
    from blender_ogc3dtiles.tileset.asset_fixes import serve_file
    f = tmp_path / "tile.b3dm"
    f.write_bytes(b"b3dm" + bytes(24))
    status, ctype, headers, data = serve_file(str(f), None)
    assert status == 200 and data.startswith(b"b3dm") and ctype == "application/octet-stream"
    assert headers["Cache-Control"] == "max-age=0" and headers["ETag"].startswith('"')
    # unchanged: 304 without reading; changed: 200 with a new ETag
    assert serve_file(str(f), headers["ETag"])[0] == 304
    st = os.stat(f)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    status2, _c, headers2, _d = serve_file(str(f), headers["ETag"])
    assert status2 == 200 and headers2["ETag"] != headers["ETag"]
    assert serve_file(str(tmp_path / "missing.json"), None)[0] == 404


def test_network_threads_follow_the_loads_within_bounds():
    from blender_ogc3dtiles.tileset.asset_fixes import (
        NETWORK_THREADS,
        NETWORK_THREADS_MAX,
        network_threads_for,
    )
    assert network_threads_for(20) == NETWORK_THREADS
    assert network_threads_for(256) == 256                      # Concurrent Requests at its maximum
    assert network_threads_for(256 + 2 * 20) == 296             # plus two raster overlays
    assert network_threads_for(10_000) == NETWORK_THREADS_MAX


class _Future:
    def __init__(self):
        self.value, self.error, self.done = None, None, False

    def is_ready(self):
        return self.done

    def wait(self):
        assert self.done, "wait() on a future that is not done would block"
        if self.error:
            raise RuntimeError(self.error)
        return self.value


class _Promise:
    def __init__(self):
        import threading
        self.result = None
        self.event = threading.Event()

    def resolve(self, v):
        self.result = ("ok", v)
        self.event.set()

    def reject(self, msg):
        self.result = ("error", msg)
        self.event.set()


def test_waiters_hand_back_each_request_when_it_is_done_in_any_order():
    import time

    from blender_ogc3dtiles.tileset.asset_fixes import _Waiters
    w = _Waiters(n=2, sweep_s=0.001)
    done = []
    futures = [_Future() for _ in range(50)]
    promises = [_Promise() for _ in futures]
    for i, (f, p) in enumerate(zip(futures, promises, strict=True)):
        w.add(f, p, lambda i=i: done.append(i))
    assert len(w.threads) == 2                   # a fixed pool, not a thread per request
    slow = futures[0]                  # the oldest request stays open: no one waits behind it
    for i, f in enumerate(futures[1:], 1):
        f.value, f.error = i, ("boom" if i == 7 else None)
        f.done = True
    for p in promises[1:]:
        assert p.event.wait(2.0)
    assert not promises[0].event.is_set()
    assert promises[3].result == ("ok", 3) and promises[7].result == ("error", "boom")
    slow.value, slow.done = 0, True
    assert promises[0].event.wait(2.0) and promises[0].result == ("ok", 0)
    t0 = time.monotonic()
    while len(done) < 50 and time.monotonic() - t0 < 2.0:
        time.sleep(0.001)
    assert sorted(done) == list(range(50)) and w.pending() == 0
    assert len(w.threads) == 2


def test_a_retired_pool_takes_no_new_request_and_shuts_down_after_its_last():
    import time

    from blender_ogc3dtiles.tileset import asset_fixes

    class _TP:
        def __init__(self, n):
            self.n, self.down = n, False

        def shutdown(self):
            self.down = True

    class _Aio:
        IAssetAccessor = object
        NativeTaskProcessor = _TP

        @staticmethod
        def AsyncSystem(tp):
            return ("system", tp)

    class _Cs:
        async_ = _Aio

    calls, futures = [], []

    class _Inner:
        def get(self, system, url, headers):
            calls.append(system[1])
            futures.append(_Future())
            return futures[-1]

    class _Sys:
        def create_promise_asset_request(self):
            p = _Promise()
            p.future = None
            return p

    acc = asset_fixes.make_network_threads_accessor(_Cs, _Inner(), 20)
    assert acc.threads() == asset_fixes.NETWORK_THREADS
    acc.get(_Sys(), "https://x/a.glb", [])
    first = calls[-1]
    assert acc.resize(300) == 300 and acc.threads() == 300
    acc.get(_Sys(), "https://x/b.glb", [])
    assert calls[-1] is not first and calls[-1].n == 300       # new requests go to the new pool
    assert not first.down                                       # its request is still open
    for f in futures:
        f.done = True
    t0 = time.monotonic()
    while not first.down and time.monotonic() - t0 < 2.0:
        time.sleep(0.001)
    assert first.down and not calls[-1].down                    # shut down after its last answer
