"""Load timeline: per-tile timestamps through the whole loading pipeline (developer tool, no bpy).

Off unless the developer preference "Record Load Timeline" (or the environment variable OGC3D_TIMELINE=1) is
on at Start. Recording is a tuple appended to a list (atomic under the GIL); nothing else happens per event.

Events: (t, thread id, stage, tile, extra). ``t`` is time.perf_counter(); ``tile`` is the tile's URL with the
query string and fragment removed (``redact``), so keys and session tokens never reach the file.

Stages:
  request     cesium-native asks the accessor for a URL (any thread)
  http        the response arrived at the accessor: extra = (bytes, status, seconds since request)
  net         the same, below the HTTP cache: only requests the cache could not answer
  prepare     our prepare_in_load_thread (worker): extra = (wall s, thread CPU s) for each span below
  extract / weld / seam / pixels / ply   parts of it (worker)
  ready       prepare_in_main_thread: the tile waits on the main thread from here (extra = level, error)
  build       _build_native_tile (main): extra = (wall s, CPU s)
  select      cesium-native's update_view (selection, starting loads, main-thread loading): (wall s, CPU s)
  eval        the depsgraph evaluation after a tick's builds: tile "" and extra = (wall s, [tiles])
  shown / hidden   the stream shows or hides the tile
  frame       first 3D view draw after tiles were shown: extra = [tiles]
  tick        one streaming tick: extra = (worker_queue, main_queue, loaded, rendered)
  free        cesium-native unloaded the tile
"""
from __future__ import annotations

import json
import os
import threading
import time

CONFIG = {"enabled": False}
_events = []
_t0 = [0.0]
_shown_pending = []
_current = {}         # thread id -> tile being prepared (no threading.local: see ply_payload._face_block)


def set_current(tile) -> None:
    if CONFIG["enabled"]:
        if tile:
            _current[threading.get_ident()] = tile
        else:
            _current.pop(threading.get_ident(), None)


def current() -> str:
    return _current.get(threading.get_ident(), "")


def configure(enabled: bool) -> None:
    """Main thread, at Start: on or off, and a fresh timeline."""
    enabled = bool(enabled or os.environ.get("OGC3D_TIMELINE") == "1")
    CONFIG["enabled"] = enabled
    _events.clear()
    _shown_pending.clear()
    _t0[0] = time.perf_counter()


def on() -> bool:
    return CONFIG["enabled"]


def redact(url) -> str:
    """The URL without query string or fragment (API keys, session tokens)."""
    if not url:
        return ""
    return str(url).split("#", 1)[0].split("?", 1)[0]


def _probe_thread_cpu():
    """Per-thread CPU clock. Blender's Python on macOS has no ``time.thread_time``; there the
    process CPU clock stands in (all threads together, so CPU shares read high) and the dump says so."""
    try:
        time.thread_time()
        return time.thread_time, "thread"
    except (AttributeError, OSError):
        return time.process_time, "process"


_cpu, CPU_CLOCK = _probe_thread_cpu()


def add(stage: str, tile="", extra=None) -> None:
    if CONFIG["enabled"]:
        _events.append((time.perf_counter(), threading.get_ident(), stage, redact(tile), extra))


class span:
    """``with span("weld", key):`` records (wall s, thread CPU s) at the end."""
    __slots__ = ("stage", "tile", "t", "c")

    def __init__(self, stage, tile=None):
        self.stage, self.tile = stage, (tile if tile is not None else (current() if CONFIG["enabled"] else ""))

    def __enter__(self):
        if CONFIG["enabled"]:
            self.t, self.c = time.perf_counter(), _cpu()
        return self

    def __exit__(self, *exc):
        if CONFIG["enabled"]:
            _events.append((self.t, threading.get_ident(), self.stage, redact(self.tile),
                            (time.perf_counter() - self.t, _cpu() - self.c)))
        return False


def shown(tile) -> None:
    if CONFIG["enabled"]:
        add("shown", tile)
        _shown_pending.append(redact(tile))


def frame() -> None:
    """From a 3D view draw handler: the tiles shown since the last draw are on screen now."""
    if CONFIG["enabled"] and _shown_pending:
        tiles = list(_shown_pending)
        _shown_pending.clear()
        add("frame", "", tiles)


# ── the accessor side: request and response times ────────────────────────────
def timed_future(aio, async_system, url, future, stage="http"):
    """A future that resolves like ``future`` and records when it did (a waiting thread, as asset_fixes does
    for tileset JSON: the binding's continuations cannot call Python)."""
    t0 = time.perf_counter()
    promise = async_system.create_promise_asset_request()

    def wait():
        try:
            request = future.wait()
            response = request.response
            n = len(response.data) if response is not None else 0
            status = int(response.status_code) if response is not None else 0
            add(stage, url, (n, status, time.perf_counter() - t0))
            promise.resolve(request)
        except Exception as exc:          # noqa: BLE001
            add(stage, url, (0, -1, time.perf_counter() - t0))
            promise.reject(str(exc))
    threading.Thread(target=wait, daemon=True).start()
    return promise.future


def make_net_accessor(cs, inner):
    """Below the HTTP cache: records the requests that went to the network."""
    aio = cs.async_

    class NetTiming(aio.IAssetAccessor):
        def get(self, async_system, url, headers):
            future = inner.get(async_system, url, headers)
            return timed_future(aio, async_system, url, future, "net") if CONFIG["enabled"] else future

        def request(self, async_system, verb, url, headers, payload):
            return inner.request(async_system, verb, url, headers, payload)

        def tick(self):
            inner.tick()
    accessor = NetTiming()
    # cesium-native holds it through the C++ accessors wrapping it; without a Python reference the object is
    # collected and every get() fails with "Pure virtual IAssetAccessor.get() not implemented"
    from .asset_fixes import _KEEP
    _KEEP.append(accessor)
    return accessor


# ── dump and summary ──────────────────────────────────────────────────────────
def events() -> list:
    return list(_events)


def eval_breakdown(extras) -> dict:
    """Where the evaluations of new tiles went (ui._eval_breakdown per eval): per tile, the modifiers' own time
    (the PLY node group, the normals modifier, others) and the rest (the depsgraph's own cost: walking its
    objects, relations rebuilds); the depsgraph's objects at the last eval; what rebuilt its relations."""
    rows = [x for x in extras if len(x) > 2 and isinstance(x[2], dict)]
    if not rows:
        return {}
    n = sum(x[2].get("n", 0) for x in rows) or 1
    ev = sum(x[0] for x in rows)
    mods = {}
    rebuilds = {}
    for x in rows:
        for k, v in x[2].get("mods", {}).items():
            mods[k] = mods.get(k, 0.0) + v
        for k, v in x[2].get("rebuilds", {}).items():
            rebuilds[k] = rebuilds.get(k, 0) + v
    per = sorted(x[0] / max(1, x[2].get("n", 0)) for x in rows)
    in_graph = [sum((x[2].get("objs") or {}).get(k, 0) for k in ("visible", "hidden", "pool")) for x in rows]
    return {"evals": len(rows), "tiles": n, "eval_ms_per_tile": round(1000 * ev / n, 3),
            "median_eval_ms_per_tile": round(1000 * per[len(per) // 2], 3),
            "modifier_ms_per_tile": {k: round(1000 * v / n, 3) for k, v in mods.items()},
            "depsgraph_ms_per_tile": round(1000 * (ev - sum(mods.values())) / n, 3),
            "verts_per_tile": round(sum(x[2].get("verts", 0) for x in rows) / n, 1),
            "unparked": sum(x[2].get("unparked", 0) for x in rows),
            "objects_last": rows[-1][2].get("objs"), "objects_max_in_depsgraph": max(in_graph),
            "rebuilds": rebuilds}


def summary(evs=None) -> dict:
    """Totals per stage, the time to N % of the tiles finally shown, worker concurrency, queue depths."""
    evs = evs if evs is not None else events()
    if not evs:
        return {}
    t0 = _t0[0]
    by = {}
    for t, th, st, tile, ex in evs:
        by.setdefault(st, []).append((t, th, tile, ex))
    out = {"events": len(evs), "duration_s": round(max(e[0] for e in evs) - t0, 3)}

    def stat(xs):
        xs = sorted(xs)
        if not xs:
            return None
        return {"n": len(xs), "sum_s": round(sum(xs), 3), "median_ms": round(1000 * xs[len(xs) // 2], 2),
                "p90_ms": round(1000 * xs[int(len(xs) * 0.9)], 2), "max_ms": round(1000 * xs[-1], 2)}
    stages = {}
    for st in ("prepare", "extract", "weld", "seam", "pixels", "ply", "build", "select"):
        rows = by.get(st, [])
        if rows:
            stages[st] = {"wall": stat([r[3][0] for r in rows]),
                          "cpu": stat([r[3][1] for r in rows]) if len(rows[0][3]) > 1 else None}
    for st in ("http", "net"):
        rows = by.get(st, [])
        if rows:
            stages[st] = {"wall": stat([r[3][2] for r in rows]), "bytes": sum(r[3][0] for r in rows),
                          "errors": sum(1 for r in rows if r[3][1] < 0 or r[3][1] >= 400)}
    if by.get("eval"):
        stages["eval"] = {"wall": stat([r[3][0] for r in by["eval"]])}
        out["eval_breakdown"] = eval_breakdown([r[3] for r in by["eval"]])
    if by.get("draw"):
        dr = [r[3] for r in by["draw"]]
        stages["draw"] = {"wall": stat([d[0] / 1000.0 for d in dr]),
                          "tick_to_draw": stat([d[1] / 1000.0 for d in dr if d[1] >= 0])}
    out["stages"] = stages
    # per tile: request → http → prepare end → ready → build end → shown → first frame
    tl = {}
    for t, th, st, tile, ex in evs:
        d = tl.setdefault(tile, {})
        if st in ("request", "ready", "shown") and st not in d:
            d[st] = t
        elif st == "http" and "http" not in d:
            d["http"] = t
        elif st == "prepare":
            d["prep_start"], d["prep_end"] = t, t + ex[0]
        elif st == "build":
            d["build_end"] = t + ex[0]
        elif st == "frame":
            for x in ex:
                tl.setdefault(x, {}).setdefault("frame", t)
    waits = {"request→http": [], "http→prepare": [], "prepare": [], "prepare→ready": [], "ready→build end": [],
             "build end→shown": [], "shown→frame": []}
    for d in tl.values():
        for name, a, b in (("request→http", "request", "http"), ("http→prepare", "http", "prep_start"),
                           ("prepare", "prep_start", "prep_end"), ("prepare→ready", "prep_end", "ready"),
                           ("ready→build end", "ready", "build_end"), ("build end→shown", "build_end", "shown"),
                           ("shown→frame", "shown", "frame")):
            if a in d and b in d and d[b] >= d[a]:
                waits[name].append(d[b] - d[a])
    out["per_tile"] = {k: stat(v) for k, v in waits.items() if v}
    # the tiles shown at the end: when each first reached the screen
    state = {}
    for t, th, st, tile, ex in evs:
        if st == "shown":
            state[tile] = True
        elif st in ("hidden", "free"):
            state[tile] = False
    final = [k for k, v in state.items() if v]
    firsts = sorted(tl[k].get("frame", tl[k].get("shown")) for k in final if tl.get(k, {}).get("shown"))
    if firsts:
        out["final_tiles"] = len(firsts)
        out["time_to_pct_s"] = {p: round(firsts[min(len(firsts) - 1, int(p / 100 * len(firsts)))] - t0, 3)
                                for p in (10, 50, 90, 100)}
        last = max(final, key=lambda k: tl[k].get("frame", tl[k].get("shown", 0)))
        out["critical_path"] = {k: round(v - t0, 3) for k, v in sorted(tl[last].items(), key=lambda kv: kv[1])}
        out["critical_path_tile_level"] = next((ex for t, th, st, tile, ex in evs if st == "ready" and tile == last), None)
    shown_ever = [k for k, d in tl.items() if "shown" in d]
    out["tiles_shown_ever"] = len(shown_ever)
    out["tiles_shown_then_replaced"] = len(shown_ever) - len(final)
    # worker concurrency (prepare spans): time-weighted mean and max overlap, distinct threads
    spans = sorted((r[0], r[0] + r[3][0]) for r in by.get("prepare", []))
    if spans:
        pts = sorted([(a, 1) for a, b in spans] + [(b, -1) for a, b in spans])
        cur = peak = 0
        busy = area = 0.0
        last_t = pts[0][0]
        for t, d in pts:
            if cur:
                busy += t - last_t
                area += cur * (t - last_t)
            cur += d
            peak = max(peak, cur)
            last_t = t
        out["workers"] = {"threads": len({r[1] for r in by["prepare"]}), "peak_parallel": peak,
                          "mean_parallel_while_busy": round(area / busy, 2) if busy else 0,
                          "busy_s": round(busy, 3),
                          "cpu_over_wall": round(sum(r[3][1] for r in by["prepare"]) /
                                                 max(sum(r[3][0] for r in by["prepare"]), 1e-9), 3)}
    ticks = by.get("tick", [])
    if ticks:
        out["queues"] = [(round(t - t0, 2), *ex) for t, th, tile, ex in ticks[::max(1, len(ticks) // 60)]]
    return out


def dump(path: str) -> str:
    """Write the events and the summary as JSON (tile URLs already redacted). Returns the path."""
    evs = events()
    t0 = _t0[0]
    data = {"version": 1, "cpu_clock": CPU_CLOCK, "summary": summary(evs),
            "events": [(round(t - t0, 6), th, st, tile, ex) for t, th, st, tile, ex in evs]}
    with open(path, "w") as fh:
        json.dump(data, fh, default=str)
    return path
