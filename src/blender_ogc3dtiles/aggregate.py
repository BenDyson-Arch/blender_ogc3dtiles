"""3dtiled aggregate sets: many datasets served as one tileset of tilesets. No bpy.

A 3dtiled server (https://github.com/Iconem/3dtiled-to-3dtiles) builds, on request, a tileset whose leaves are the
datasets of a *set*. An entry of type *3dtiled aggregate* names the set one of two ways:

  * a **set name** the server knows (``opendata``): the URL is ``<server>/aggregate/tileset.json?set=<name>``;
  * a **manifest file**, ``{"label": …, "entries": [{"url": …, "format": "potree" | "copc" | "3dtiles",
    "name": …}, …]}``, kept wherever the team keeps it (a NAS share). On Start the file is posted to
    ``<server>/aggregate/set``, which answers with a set name made of a hash of the entries
    (``upload-<32 hex>``). The server never lists such a set: whoever has the file can open it, nobody else.
    Posting again gives the same name, so the file is the up-to-date source: edit it, Start again.

The share links of a manifest are sent to that server and nowhere else; they never sit in the add-on.

One parameter is the add-on's own: ``max_km=20`` keeps the datasets up to 20 km wide. The server has no such
filter, so on Start the add-on reads the set's ``index.json`` (each dataset's radius) and hides the wider ones
with the server's ``hide=<ids>``. Datasets whose size the server does not know are kept.

An entry can also ask for its members' tiles lean and compressed (``forward_url``: *Pass stream settings to
members*, with its *Compression*): ``lean`` and ``transform`` go on the aggregate's request, and reach the
members only when the server adds them to the ones it streams itself.

Two servers can be set in the preferences: the 3dtiled server and a fallback, by default the 3D Tiled desktop app
on this computer (``http://localhost:3001``, which serves the same sets and takes the same manifests). On Start the
first one is asked whether it answers (``pick_server``); when it does not, the fallback is used if it does.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit

DEFAULT_SERVER = "https://3dtiled.iconem.com"
FALLBACK_SERVER = "http://localhost:3001"   # the 3D Tiled desktop app's tile server
ALIVE_TTL_S = 60.0                   # a server's answer (or its silence) is remembered this long
ALIVE_TIMEOUT_S = 3.0
_alive: dict = {}                    # server -> (when asked, answered)
SET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
MAX_BYTES = 10 * 1024 * 1024         # the server's own limit
_posted: dict = {}                   # (server, path, mtime, size) -> set name, this session
_stat: dict = {}                     # path -> (when looked at, key)
STAT_EVERY_S = 5.0


def is_set_name(value: str) -> bool:
    """A bare word is a set the server knows; anything else is a manifest file."""
    v = value.strip()
    return bool(SET_NAME.match(v)) and not v.lower().endswith(".json")


def _server(server: str) -> str:
    return (server or DEFAULT_SERVER).strip().rstrip("/")


def alive(server: str, timeout: float = ALIVE_TIMEOUT_S, opener=urllib.request.urlopen) -> bool:
    """Does the server answer? Any answer below 500 counts (a 404 on its root is a server that is up); a
    timeout, a refused connection or a 5xx (a proxy in front of a server that is down) does not."""
    s = _server(server)
    from .online import allowed, is_remote
    if is_remote(s) and not allowed():               # Blender's Allow Online Access is off: not asked, not kept
        return False
    now = time.monotonic()
    hit = _alive.get(s)
    if hit is not None and now - hit[0] < ALIVE_TTL_S:
        return hit[1]
    try:
        with opener(urllib.request.Request(s + "/"), timeout=timeout) as resp:
            ok = int(getattr(resp, "status", 200) or 200) < 500
    except urllib.error.HTTPError as e:
        ok = e.code < 500
    except (urllib.error.URLError, OSError, ValueError):
        ok = False
    _alive[s] = (now, ok)
    return ok


def pick_server(primary: str, fallback: str = "", probe: bool = True, opener=urllib.request.urlopen) -> str:
    """The server an aggregate entry uses: ``primary`` when it answers, else ``fallback`` when that answers, else
    ``primary`` (its error then says what is wrong). ``probe``: ask them (on Start); otherwise go by what the last
    Start found, so a streaming step never waits for a server."""
    p = _server(primary)
    f = (fallback or "").strip().rstrip("/")
    if not f or f == p:
        return p
    if not probe:
        hp, hf = _alive.get(p), _alive.get(f)
        return f if hp is not None and not hp[1] and hf is not None and hf[1] else p
    if alive(p, opener=opener):
        return p
    return f if alive(f, opener=opener) else p


def set_url(server: str, name: str, params: str = "") -> str:
    """The tileset URL of a set. ``params``: more of the server's query (``nest=geodetic&only=…``)."""
    p = params.strip().lstrip("?&")
    return f"{_server(server)}/aggregate/tileset.json?set={quote(name.strip(), safe='')}" + (f"&{p}" if p else "")


def read_manifest(path: str) -> bytes:
    """The manifest as the bytes to post; ValueError says what is wrong with it."""
    with open(path, "rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("manifest over 10 MB")
    try:
        m = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"manifest is not JSON ({e})") from None
    entries = m if isinstance(m, list) else m.get("entries") if isinstance(m, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError('manifest needs {"entries": [{"url": …, "format": …}, …]}')
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not re.match(r"https?://", str(e.get("url", ""))):
            raise ValueError(f"manifest entry {i}: needs an http(s) url")
    return json.dumps(m, ensure_ascii=False).encode("utf-8")


def post_manifest(server: str, path: str, timeout: float = 30.0, opener=urllib.request.urlopen) -> str:
    """Send a manifest file to the server: the name of its set."""
    body = read_manifest(path)
    req = urllib.request.Request(f"{_server(server)}/aggregate/set", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with opener(req, timeout=timeout) as resp:
            answer = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ValueError(f"{_server(server)} refused the manifest: {e.code} {e.read()[:200].decode('utf-8', 'replace')}") from None
    name = answer.get("set") if isinstance(answer, dict) else None
    if not name:
        raise ValueError("the server did not name the set")
    return str(name)


def split_max_km(params: str):
    """(the server's own parameters, the width limit in km or None)."""
    keep, limit = [], None
    for part in params.strip().lstrip("?&").split("&"):
        k, _, v = part.partition("=")
        if k.strip().lower() == "max_km":
            try:
                limit = float(v) if float(v) > 0.0 else None
            except ValueError:
                limit = None
        elif part.strip():
            keep.append(part.strip())
    return "&".join(keep), limit


def wide_ids(index: dict, max_km: float) -> list:
    """Ids of the datasets of an index.json wider than ``max_km`` (twice their radius), and of those whose
    size the server does not know: they could be anything, and their place is not known either."""
    def small(r) -> bool:
        return isinstance(r, (int, float)) and not isinstance(r, bool) and 0.0 < 2.0 * r <= max_km * 1000.0
    return [str(d["id"]) for d in index.get("datasets") or () if d.get("id") and not small(d.get("radius"))]


def _with_limit(server: str, name: str, params: str, post: bool, opener) -> str:
    """The set's URL, with the datasets over ``max_km`` hidden. "" until a Start has read the index."""
    rest, limit = split_max_km(params)
    if limit is None:
        return set_url(server, name, rest)
    key = (_server(server), name, rest, limit)
    if post:
        url = set_url(server, name, rest).replace("/aggregate/tileset.json?", "/aggregate/index.json?", 1)
        try:
            with opener(urllib.request.Request(url), timeout=60.0) as resp:
                index = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, ValueError, OSError) as e:
            raise ValueError(f"max_km: could not read the set's index ({e})") from None
        _hidden[key] = ",".join(wide_ids(index, limit))
    if key not in _hidden:
        return ""
    return set_url(server, name, rest + (f"&hide={_hidden[key]}" if _hidden[key] else ""))


_hidden: dict = {}                   # (server, set, parameters, max_km) -> ids to hide, this session


# ── 3dtiled's buildings ──────────────────────────────────────────────────────────────────────────────────────
BUILDINGS_PATH = "/buildings/tileset.json"


def _query_keys(query: str) -> set:
    return {part.partition("=")[0].strip().lower() for part in query.split("&")}


def _add_query(parts, add) -> str:
    """The URL of ``parts`` (urlsplit) with the ``key=value`` of ``add`` its query does not say already."""
    keys = _query_keys(parts.query)
    more = [kv for kv in add if kv.partition("=")[0] not in keys]
    if not more:
        return urlunsplit(parts)
    q = "&".join(([parts.query] if parts.query else []) + more)
    return urlunsplit(parts._replace(query=q))


def _known_server(parts, servers) -> bool:
    known = {_server(s).lower() for s in (DEFAULT_SERVER, FALLBACK_SERVER, *servers) if (s or "").strip()}
    return f"{parts.scheme}://{parts.netloc}".lower() in known


def _lean(read_metadata: bool) -> str:
    return "lean=normals" if read_metadata else "lean=1"


def buildings_url(url: str, read_metadata: bool, servers=()) -> str:
    """A 3dtiled server's buildings tileset (``<server>/buildings/tileset.json``: the Overture Maps buildings of
    the whole Earth) with the server's ``lean`` tiles asked for, by what the scene reads, compressed with meshopt:

    * *Read feature metadata* off: ``lean=1``. The tiles come without normals, feature ids or attribute table:
      16 bytes a vertex instead of 32;
    * on: ``lean=normals``. The feature ids and the table stay, the normals go;
    * ``transform=meshopt`` either way: the tiles are a third of the bytes on the wire and in the cache (148 MB
      instead of 344 over Paris), the views complete 3.7 s sooner cold, for 0.9 ms more of decoding a tile on
      the load thread.

    The server welds a lean tile's vertices (40 % fewer); without normals or a texture the tile is shaded
    flat (native_mesh._shading). Blender's main thread builds such a tile about a quarter sooner (no custom
    normals to set) and the load thread spends a third less CPU on it than on a full tile (measured:
    performance.md, "3dtiled lean buildings" and "Lean buildings shaded flat"). Any other URL comes back as it
    is. A query that says ``lean`` keeps its own (``lean=0``: the full tiles, whatever the scene reads), and one
    that says ``transform`` too (``transform=`` with nothing: uncompressed tiles). ``servers``: the 3dtiled
    servers of the preferences; the two default ones are always known."""
    u = (url or "").strip()
    try:
        parts = urlsplit(u)
    except ValueError:
        return url
    if parts.scheme not in ("http", "https") or parts.path != BUILDINGS_PATH or not _known_server(parts, servers):
        return url
    out = _add_query(parts, (_lean(read_metadata), "transform=meshopt"))
    return url if out == urlunsplit(parts) else out


AGGREGATE_PATH = "/aggregate/tileset.json"


def forward_url(url: str, read_metadata: bool, meshopt: bool = True, lean: bool = True) -> str:
    """An aggregate's tileset URL asking for the add-on's stream settings to be passed on to the members:
    ``lean`` by what the scene reads when ``lean``, as for the buildings (``lean=1``, or ``lean=normals`` with
    *Read feature metadata*), and ``transform=meshopt`` when ``meshopt``. Lean suits sets of untextured
    buildings, which then shade flat; a textured photomesh would lose the normals it carries
    (gltf-to-blender.md, "Normals and shading"). An aggregate hands out its members' URLs as they
    are, so these only reach them when the 3dtiled server adds them to the members it streams itself (its
    ``/stream`` and ``/buildings`` URLs); the producers' own tilesets never get them. A server that does not
    forward them ignores them. Parameters the entry's own already say are kept (``lean=0``). Anything but an
    http(s) ``/aggregate/tileset.json`` comes back as it is (``aggregate:<file>``, a manifest not sent yet)."""
    u = (url or "").strip()
    try:
        parts = urlsplit(u)
    except ValueError:
        return url
    if parts.scheme not in ("http", "https") or parts.path != AGGREGATE_PATH:
        return url
    asks = ((_lean(read_metadata),) if lean else ()) + (("transform=meshopt",) if meshopt else ())
    return _add_query(parts, asks) if asks else url


def tileset_url(server: str, value: str, params: str = "", post: bool = False, opener=urllib.request.urlopen) -> str:
    """What an aggregate entry streams. A manifest file is posted when ``post`` (on Start); otherwise the set
    it got the last time this session, or "" when it was never posted."""
    v = value.strip().strip('"')
    if not v:
        return ""
    if is_set_name(v):
        return _with_limit(server, v, params, post, opener)
    seen = _stat.get(v)
    if not post and seen is not None and time.monotonic() - seen[0] < STAT_EVERY_S:
        key = seen[1]                                # a NAS path is not asked at every streaming tick
    else:
        try:
            stat = os.stat(v)
        except OSError:
            if post:
                raise ValueError(f"manifest not found: {v}") from None
            return ""
        key = (_server(server), os.path.abspath(v), stat.st_mtime_ns, stat.st_size)
        _stat[v] = (time.monotonic(), key)
    if post:
        _posted[key] = post_manifest(server, v, opener=opener)
    name = _posted.get(key)
    return _with_limit(server, name, params, post, opener) if name else ""
