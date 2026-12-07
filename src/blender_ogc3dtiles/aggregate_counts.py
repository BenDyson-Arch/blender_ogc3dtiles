"""How many datasets a 3dtiled aggregate set holds, as the server says. No bpy.

The counts change as the server's sets grow, so the add-on never writes them down: it asks, in the background,
and keeps the answers in memory for the session.

  * ``<server>/aggregate/demo.json``: every set the server lists, with its ``count`` and, for a set that is not
    made of other sets, its ``entries`` (each with its ``format``). One request gives the count of every plain
    set, and the per-format breakdown of most;
  * ``<server>/aggregate/index.json?set=<name>&<filters>``: one set's ``count`` and ``datasets[]`` (each with
    its ``format``), with the server's filters applied (``format=3dtiles``). Asked for an entry with filters, a
    set demo.json does not list (a manifest's ``upload-…`` set), and on Start for the entry's breakdown.

``max_km`` is the add-on's own filter (aggregate.split_max_km): its count is the index's datasets minus the wide
ones the add-on hides. Nothing here is called while Blender draws: ``get`` only reads the cache; ``refresh``
starts a thread.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

from . import aggregate

FORMAT_LABELS = {"3dtiles": "3D Tiles", "i3s": "I3S", "potree": "Potree", "copc": "COPC", "ept": "EPT",
                 "sog": "SOG", "": "other"}
NEUTRAL_PARAMS = {"nest", "lean", "transform", "hide"}   # change how a set streams, not what it holds
TIMEOUT_S = 30.0
RETRY_S = 60.0                     # a failed request is asked again after this long, on the next refresh
MAX_INDEX_REQUESTS = 12            # index.json asked at most this many times by one refresh

_counts: dict = {}                 # (server, set, filters) -> {"count": int, "formats": {format: n} | None}
_failed: dict = {}                 # url -> when it failed
_alias: dict = {}                  # (server, manifest path) -> its set name, from the last Start
_demo_read: set = set()            # servers whose demo.json was read this session
_lock = threading.Lock()
_thread = None
generation = 0                     # bumped by every answer: the UI redraws when it changes


def filters(params: str) -> str:
    """The parameters that change which datasets a set holds, sorted: ``nest=geodetic&format=3dtiles`` gives
    ``format=3dtiles``."""
    keep = []
    for part in (params or "").strip().lstrip("?&").split("&"):
        k, _, v = part.partition("=")
        k = k.strip().lower()
        if k and k not in NEUTRAL_PARAMS and k != "set":
            keep.append(f"{k}={v.strip()}")
    return "&".join(sorted(keep))


def key(server: str, name: str, params: str = "") -> tuple:
    return (aggregate._server(server), name.strip(), filters(params))


def get_name(server: str, value: str) -> str:
    """The set an entry streams: its set name, or the set its manifest file became on a Start ("" before)."""
    v = (value or "").strip().strip('"')
    return v if aggregate.is_set_name(v) else _alias.get((aggregate._server(server), v), "")


def get(server: str, value: str, params: str = ""):
    """The cached count of an entry (a set name, or a manifest file sent on a Start this session):
    ``{"count": n, "formats": {...} | None}``, or None while unknown. No network."""
    name = get_name(server, value)
    return _counts.get(key(server, name, params)) if name else None


def _breakdown(items) -> dict:
    """{format: n}; {} when no dataset says its format (a set's sample entries)."""
    out = Counter(str(d.get("format") or "") for d in items if isinstance(d, dict))
    return {} if set(out) <= {""} else dict(out)


def parse_demo(data) -> dict:
    """demo.json -> {set: {"count", "formats"}}. The breakdown only when the set's entries are all there (a set
    made of other sets lists a sample)."""
    out = {}
    if not isinstance(data, dict):
        return out
    for name, s in data.items():
        if not isinstance(s, dict):
            continue
        n = s.get("count")
        if not isinstance(n, int) or isinstance(n, bool):
            continue
        entries = s.get("entries")
        full = isinstance(entries, list) and len(entries) == n and not s.get("include")
        formats = _breakdown(entries) if full else None
        out[str(name)] = {"count": n, "formats": formats or None}
    return out


def parse_index(data, max_km=None) -> dict:
    """index.json -> {"count", "formats"}; with ``max_km``, without the datasets the add-on hides."""
    if not isinstance(data, dict):
        raise ValueError("index.json is not an object")
    datasets = data.get("datasets")
    if not isinstance(datasets, list):
        n = data.get("count")
        if not isinstance(n, int) or isinstance(n, bool):
            raise ValueError("index.json has no count")
        return {"count": n, "formats": None}
    if max_km is not None:
        wide = set(aggregate.wide_ids(data, max_km))
        datasets = [d for d in datasets if not (isinstance(d, dict) and str(d.get("id")) in wide)]
    return {"count": len(datasets), "formats": _breakdown(datasets)}


def _read(url: str, opener):
    with opener(urllib.request.Request(url), timeout=TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ok_to_ask(url: str) -> bool:
    t = _failed.get(url)
    return t is None or time.monotonic() - t >= RETRY_S


def _store(k: tuple, value: dict) -> None:
    global generation
    with _lock:
        _counts[k] = value
        generation += 1


def fetch_demo(server: str, opener=urllib.request.urlopen) -> bool:
    """Every listed set's count, into the cache. False when the server did not answer."""
    s = aggregate._server(server)
    url = f"{s}/aggregate/demo.json"
    if not _ok_to_ask(url):
        return False
    try:
        sets = parse_demo(_read(url, opener))
    except (urllib.error.URLError, OSError, ValueError):
        _failed[url] = time.monotonic()
        return False
    for name, c in sets.items():
        k = (s, name, "")
        old = _counts.get(k)
        if old is not None and old.get("formats") and not c["formats"]:
            continue                                 # a breakdown index.json gave stays
        _store(k, c)
    return True


def fetch_index(server: str, name: str, params: str = "", opener=urllib.request.urlopen) -> bool:
    """One set's count and breakdown with the entry's filters, into the cache."""
    rest, limit = aggregate.split_max_km(filters(params))
    url = aggregate.set_url(server, name, rest).replace("/aggregate/tileset.json?", "/aggregate/index.json?", 1)
    if not _ok_to_ask(url):
        return False
    try:
        c = parse_index(_read(url, opener), limit)
    except (urllib.error.URLError, OSError, ValueError):
        _failed[url] = time.monotonic()
        return False
    _store(key(server, name, params), c)
    return True


def plan(server: str, wanted) -> list:
    """The (set, params) of ``wanted`` that need their own index.json: those not in the cache (an entry with
    filters, a set demo.json does not list), and with ``breakdown`` those whose formats are not known."""
    out, seen = [], set()
    for name, params, breakdown in wanted:
        if not aggregate.is_set_name(name or ""):
            continue
        k = key(server, name, params)
        if k in seen:
            continue
        seen.add(k)
        c = _counts.get(k)
        if c is not None and (c.get("formats") or not breakdown):
            continue
        out.append((name, params))
    return out


def refresh(primary: str, fallback: str, wanted, opener=urllib.request.urlopen, wait: bool = False) -> bool:
    """Fill the cache for ``wanted`` [(set name, params, breakdown wanted)] in a thread: demo.json once a session
    (again after a failure), then index.json where it is needed. False when a refresh is already running."""
    global _thread
    wanted = list(wanted)

    def run():
        server = aggregate.pick_server(primary, fallback, probe=True, opener=opener)
        s = aggregate._server(server)
        if s not in _demo_read and fetch_demo(server, opener):
            _demo_read.add(s)
        for name, params in plan(server, wanted)[:MAX_INDEX_REQUESTS]:
            fetch_index(server, name, params, opener)

    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _thread = threading.Thread(target=run, name="3dtiled-counts", daemon=True)
        _thread.start()
        t = _thread
    if wait:
        t.join()
    return True


def busy() -> bool:
    return _thread is not None and _thread.is_alive()


def started(url: str, value: str) -> None:
    """A Start streamed ``url`` (an aggregate tileset URL) for the entry ``value``: remember the set a manifest
    file became, so the entry's panel finds its count."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return
    if not parts.path.endswith("/aggregate/tileset.json"):
        return
    name = dict(parse_qsl(parts.query)).get("set", "")
    v = (value or "").strip().strip('"')
    if name and v and not aggregate.is_set_name(v):
        _alias[(f"{parts.scheme}://{parts.netloc}", v)] = name


def describe(c, server: str = "") -> str:
    """``1,031 datasets: 797 I3S, 227 3D Tiles, 6 Potree, 1 COPC`` (the breakdown when known)."""
    if not c:
        return ""
    n = c["count"]
    text = f"{n:,} dataset{'s' if n != 1 else ''}"
    formats = c.get("formats") or {}
    if len(formats) > 1:
        text += ": " + ", ".join(f"{m:,} {FORMAT_LABELS.get(f, f)}"
                                 for f, m in sorted(formats.items(), key=lambda kv: (-kv[1], kv[0])))
    elif len(formats) == 1:
        f = next(iter(formats))
        text += f", {FORMAT_LABELS.get(f, f)}"
    return text + (f" (from {server.split('://', 1)[-1]})" if server else "")


def clear() -> None:
    """Forget everything (tests)."""
    global generation
    with _lock:
        _counts.clear()
        _failed.clear()
        _alias.clear()
        _demo_read.clear()
        generation = 0
