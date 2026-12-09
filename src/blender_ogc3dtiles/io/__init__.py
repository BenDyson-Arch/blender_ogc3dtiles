"""
io — tile fetching, unwrapping, disk cache and Blender import.

Design (mirrors what makes CesiumForBlender feel fast):
  * a small thread pool fetches content; the *worker* also unwraps
    b3dm/cmpt → GLB, trims the 8-byte container padding RealityCapture adds
    (Blender's importer rejects GLBs whose header length != file size),
    extracts RTC_CENTER / CESIUM_RTC, and writes the GLB(s) into a disk cache;
  * on a cache hit nothing is downloaded at all;
  * workers also turn GLBs into numpy payloads (``tileset.gltf_payload``); the
    main thread builds meshes from them with ``foreach_set``, or runs
    ``bpy.ops.import_scene.gltf`` on a file as the fallback, and the caller
    budgets how many tiles are built per tick;
  * imports never touch the user's selection / active object, and every tile
    is parented to one root Empty per tileset inside a "3D Tiles" collection,
    so the whole dataset can be moved, hidden or folded as one.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import time
import os
import queue
import struct
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import bpy

from ..node_writes import differs, put
from ..tokens import redact_url
from ..tileset.origin import origin_lla
from ..tileset.traversal import Tile, TileState, mat_mul, mat_translation

USER_AGENT = "blender-ogc3dtiles/0.6.11"     # keep in step with blender_manifest.toml
TIMEOUT_S = 30
COLLECTION_NAME = "3D Tiles"
TILESETS_NAME = "Tilesets"                   # 3D Tiles / Tilesets: every tileset's collection
TILESETS_MARK = "ogc3dtiles_tilesets"        # on that collection (found by the mark, not the name)
TILESET_COLL_PREFIX = "Tiles · "             # a tileset's collection (ui._coll_name)
GLOBE_COLL_NAME = "OGC3D Globe"              # 3D Tiles / OGC3D Globe: the Globe Empty (globe_nav.globe_first)
GLOBE_COLL_MARK = "ogc3dtiles_globe_collection"

# Blender's glTF importer converts glTF Y-up to Blender Z-up: (x, y, z) → (x, -z, y)
_YUP_TO_ZUP = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, -1.0, 0.0],
               [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


# ── disk cache ───────────────────────────────────────────────────────────────

def addon_pref(name: str, default=None):
    """A field of the add-on preferences (default outside Blender / unregistered)."""
    try:
        ad = bpy.context.preferences.addons.get(__package__.rpartition(".")[0])
        return getattr(ad.preferences, name, default) if ad is not None else default
    except Exception:          # noqa: BLE001
        return default


def default_cache_dir() -> str:
    """Preferences' cache folder, else %LOCALAPPDATA%/blender_ogc3dtiles/cache
    (~/.cache/... elsewhere): local, per user and shared by Blender versions."""
    custom = (addon_pref("cache_dir", "") or "").strip()
    if custom:
        return os.path.abspath(bpy.path.abspath(custom))
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "blender_ogc3dtiles", "cache")


class DiskCache:
    """Content-addressed by sha1(url). ``<key>.glb`` (+ ``<key>_N.glb`` for
    cmpt parts) and ``<key>.meta.json`` describing them."""

    def __init__(self, root: str, enabled: bool = True):
        self.root = root
        self.enabled = enabled
        if enabled:
            os.makedirs(root, exist_ok=True)

    @staticmethod
    def key(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8")).hexdigest()

    def meta_path(self, url: str) -> str:
        return os.path.join(self.root, self.key(url) + ".meta.json")

    def lookup(self, url: str) -> Optional[dict]:
        if not self.enabled:
            return None
        p = self.meta_path(url)
        if not os.path.isfile(p):
            return None
        try:
            with open(p, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            for part in meta.get("parts", []):
                if not os.path.isfile(part["path"]):
                    return None
            return meta
        except Exception:
            return None

    def store(self, url: str, parts: List[Tuple[bytes, Optional[list]]], kind: str) -> dict:
        key = self.key(url)
        out = []
        for i, (glb, rtc) in enumerate(parts):
            name = f"{key}.glb" if i == 0 else f"{key}_{i}.glb"
            path = os.path.join(self.root, name)
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(glb)
            os.replace(tmp, path)
            out.append({"path": path, "rtc": rtc})
        meta = {"url": url, "kind": kind, "parts": out}
        if self.enabled:
            tmp = self.meta_path(url) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(meta, fh)
            os.replace(tmp, self.meta_path(url))
        return meta

    def clear(self) -> int:
        n = 0
        if not os.path.isdir(self.root):
            return 0
        for name in os.listdir(self.root):
            try:
                os.unlink(os.path.join(self.root, name))
                n += 1
            except OSError:
                pass
        return n


# ── HTTP ─────────────────────────────────────────────────────────────────────

_tls = threading.local()


def _session():
    """One keep-alive ``requests.Session`` per thread (Blender bundles
    requests/urllib3): the TCP + TLS handshake is paid once per worker, not
    once per tile. Falls back to urllib when requests is unavailable."""
    sess = getattr(_tls, "session", None)
    if sess is None:
        try:
            import requests  # noqa: PLC0415
            sess = requests.Session()
            sess.headers["User-Agent"] = USER_AGENT
        except Exception:                           # noqa: BLE001
            sess = False
        _tls.session = sess
    return sess or None


class _HTTPError(Exception):
    def __init__(self, code, reason):
        super().__init__(f"HTTP {code} {reason}")
        self.code, self.reason = code, reason


def http_get(url: str, headers: Optional[dict] = None) -> bytes:
    from ..online import check
    check(url)                                       # Blender's Allow Online Access
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate", "Accept": "*/*"}
    if headers:
        h.update(headers)
    sess = _session()
    if sess is not None:
        resp = sess.get(url, headers=h, timeout=TIMEOUT_S)
        if resp.status_code >= 400:
            raise _HTTPError(resp.status_code, resp.reason)
        data = resp.content                     # requests already un-gzips
    else:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = resp.read()
    if data[:2] == b"\x1f\x8b":                # pre-gzipped files served raw
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
    return data


# ── unwrapping ───────────────────────────────────────────────────────────────

def _trim_glb(glb: bytes) -> bytes:
    """GLB header carries the real length; drop container padding after it."""
    if len(glb) >= 12 and glb[:4] == b"glTF":
        declared = struct.unpack_from("<I", glb, 8)[0]
        if 12 <= declared < len(glb):
            return glb[:declared]
    return glb


def _glb_cesium_rtc(glb: bytes) -> Optional[list]:
    """CESIUM_RTC center from the GLB's JSON chunk. Like b3dm RTC_CENTER it is
    applied in the tile frame: ECEF = T_tile · Translate(rtc) · Yup→Zup · v."""
    try:
        if glb[:4] != b"glTF" or len(glb) < 20:
            return None
        jlen = struct.unpack_from("<I", glb, 12)[0]
        doc = json.loads(glb[20:20 + jlen].decode("utf-8"))
        c = doc.get("extensions", {}).get("CESIUM_RTC", {}).get("center")
        if c and len(c) == 3:
            return [float(v) for v in c]
    except Exception:
        pass
    return None


def _b3dm_to_glb(data: bytes) -> Optional[Tuple[bytes, Optional[list]]]:
    if len(data) < 28 or data[:4] != b"b3dm":
        return None
    (_magic, _ver, _blen, ft_json, ft_bin, bt_json, bt_bin) = struct.unpack_from("<4s6I", data, 0)
    off = 28
    rtc = None
    if ft_json:
        try:
            ft = json.loads(data[off:off + ft_json].decode("utf-8"))
            c = ft.get("RTC_CENTER")
            if isinstance(c, list) and len(c) == 3:
                rtc = [float(v) for v in c]          # tile frame (Z-up), applied before glTF
        except Exception:
            pass
    off += ft_json + ft_bin + bt_json + bt_bin
    glb = _trim_glb(data[off:])
    if glb[:4] != b"glTF":
        return None
    if rtc is None:
        rtc = _glb_cesium_rtc(glb)               # CESIUM_RTC is in the tile frame too
    return glb, rtc


def unwrap_content(data: bytes, content_uri: str) -> Tuple[str, List[Tuple[bytes, Optional[list]]]]:
    """→ (kind, [(glb_bytes, rtc_tile_frame_or_None), ...]).
    kind ∈ {'glb', 'b3dm', 'cmpt', 'pnts', 'i3dm', 'json', 'unknown'}."""
    magic = data[:4]
    if magic == b"glTF":
        glb = _trim_glb(data)
        return "glb", [(glb, _glb_cesium_rtc(glb))]
    if magic == b"b3dm":
        r = _b3dm_to_glb(data)
        return "b3dm", ([r] if r else [])
    if magic == b"cmpt":
        parts = []
        n = struct.unpack_from("<I", data, 12)[0]
        off = 16
        for _ in range(n):
            if off + 12 > len(data):
                break
            inner_len = struct.unpack_from("<I", data, off + 8)[0]
            inner = data[off:off + inner_len]
            _k, ps = unwrap_content(inner, content_uri)
            parts.extend(ps)
            off += inner_len
        return "cmpt", parts
    if magic == b"pnts":
        return "pnts", []
    if magic == b"i3dm":
        return "i3dm", []
    s = data.lstrip()[:1]
    if s == b"{" or content_uri.split("?", 1)[0].lower().endswith((".json", ".gltf")):
        return "json", []
    return "unknown", []


def extract_gltf_from_tile(data: bytes, content_uri: str) -> Optional[bytes]:
    """Legacy helper: first GLB of the content, or None."""
    _kind, parts = unwrap_content(data, content_uri)
    return parts[0][0] if parts else None


# ── background fetch + unwrap ────────────────────────────────────────────────

@dataclass
class FetchResult:
    tile: Tile
    url: str
    kind: str = ""
    parts: List[dict] = field(default_factory=list)   # [{"path", "rtc"}]
    payloads: List[Optional[dict]] = field(default_factory=list)   # per part, direct mesh
    raw_json: Optional[bytes] = None                  # for tileset.json
    error: Optional[str] = None
    from_cache: bool = False


class TileDownloadManager:
    """Thread pool: fetch → unwrap → cache. Results are drained on the main
    thread with ``tick()``. Nothing here touches bpy."""

    def __init__(self, max_concurrent: int = 6, token: str = "",
                 cache: Optional[DiskCache] = None, extra_headers: Optional[dict] = None,
                 direct_mesh: bool = True):
        self.max_concurrent = max(1, int(max_concurrent))
        self.token = token
        self.direct_mesh = bool(direct_mesh)   # parse GLBs to numpy payloads on the worker
        self.cache = cache or DiskCache(default_cache_dir())
        self.extra_headers = dict(extra_headers or {})
        self._pool = ThreadPoolExecutor(max_workers=self.max_concurrent,
                                        thread_name_prefix="ogc3dtiles")
        self._results: "queue.Queue[FetchResult]" = queue.Queue()
        self._inflight: Dict[str, Tile] = {}
        self._gen = 0
        self._lock = threading.Lock()
        self.stats = {"hits": 0, "downloads": 0, "bytes": 0, "errors": 0}

    # ------------------------------------------------------------------
    @property
    def inflight(self) -> int:
        return len(self._inflight)

    def _headers(self) -> dict:
        h = dict(self.extra_headers)
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def enqueue(self, tile: Tile) -> bool:
        if not tile.content_uri or tile.state != TileState.UNLOADED:
            return False
        if tile.content_uri in self._inflight or len(self._inflight) >= self.max_concurrent:
            return False
        tile.state = TileState.LOADING
        self._inflight[tile.content_uri] = tile
        gen = self._gen
        self._pool.submit(self._work, tile, tile.content_uri, gen)
        return True

    def _work(self, tile: Tile, url: str, gen: int) -> None:
        res = FetchResult(tile=tile, url=url)
        try:
            is_json = url.split("?", 1)[0].lower().endswith(".json")
            meta = None if is_json else self.cache.lookup(url)
            if meta is not None:
                res.kind, res.parts, res.from_cache = meta["kind"], meta["parts"], True
                with self._lock:
                    self.stats["hits"] += 1
            else:
                data = http_get(url, self._headers())
                with self._lock:
                    self.stats["downloads"] += 1
                    self.stats["bytes"] += len(data)
                kind, parts = unwrap_content(data, url)
                res.kind = kind
                if kind == "json":
                    res.raw_json = data
                elif parts:
                    meta = self.cache.store(url, parts, kind)
                    res.parts = meta["parts"]
                else:
                    res.error = f"unsupported or empty content ({kind})"
            if self.direct_mesh and res.parts and not res.error:
                from ..tileset.gltf_payload import glb_to_payload  # noqa: PLC0415
                for part in res.parts:
                    try:
                        with open(part["path"], "rb") as fh:
                            res.payloads.append(glb_to_payload(fh.read()))
                    except Exception as exc:        # noqa: BLE001
                        print(f"[3DTiles] GLB parse failed ({url}): {exc!r}")
                        res.payloads.append(None)
        except (urllib.error.HTTPError, _HTTPError) as e:
            res.error = f"HTTP {e.code} {e.reason}"
        except Exception as e:                      # noqa: BLE001
            res.error = f"{type(e).__name__}: {e}"
        if res.error:
            with self._lock:
                self.stats["errors"] += 1
        if gen == self._gen:
            self._results.put(res)

    def tick(self) -> List[FetchResult]:
        out = []
        while True:
            try:
                r = self._results.get_nowait()
            except queue.Empty:
                break
            self._inflight.pop(r.url, None)
            out.append(r)
        return out

    def cancel_all(self) -> None:
        self._gen += 1
        self._inflight.clear()
        while True:
            try:
                self._results.get_nowait()
            except queue.Empty:
                break

    def shutdown(self) -> None:
        self.cancel_all()
        self._pool.shutdown(wait=False, cancel_futures=True)


# ── Blender import ───────────────────────────────────────────────────────────

def ensure_collection(scene: bpy.types.Scene, sub: Optional[str] = None) -> bpy.types.Collection:
    """``3D Tiles`` collection, or the tileset collection ``3D Tiles / Tilesets / <sub>``.

    The Outliner layout: ``3D Tiles`` holds two collections, ``OGC3D Globe`` (the Globe Empty, see
    globe_nav.globe_first) then ``Tilesets`` (one collection per tileset, each with its root Empty), so the
    Globe reads as the tilesets' parent. A file from before, with the tileset collections straight under
    ``3D Tiles``, is put in this layout the first time a tileset collection is asked for (every Start)."""
    coll = bpy.data.collections.get(COLLECTION_NAME)
    if coll is None:
        coll = bpy.data.collections.new(COLLECTION_NAME)
    if scene.collection.children.get(coll.name) is None:
        scene.collection.children.link(coll)
    if not sub:
        return coll
    group = tilesets_collection(coll)
    child = bpy.data.collections.get(sub)
    if child is None:
        child = bpy.data.collections.new(sub)
    if group.children.get(child.name) is None:
        if coll.children.get(child.name) is not None:
            _move_collections(coll, group, [child])  # not reached after tilesets_collection; kept for safety
        else:
            group.children.link(child)
    return child


def tilesets_collection(top) -> bpy.types.Collection:
    """``3D Tiles / Tilesets``, made when missing, second after the Globe's collection. Tileset collections
    found straight under ``3D Tiles`` (a file from before) are moved into it, their ticks and eyes kept. It is
    found by its mark, not its name: a collection of the user's can be called Tilesets too."""
    group = next((c for c in top.children if c.get(TILESETS_MARK)), None)
    if group is None:
        group = bpy.data.collections.new(TILESETS_NAME)
        group[TILESETS_MARK] = True
        top.children.link(group)
    loose = [c for c in top.children if c is not group and _is_tileset_collection(c)]
    if loose:
        _move_collections(top, group, loose)
    order_collections(top)
    return group


def _is_tileset_collection(c) -> bool:
    """A tileset's collection: it holds a tileset root Empty, or is still named as the add-on names them."""
    if c.get(TILESETS_MARK) or _is_globe_collection(c):
        return False
    return c.name.startswith(TILESET_COLL_PREFIX) or any(o.get("ogc3dtiles_root") for o in c.objects)


def _is_globe_collection(c) -> bool:
    return bool(c.get(GLOBE_COLL_MARK)) or c.name == GLOBE_COLL_NAME


_LAYER_FLAGS = ("exclude", "hide_viewport", "holdout", "indirect_only")


def _layer_states(names) -> list:
    """(layer collection flags) of the named collections, in every view layer of every scene."""
    out = []
    for sc in bpy.data.scenes:
        for vl in sc.view_layers:
            stack = [vl.layer_collection]
            while stack:
                lc = stack.pop()
                if lc.collection.name in names:
                    out.append((sc.name, vl.name, lc.collection.name, tuple(getattr(lc, f) for f in _LAYER_FLAGS)))
                stack.extend(lc.children)
    return out


def _restore_layer_states(states) -> None:
    for sc_name, vl_name, name, flags in states:
        sc = bpy.data.scenes.get(sc_name)
        vl = sc.view_layers.get(vl_name) if sc is not None else None
        if vl is None:
            continue
        stack = [vl.layer_collection]
        while stack:
            lc = stack.pop()
            if lc.collection.name == name:
                for f, v in zip(_LAYER_FLAGS, flags):
                    if getattr(lc, f) != v:          # exclude first: the others cannot be read back under it
                        setattr(lc, f, v)
                break
            stack.extend(lc.children)


def _move_collections(src, dst, colls) -> None:
    """Move child collections of ``src`` under ``dst``. Blender 5.3 keeps a moved collection's tick and eye
    when both links change before the view layers are synchronised; they are written back all the same (the
    datasets' collections under a tileset's too), so the move does not depend on that."""
    names = set()
    for c in colls:
        names.add(c.name)
        names.update(k.name for k in c.children_recursive)
    states = _layer_states(names)
    for c in colls:
        if dst.children.get(c.name) is None:
            dst.children.link(c)
        if src.children.get(c.name) is not None:
            src.children.unlink(c)
    _restore_layer_states(states)


def order_collections(top) -> None:
    """``OGC3D Globe`` first and ``Tilesets`` second among the child collections of ``3D Tiles``. Children are
    listed in the order they were linked: when these two are not at the front, every child is unlinked and
    linked again in order, in one go, which keeps ticks and eyes (checked on Blender 5.3; written back anyway).
    Does nothing once in place."""
    kids = list(top.children)
    globe = next((c for c in kids if _is_globe_collection(c)), None)
    group = next((c for c in kids if c.get(TILESETS_MARK)), None)
    want = [c for c in (globe, group) if c is not None]
    want += [c for c in kids if c not in want]
    if kids == want:
        return
    names = set()
    for c in kids:
        names.add(c.name)
        names.update(k.name for k in c.children_recursive)
    states = _layer_states(names)
    for c in kids:
        top.children.unlink(c)
    for c in want:
        top.children.link(c)
    _restore_layer_states(states)


def ensure_root_empty(scene: bpy.types.Scene, name: str,
                      sub: Optional[str] = None) -> bpy.types.Object:
    """One Empty per tileset: move/rotate/scale it to transform the dataset."""
    coll = ensure_collection(scene, sub)
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "EMPTY":
        obj = bpy.data.objects.new(name, None)
        obj.empty_display_type = "PLAIN_AXES"
        obj.empty_display_size = 10.0
        obj["ogc3dtiles_root"] = True
        # every tileset root rides one Globe Empty (a Child Of constraint), made with the first root and left at
        # the identity unless Globe Navigation moves it: moving it moves every tileset
        from .. import globe_nav
        globe_nav.globe(create_in=scene)
        globe_nav.adopt_root(obj, fresh=True)
    else:                                            # a file from before: its root parented to the Globe
        from .. import globe_nav
        if obj.parent is not None and obj.parent.name == globe_nav.GLOBE:
            globe_nav.adopt_root(obj, fresh=False)
        g = globe_nav.globe()
        if g is not None:                            # a file from before: the Globe's collection first
            globe_nav.globe_first(scene, g)
    if coll.objects.get(obj.name) is None:
        coll.objects.link(obj)
    return obj


class _SelectionGuard:
    """Blender's glTF importer deselects everything and activates what it
    imported; restore the user's selection afterwards."""

    def __enter__(self):
        vl = bpy.context.view_layer
        self.active = vl.objects.active
        self.selected = [o for o in vl.objects if o.select_get()]
        return self

    def __exit__(self, *exc):
        vl = bpy.context.view_layer
        try:
            for o in vl.objects:
                if o.select_get():
                    o.select_set(False)
            for o in self.selected:
                try:
                    o.select_set(True)
                except RuntimeError:
                    pass
            if self.active is not None and self.active.name in vl.objects:
                vl.objects.active = self.active
        except Exception:
            pass
        return False


def tile_world_matrix(tile_transform, rtc, enu_from_ecef):
    """Matrix for a tile's holder Empty (parented under the tileset root):
    ENU_from_ECEF · T_tile · Translate(rtc).  The importer already applied
    the glTF Y-up → Z-up conversion to the objects."""
    m = tile_transform
    if rtc:
        m = mat_mul(m, mat_translation(rtc))
    return mat_mul(enu_from_ecef, m)


def import_glb_file(path: str, key: str, scene: bpy.types.Scene, root: bpy.types.Object,
                    matrix_rows, hidden: bool = True,
                    coll: Optional[bpy.types.Collection] = None) -> Optional[Tuple[str, List[str]]]:
    """Import one GLB from disk under ``root`` into ``coll`` (defaults to the
    root's collection). Returns (holder_name, data names)."""
    from mathutils import Matrix

    if coll is None:
        coll = root.users_collection[0] if root.users_collection else ensure_collection(scene)
    before_o = set(bpy.data.objects.keys())
    before_m = set(bpy.data.meshes.keys())
    before_ma = set(bpy.data.materials.keys())
    before_i = set(bpy.data.images.keys())
    with _SelectionGuard():
        # The importer derives its log level from bpy.app.debug_value (0 → INFO,
        # three console lines per tile); raise it to WARNING while we import.
        old_dbg = bpy.app.debug_value
        if old_dbg == 0:
            bpy.app.debug_value = 1
        try:
            result = bpy.ops.import_scene.gltf(filepath=path, import_pack_images=True,
                                               merge_vertices=False)
        except Exception as e:                      # noqa: BLE001
            print(f"[3DTiles] glTF import failed for {key}: {e}")
            return None
        finally:
            bpy.app.debug_value = old_dbg
        if "FINISHED" not in result:
            return None
        new_objs = [bpy.data.objects[n] for n in bpy.data.objects.keys() if n not in before_o]
        if not new_objs:
            return None
        holder = bpy.data.objects.new(_short_name(key), None)
        holder.empty_display_size = 0.1
        holder["tile_url"] = redact_url(key)     # saved in the .blend: no key or token
        coll.objects.link(holder)
        holder.parent = root
        holder.matrix_parent_inverse = Matrix.Identity(4)
        holder.matrix_world = root.matrix_world @ Matrix(matrix_rows)
        for obj in new_objs:
            for c in list(obj.users_collection):
                if c is not coll:
                    c.objects.unlink(obj)
            if coll.objects.get(obj.name) is None:
                coll.objects.link(obj)
            if obj.parent is None:
                local = obj.matrix_world.copy()
                obj.parent = holder
                obj.matrix_parent_inverse = Matrix.Identity(4)
                obj.matrix_basis = local
            obj.hide_viewport = hidden
            obj.hide_render = hidden
            obj.select_set(False)
        holder.hide_viewport = hidden
        holder.hide_render = hidden
    new_mats = sorted(set(bpy.data.materials.keys()) - before_ma)
    if getattr(scene.ogc3dtiles, "auto_relight", False):
        from ..materials import apply_relight
        for n in new_mats:
            apply_relight(bpy.data.materials.get(n))
    _new_tile_hooks(scene, new_objs, [bpy.data.materials.get(n) for n in new_mats])
    from .. import xray
    xray.new_tiles(scene, new_objs)
    data_names = (sorted(set(bpy.data.meshes.keys()) - before_m)
                  + new_mats
                  + sorted(set(bpy.data.images.keys()) - before_i))
    return holder.name, data_names


# ── Direct mesh construction (cesium-native payloads) ────────────────────────

TEXTURE_FILE_AGE = 0.1     # s: a texture file this old has been scanned by the antivirus (native_mesh)


def _image_from_payload(ip: dict, key: str):
    """bpy Image from packed file bytes (the glTF importer's recipe). Its ``source`` and ``alpha_mode`` writes
    each walk every material of the file (Blender 5.3: 0.5 and 0.3 ms with 3,000 tile materials, more with
    their real nodes), so ``alpha_mode`` is written only for a PNG: a JPEG has no alpha, and the TIFFs made
    from decoded pixels are opaque."""
    name = f"{ip.get('name') or 'tex'}_{abs(hash(key)) % 10_000_000}"[:60]
    data = ip["data"]
    path = ip.get("path")
    img = None
    if path and time.monotonic() - ip.get("written", 0.0) > TEXTURE_FILE_AGE:
        try:                                    # written by the load thread (native_mesh._write_textures)
            img = bpy.data.images.load(path, check_existing=False)    # named after the file
            img.pack(data=data, data_len=len(data))
        except Exception:                       # noqa: BLE001
            img = None
        from ..tileset.native_mesh import texture_done
        texture_done(path)
    if img is None:
        img = bpy.data.images.new(name, 8, 8)
        img.pack(data=data, data_len=len(data))
        img.source = "FILE"
    if ip.get("ext") not in ("jpg", "tif"):
        img.alpha_mode = "CHANNEL_PACKED"
    return img


def _node_of_type(nt, type_):
    """First node of a type (the active one for outputs). Never by name: with Preferences > Interface >
    Translation > New Data on, Blender names a new material's nodes in the UI language."""
    nodes = [n for n in nt.nodes if n.type == type_]
    return next((n for n in nodes if getattr(n, "is_active_output", False)), nodes[0] if nodes else None)


# ── tile material templates ──────────────────────────────────────────────────
# Building a tile's material and dressing it (clip mix, color group, blend mix) is a dozen node and link
# calls from Python, 6 ms a tile; a copy of a finished one is 0.2 ms. The first textured tile of a tileset is
# built the long way and a copy of its material is kept; the next ones start from that copy and only take
# their own image. The hooks still run on them and find their nodes in place.
MAT_TEMPLATES: dict = {}             # key -> name of the template material
TEMPLATE_KEY = "ogc3d_template_key"  # on a tile material: the key it can be a template for
TEMPLATE_MARK = "ogc3d_template"     # on a template only: its key
TILE_TEX = "OGC3D Tile Texture"
EXTRA_MAPS = ("normal", "mr", "emissive")
MAP_NODE = {"normal": "OGC3D Tile Map Normal", "mr": "OGC3D Tile Map MR", "emissive": "OGC3D Tile Map Emission"}
NORMAL_MAP = "OGC3D Tile Normal Map"         # the Normal Map node (Strength: the glTF normal scale)
MR_ROUGH, MR_METAL = "OGC3D Tile Roughness Factor", "OGC3D Tile Metallic Factor"
EMIT_FACTOR = "OGC3D Tile Emission Factor"
_toggles = {"t": 0.0, "sig": None}
# settings no material depends on: an F12 switches Stream for to the camera while it waits for its tiles, which
# started a new template, emptied the pool and had every tile unloaded since deleted instead of given back
_NOT_MATERIAL = {"rna_type", "view_source", "is_streaming", "idle_batches"}


def _toggle_sig(scene):
    """Every checkbox and mode of the panel, as one value: what the hooks decide from. Read at most 4 times
    a second."""
    import time
    now = time.monotonic()
    if _toggles["sig"] is None or now - _toggles["t"] > 0.25:
        props = scene.ogc3dtiles
        out = []
        for pg in [props, *props.tilesets]:
            for p in pg.bl_rna.properties:
                # the sidebar's fold toggles (show_*) change no material: opening a section kept new tiles
                # off their template until the next one was made
                if p.type in ("BOOLEAN", "ENUM") and p.identifier not in _NOT_MATERIAL \
                        and not p.identifier.startswith("show_"):
                    try:
                        v = getattr(pg, p.identifier)
                    except Exception:               # noqa: BLE001
                        continue
                    out.append(tuple(sorted(v)) if isinstance(v, (set, frozenset)) else
                               (tuple(v) if hasattr(v, "__len__") and not isinstance(v, str) else v))
        from .. import blend
        out.append((blend.enabled(), bool(addon_pref("material_templates", True))))
        sig = hash(tuple(out))
        if _toggles["sig"] is not None and sig != _toggles["sig"]:
            pool_clear()                             # made for the settings of before
        _toggles.update(t=now, sig=sig)
    return _toggles["sig"]


PLAIN = "|plain"                     # ends the template key of a material without a texture (terrain, plain colour)
SLOTS_PROP = "ogc_overlay_slots"     # on a tileset's root: its raster overlays, "uid:order,uid:order" (ui)


def template_key(scene, root, mp: dict, img, payload: dict):
    """The key of the template a mesh tile can start from, or None: points and splats have keys of their own
    (point_template_key), voxels and texel tiles are built the long way. ``img``: the tile's image, True for
    "it has one", or None for a material without a texture (its base colour is written on each copy). The
    key also holds the tileset's raster overlays: their nodes are in the template (overlays, "overlay
    slots"), and whether the mesh has vertex colours, which the material then multiplies in.
    Tiles with features or metadata have the same material as the others of their tileset (the metadata
    nodes are put on every material when colouring by metadata is on, and the display modes are in the
    toggle signature): they share its templates."""
    props = scene.ogc3dtiles
    if root is None or not addon_pref("material_templates", True):
        return None
    if any(payload.get(k) for k in ("points", "voxel", "splats", "texels")):
        return None
    if not _hooks_known(props):
        return None
    cols = payload.get("colors")
    maps = "".join(k[0] for k in EXTRA_MAPS if mp.get(k) is not None)     # the texture set: n, m, e
    vcol = "v" if cols is not None and len(cols) == len(payload.get("verts", ())) else ""   # a node of its own
    if img is None and (mp.get("image") is not None or maps):
        return None                                  # a texture that could not be read, or maps without one
    plane = "P" if root.get("ogc_image_plane") else ""     # image_plane.PLANE_PROP: its alpha in the material
    return (f"{root.name}|{_toggle_sig(scene)}|{int(bool(mp.get('double_sided', True)))}{int(bool(mp.get('unlit')))}"
            f"|{maps}{vcol}{plane}|{root.get(SLOTS_PROP, '') or ''}{PLAIN if img is None else ''}")


def _hooks_known(props) -> bool:
    """The display modes whose hooks leave a finished material alone, so that a copy of one (a template, a
    pool object's) needs nothing more: all of them but the voxel projection. Read metadata, colouring by
    metadata, X-ray, Shadeless and Shared shader nodes each look for their node or their mark first and write
    only what differs (X-ray wrote a node value and the render method at every call until it was checked)."""
    return getattr(props, "voxel_display", "") != "PROJECT"


def point_template_key(scene, root, payload: dict, point_source: bool):
    """The template key of a point tile coloured by its own vertex colours, or None. Built the long way, its
    material took 0.8 ms and the clip hook 0.45 ms more (Blender 5.3); a copy of a finished one, 0.1 ms."""
    if root is None or not addon_pref("material_templates", True) or not payload.get("points"):
        return None
    if payload.get("colors") is None and not payload.get("vertex_columns"):
        return None                                  # nothing to colour it by: it gets no material
    if payload.get("overlay_uvs") or any(payload.get(k) for k in ("voxel", "texels")):
        return None                                  # (points under a raster overlay get its nodes one by one)
    if not _hooks_known(scene.ogc3dtiles):
        return None
    # splat tiles have a template of their own: their material was built node by node for every tile (1.1 ms,
    # and 1.1 ms more in the hooks that dress it)
    return f"points|{'splats|' if payload.get('splats') else ''}{root.name}|{_toggle_sig(scene)}|"


def _set_map_values(nt, mp: dict, maps) -> None:
    """A tile's own maps and factors, on a material built for its texture set (or copied from its template).
    ``maps``: the images by kind, or None to leave the nodes' images (a pool object's own, whose bytes were
    swapped). A factor is written only when it differs: a node write goes through every material of the file."""
    if maps is not None:
        for kind, node_name in MAP_NODE.items():
            n = nt.nodes.get(node_name)
            if n is not None:
                n.image = maps.get(kind)
    n = nt.nodes.get(NORMAL_MAP)
    if n is not None:
        v = float(mp.get("normal_scale", 1.0))
        if abs(n.inputs["Strength"].default_value - v) > 1e-6:
            n.inputs["Strength"].default_value = v
    for node_name, k in ((MR_ROUGH, "roughness"), (MR_METAL, "metallic")):
        n = nt.nodes.get(node_name)
        if n is not None:
            v = float(mp.get(k, 1.0))
            if abs(n.inputs[1].default_value - v) > 1e-6:
                n.inputs[1].default_value = v
    n = nt.nodes.get(EMIT_FACTOR)
    if n is not None:                                # Mix (colour): inputs 6 and 7 are A and B
        v = (*(float(x) for x in mp.get("emissive_factor", (1.0, 1.0, 1.0))), 1.0)
        if any(abs(a - b) > 1e-6 for a, b in zip(n.inputs[7].default_value, v)):
            n.inputs[7].default_value = v


def _material_from_template(tkey: str, img, name: str, mp=None, maps=None):
    tmpl = bpy.data.materials.get(MAT_TEMPLATES.get(tkey, ""))
    if tmpl is None or tmpl.get(TEMPLATE_MARK) != tkey or tmpl.node_tree is None:
        MAT_TEMPLATES.pop(tkey, None)
        return None
    mat = tmpl.copy()
    tex = mat.node_tree.nodes.get(TILE_TEX) if mat.node_tree is not None else None
    if tex is None and not (tkey.startswith("points|") or tkey.endswith(PLAIN)):
        bpy.data.materials.remove(mat)
        MAT_TEMPLATES.pop(tkey, None)
        return None
    mat.name = name
    del mat[TEMPLATE_MARK]
    if tex is not None:
        tex.image = img
    elif tkey.endswith(PLAIN):
        _plain_color(mat, mp or {})
    _own_overlay_images(mat)                         # a copy shares nothing with the template
    if maps or (mp and any(mp.get(k) is not None for k in EXTRA_MAPS)):
        _set_map_values(mat.node_tree, mp or {}, maps or {})
    return mat


def _plain_color(mat, mp: dict) -> bool:
    """The base colour of a material without a texture, on a copy of its template: under the overlays when the
    tileset has some (their Base colour node), else on the shader. Written only when it differs."""
    col = tuple(float(v) for v in mp.get("base_color", (0.8, 0.8, 0.8, 1.0)))
    nt = mat.node_tree
    from ..overlays import NODE_TAG
    base = nt.nodes.get(NODE_TAG + " Base")
    bsdf = _node_of_type(nt, "BSDF_PRINCIPLED")
    changed = False
    for sock in ([base.outputs[0]] if base is not None else []) + \
            ([bsdf.inputs["Base Color"]] if bsdf is not None and not bsdf.inputs["Base Color"].links else []):
        if tuple(round(v, 5) for v in sock.default_value) != tuple(round(v, 5) for v in col):
            sock.default_value = col
            changed = True
    return changed


OVERLAY_OWN = "ogc3d_overlay_own"    # on an image: a material's own overlay image, rasters are written into it
_overlay_seed = []


def overlay_blank() -> bytes:
    """One transparent pixel: an overlay slot without a raster shows the colour below."""
    import numpy as np
    from ..tileset.native_mesh import rgba_tiff
    if not _overlay_seed:
        _overlay_seed.append(bytes(rgba_tiff(1, 1, np.zeros((1, 1, 4), np.uint8))))
    return _overlay_seed[0]


def overlay_image():
    """A material's own image for one of its tileset's raster overlays (see overlays, "overlay slots")."""
    blank = overlay_blank()
    seed = bpy.data.images.get(_overlay_seed[1]) if len(_overlay_seed) > 1 else None
    if seed is None or seed.packed_file is None or seed.source != "FILE":
        seed = bpy.data.images.new("tile overlay", 8, 8, alpha=True)
        seed.pack(data=blank, data_len=len(blank))
        seed.source = "FILE"
        seed.alpha_mode = "STRAIGHT"
        seed[OVERLAY_OWN] = 1
        del _overlay_seed[1:]
        _overlay_seed.append(seed.name)
    return seed.copy()


def _overlay_nodes(mat) -> list:
    """The Image Texture nodes of a material's overlay slots."""
    from ..overlays import NODE_TAG
    if mat is None or mat.node_tree is None:
        return []
    return [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.name.startswith(NODE_TAG)
            and n.name.endswith(" Tex")]


def _own_overlay_images(mat) -> list:
    """Give each overlay slot of a material copied from a template an image of its own. Their names."""
    out = []
    for n in _overlay_nodes(mat):
        if n.image is None or not n.image.get(OVERLAY_OWN) or n.image.users > 1:
            n.image = overlay_image()
        out.append(n.image.name)
    return out


def own_overlay_names(mats) -> list:
    """The names of the own overlay images of these materials: a tile's data, deleted with it."""
    return [n.image.name for m in mats for n in _overlay_nodes(m) if n.image is not None and n.image.get(OVERLAY_OWN)]


def keep_templates(mats) -> None:
    """A tile was just built and dressed, overlays not on it yet: keep a copy of each of its materials that
    can be a template and has none."""
    for m in mats:
        tkey = m.get(TEMPLATE_KEY) if m is not None else None
        if not tkey or tkey in MAT_TEMPLATES or m.node_tree is None:
            continue
        tex = m.node_tree.nodes.get(TILE_TEX)
        if tex is None and not (tkey.startswith("points|") or tkey.endswith(PLAIN)):
            continue
        if len(MAT_TEMPLATES) >= 24:                 # settings changed many times: start again
            clear_templates()
        tmpl = m.copy()
        # named as the pool's materials: a copy of it is then "tile material.001" at once. Renaming each copy
        # took 0.2 ms with 3,000 materials in the file (Blender puts a renamed datablock back in its sorted list)
        tmpl.name = POOL_MATERIAL
        tmpl[TEMPLATE_MARK] = tkey
        if tex is not None:
            tmpl.node_tree.nodes[TILE_TEX].image = None
        for n in _overlay_nodes(tmpl):               # the tile's own overlay images stay the tile's
            n.image = None
        for node_name in MAP_NODE.values():
            n = tmpl.node_tree.nodes.get(node_name)
            if n is not None:
                n.image = None
        MAT_TEMPLATES[tkey] = tmpl.name


def clear_templates() -> None:
    pool_clear()                                     # copies of these templates, waiting for a tile
    doomed = [m for m in (bpy.data.materials.get(n) for n in MAT_TEMPLATES.values())
              if m is not None and m.get(TEMPLATE_MARK) and not m.users]
    MAT_TEMPLATES.clear()
    _toggles["sig"] = None
    seeds = [bpy.data.images.get(n) for n in _placeholder[1:] if n]
    del _placeholder[1:]
    doomed += [seed for seed in seeds if seed is not None and not seed.users]    # the images the pool's are copies of
    if doomed:
        bpy.data.batch_remove(doomed)


def _material_from_payload(mp: dict, img, key: str, tkey=None, maps=None, vcol=False):
    name = f"{mp.get('name') or 'mat'}_{abs(hash(key)) % 10_000_000}"[:60]
    maps = maps or {}
    if tkey:
        mat = _material_from_template(tkey, img, name, mp, maps)
        if mat is not None:
            return mat
    mat = bpy.data.materials.new(name)
    if tkey:
        mat[TEMPLATE_KEY] = tkey
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True       # Blender 4.x; always on in 5.x, gone in 6.0
    mat.use_backface_culling = not mp.get("double_sided", True)
    nt = mat.node_tree
    bsdf = _node_of_type(nt, "BSDF_PRINCIPLED")
    out = _node_of_type(nt, "OUTPUT_MATERIAL")
    if bsdf is None or out is None:
        return mat
    # photogrammetry: lighting is baked, keep the surface matte
    for name, val in (("Roughness", 1.0), ("Specular IOR Level", 0.0), ("Metallic", 0.0)):
        if name in bsdf.inputs:
            bsdf.inputs[name].default_value = val
    bc = mp.get("base_color", (0.8, 0.8, 0.8, 1.0))
    if img is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.name = TILE_TEX
        tex.image = img
        tex.location = (-400, 300)
        nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        if mp.get("unlit"):
            nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])
            bsdf.inputs["Emission Strength"].default_value = 1.0
    else:
        bsdf.inputs["Base Color"].default_value = bc
    if vcol:
        _wire_mesh_colors(nt, bsdf, bc)
    if maps:
        _wire_extra_maps(nt, bsdf, mp, maps)
    return mat


MESH_COL_NODE = "OGC3D Vertex Colour"


def _wire_mesh_colors(nt, bsdf, bc) -> None:
    """A mesh's COLOR_0 times its base colour or texture, as glTF says (scans with ambient occlusion baked into
    grey vertex colours and no texture, some CAD exports)."""
    link = bsdf.inputs["Base Color"].links
    src = link[0].from_socket if link else None
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "Col"
    attr.attribute_type = "GEOMETRY"
    attr.location = (-700, 0)
    mix = nt.nodes.new("ShaderNodeMix")
    mix.name = mix.label = MESH_COL_NODE
    mix.data_type = "RGBA"
    mix.blend_type = "MULTIPLY"
    mix.inputs["Factor"].default_value = 1.0
    mix.location = (-250, 200)
    if src is not None:
        nt.links.new(src, mix.inputs[6])
    else:
        mix.inputs[6].default_value = bc
    nt.links.new(attr.outputs["Color"], mix.inputs[7])
    nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])


def _wire_extra_maps(nt, bsdf, mp: dict, maps: dict) -> None:
    """Normal, metallic-roughness and emissive maps of a glTF material (models; scans are albedo only).
    Named nodes, so that a copy of the material (its template) takes another tile's maps and factors."""
    def tex(kind, y):
        n = nt.nodes.new("ShaderNodeTexImage")
        n.name = n.label = MAP_NODE[kind]
        n.location = (-700, y)
        return n
    if "normal" in maps:
        t = tex("normal", -150)
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.name = nm.label = NORMAL_MAP
        nm.location = (-400, -150)
        nt.links.new(t.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    if "mr" in maps:                                 # glTF: roughness in G, metallic in B, times the factors
        t = tex("mr", -450)
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        sep.location = (-450, -450)
        nt.links.new(t.outputs["Color"], sep.inputs["Color"])
        for node_name, out, inp, y in ((MR_ROUGH, "Green", "Roughness", -400), (MR_METAL, "Blue", "Metallic", -520)):
            mul = nt.nodes.new("ShaderNodeMath")
            mul.operation = "MULTIPLY"
            mul.name = mul.label = node_name
            mul.location = (-250, y)
            nt.links.new(sep.outputs[out], mul.inputs[0])
            nt.links.new(mul.outputs[0], bsdf.inputs[inp])
        if "Specular IOR Level" in bsdf.inputs:      # a real material: not the matte of a scan
            bsdf.inputs["Specular IOR Level"].default_value = 0.5
    if "emissive" in maps:
        t = tex("emissive", -750)
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.name = mix.label = EMIT_FACTOR
        mix.inputs["Factor"].default_value = 1.0
        mix.location = (-400, -750)
        nt.links.new(t.outputs["Color"], mix.inputs[6])
        nt.links.new(mix.outputs[2], bsdf.inputs["Emission Color"])
        bsdf.inputs["Emission Strength"].default_value = 1.0
    _set_map_values(nt, mp, maps)


def _wire_point_colors(mat):
    """Point clouds: vertex colours as the surface colour, shaded by the scene's lights like any other
    surface. Attribute node (not Color Attribute)
    so it also resolves on the point cloud produced by the Mesh→Points
    modifier; a second lookup of type Instancer reads the same attribute from
    the instance domain for disc splats (points instanced, not realised).
    The two are added: whichever domain exists carries the colour."""
    nt = mat.node_tree
    bsdf = _node_of_type(nt, "BSDF_PRINCIPLED")
    if bsdf is None:
        return
    if any(n.type == "ATTRIBUTE" and n.attribute_name == "Col" for n in nt.nodes):
        return                                      # wired already: a copy of a point template
    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "Col"
    attr.attribute_type = "GEOMETRY"
    attr.location = (-600, 0)
    nt.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
    _ensure_instancer_color(mat)
    set_point_lit(mat)


def set_point_lit(mat, lit: bool = True) -> bool:
    """Point colours as a surface colour that the scene's lights shade (lit), or as light (unlit, kept only
    to read files of older versions, which wired them to Emission). Points have no normals of their own:
    each one is shaded as the small sphere, tetrahedron or disc it is drawn as. A material the Shadeless setting
    changed is left to it."""
    if mat is not None and mat.get("ogc3d_shadeless"):
        return False
    nt = mat.node_tree if mat and getattr(mat, "use_nodes", True) else None
    bsdf = _node_of_type(nt, "BSDF_PRINCIPLED") if nt is not None else None
    if bsdf is None:
        return False
    em, base = bsdf.inputs["Emission Color"], bsdf.inputs["Base Color"]
    link = next((l for sock in (em, base) for l in sock.links
                 if l.from_node.type in ("ATTRIBUTE", "MIX")), None)
    if link is None:
        return False
    src, want = link.from_socket, (base if lit else em)
    if link.to_socket != want:
        nt.links.remove(link)
        nt.links.new(src, want)
    if lit:                     # only what differs: this runs on every point material at each file load
        for name, val in (("Emission Strength", 0.0), ("Roughness", 1.0), ("Specular IOR Level", 0.0)):
            sock = bsdf.inputs.get(name)
            if sock is not None and sock.default_value != val:
                sock.default_value = val
    else:
        base.default_value = (0.0, 0.0, 0.0, 1.0)
        bsdf.inputs["Emission Strength"].default_value = 1.0
    return True


def _ensure_instancer_color(mat) -> bool:
    """Add the Instancer-domain colour lookup to a point material built by an
    older version (needed by disc splats)."""
    nt = mat.node_tree if mat and getattr(mat, "use_nodes", True) else None
    if nt is None:
        return False
    if any(n.type == "ATTRIBUTE" and n.attribute_type == "INSTANCER" for n in nt.nodes):
        return False
    bsdf = _node_of_type(nt, "BSDF_PRINCIPLED")
    geo = next((n for n in nt.nodes if n.type == "ATTRIBUTE" and n.attribute_name == "Col"), None)
    if bsdf is None or geo is None:
        return False
    inst = nt.nodes.new("ShaderNodeAttribute")
    inst.attribute_name = "Col"
    inst.attribute_type = "INSTANCER"
    inst.location = (-600, -200)
    add = nt.nodes.new("ShaderNodeMix")
    add.data_type = "RGBA"
    add.blend_type = "ADD"
    add.inputs["Factor"].default_value = 1.0
    add.location = (-350, -100)
    nt.links.new(geo.outputs["Color"], add.inputs[6])
    nt.links.new(inst.outputs["Color"], add.inputs[7])
    nt.links.new(add.outputs[2], bsdf.inputs["Emission Color"])
    return True


FEATURES_PROP = "ogc3d_features"     # per-tile lookup: {"columns": [...], "rows": [[...], ...]}
TILE_META_PROP = "ogc3d_tile_metadata"  # tile, group and content metadata of tileset.json


def _set_feature_attributes(me, feature_ids, table, columns, per_row=None):
    """The ``columns`` of a tile's table as point attributes, readable from
    shaders and Geometry Nodes. ``per_row``: the columns' values per row, from the load thread."""
    from ..tileset import feature_meta
    for name, values in feature_meta.vertex_attributes(feature_ids, table, columns, per_row=per_row).items():
        attr = me.attributes.get(name)
        if attr is None:
            kind = "INT" if values.dtype.kind == "i" else "FLOAT"
            attr = me.attributes.new(name, kind, "POINT")
        attr.data.foreach_set("value", c_buf(values))


def _add_feature_attributes(me, features, scene):
    if not features:
        return
    import numpy as np
    from ..materials import metadata_columns
    from ..tileset.feature_meta import FEATURE_ID_ATTR
    me.attributes.new(FEATURE_ID_ATTR, "INT", "POINT").data.foreach_set(
        "value", c_buf(np.asarray(features["feature_id"], dtype=np.int32)))
    _set_feature_attributes(me, features["feature_id"], features["table"],
                            metadata_columns(scene.ogc3dtiles), features.get("per_row"))


_texels = {}      # material name -> what its tile's textures hold


def _set_texel_image(mat, texel, column):
    """The column as a per-pixel image in the material, sampled by the tile's UVs.
    Gray: a shader turns color into a number by luminance."""
    import numpy as np
    from ..materials import TEXEL_NODE
    from ..tileset.feature_meta import texel_values
    grid = texel_values(texel, column) if column else None
    node = mat.node_tree.nodes.get(TEXEL_NODE)
    if node is None:
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.name = node.label = TEXEL_NODE
        node.interpolation = "Closest"
        node.extension = "EXTEND"
    old = node.image
    if grid is None:
        node.image = None
    else:
        height, width = grid.shape
        img = bpy.data.images.new(f"{TEXEL_NODE} {mat.name}"[:60], width, height, alpha=False, float_buffer=True)
        img.colorspace_settings.name = "Non-Color"
        rgba = np.ones((height, width, 4), np.float32)
        rgba[..., :3] = grid[::-1, :, None]    # the first row is the image's top
        img.pixels.foreach_set(rgba.ravel())
        img.update()                          # packed when the file is saved (pack_generated): not per tile
        node.image = img
    if old is not None:
        bpy.data.images.remove(old)
    return node


def _add_texels(me, payload, scene):
    from ..materials import META_NODE
    props = scene.ogc3dtiles
    for slot, texel in (payload.get("texels") or {}).items():
        if slot < len(me.materials) and me.materials[slot] is not None:
            mat = me.materials[slot]
            _texels[mat.name] = texel
            _set_texel_image(mat, texel, props.meta_column)
            group = mat.node_tree.nodes.get(META_NODE)
            if group is not None:
                mat.node_tree.links.new(mat.node_tree.nodes["OGC3D Metadata Texel"].outputs["Color"], group.inputs["Texel"])


TILE_INFO_PROP = "ogc3d_tile_info"       # per-tile {"tile level": 3.0, ...}, as JSON


def _set_tile_attributes(obj, columns) -> None:
    """One value for the whole tile, as a point attribute like the other columns."""
    import numpy as np
    from ..tileset.feature_meta import attribute_name
    values = json.loads(obj[TILE_INFO_PROP])
    me = obj.data
    for column in columns:
        name = attribute_name(column)
        if column in values and name not in me.attributes:
            n = len(me.attributes.new(name, "FLOAT", "POINT").data)
            me.attributes[name].data.foreach_set("value", np.full(n, values[column], np.float32))


def set_tile_info(holder_name: str, values: dict, scene) -> None:
    """Level and geometric error of a tile just built, on its mesh objects."""
    holder = tile_object(holder_name)
    if holder is None or not values:
        return
    from ..materials import ERROR_PROP, LEVEL_PROP, new_tile_values
    from ..tileset.feature_meta import TILE_ERROR, TILE_LEVEL
    level, error = values.get(TILE_LEVEL, 0.0), values.get(TILE_ERROR, 0.0)
    for obj in tile_family(holder):
        if obj.type in {"MESH", "POINTCLOUD"} and obj.data is not None:
            obj[LEVEL_PROP], obj[ERROR_PROP] = level, error      # Color tiles by > Tile reads these
    new_tile_values(scene, level, error)


def refresh_feature_attributes(scene):
    """Give the tiles already loaded the columns now in use."""
    import numpy as np
    for name in [n for n in _texels if n not in bpy.data.materials]:
        del _texels[name]
    for name, texel in _texels.items():
        _set_texel_image(bpy.data.materials[name], texel, scene.ogc3dtiles.meta_column)
    from ..materials import metadata_columns
    from ..tileset.feature_meta import FEATURE_ID_ATTR, attribute_name
    columns = metadata_columns(scene.ogc3dtiles)
    for o in bpy.data.objects:
        if o.type == "MESH" and TILE_INFO_PROP in o:
            _set_tile_attributes(o, columns)
        if FEATURES_PROP not in o or o.type != "MESH":
            continue
        me = feature_mesh(o)
        if me is None:
            continue
        missing = [c for c in columns if attribute_name(c) not in me.attributes]
        ids_attr = me.attributes.get(FEATURE_ID_ATTR)
        if not missing or ids_attr is None:
            continue
        ids = np.zeros(len(me.vertices), np.intc)
        ids_attr.data.foreach_get("value", ids)
        _set_feature_attributes(me, ids, json.loads(o[FEATURES_PROP]), missing)


def _voxel_colors_on(scene):
    """A voxel tile has no color of its own: its values show once, the user can
    turn them off after that."""
    if scene.get("ogc3d_voxel_colors"):
        return
    scene["ogc3d_voxel_colors"] = True
    props = scene.ogc3dtiles
    props["read_metadata"] = True
    props["meta_color"] = True


def _tileset_metadata_import():
    from ..tileset.feature_meta import TILESET_METADATA
    return TILESET_METADATA


def build_voxel_lookup(payload: dict, key: str, scene: bpy.types.Scene,
                       root: bpy.types.Object, matrix_rows, hidden: bool = True,
                       coll: Optional[bpy.types.Collection] = None) -> Optional[Tuple[str, List[str]]]:
    """A voxel tile that colors other tilesets: an Empty, its grid goes in the lookup.
    Blocks for what a lookup can't hold: regions."""
    from mathutils import Matrix

    from .. import voxel_lookup
    from ..materials import sync_metadata
    if payload.get("voxel_grid") is None or payload.get("voxel_matrix") is None:
        return build_tile_from_payload(payload, key, scene, root, matrix_rows, hidden, coll)
    if coll is None:
        coll = root.users_collection[0] if root.users_collection else ensure_collection(scene)
    _voxel_colors_on(scene)
    sync_metadata(scene)
    voxel_lookup.add_tile(payload, key, matrix_rows, scene)
    obj = bpy.data.objects.new(_short_name(key), None)
    obj["tile_url"] = redact_url(key)        # saved in the .blend: no key or token
    coll.objects.link(obj)
    obj.parent = root
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.hide_viewport = hidden
    obj.hide_render = hidden
    return obj.name, []


def build_voxel_volume(payload: dict, key: str, scene: bpy.types.Scene,
                       root: bpy.types.Object, matrix_rows, hidden: bool = True,
                       coll: Optional[bpy.types.Collection] = None) -> Optional[Tuple[str, List[str]]]:
    """One OpenVDB Volume for a box voxel tile; blocks when that isn't possible
    (no openvdb module, or a region). Grids are written here: their colors follow
    the panel's column through ``meta_<column>``."""
    import tempfile

    import numpy as np
    from mathutils import Matrix

    from ..materials import sync_metadata, voxel_volume_material
    from ..tileset import voxels
    to_ecef = voxels.volume_matrix(payload)
    try:
        import openvdb
    except ImportError:
        openvdb = None
    if to_ecef is None or openvdb is None:
        return build_tile_from_payload(payload, key, scene, root, matrix_rows, hidden, coll)

    grid = payload["voxel_grid"]
    if coll is None:
        coll = root.users_collection[0] if root.users_collection else ensure_collection(scene)
    _voxel_colors_on(scene)
    sync_metadata(scene)
    world = np.asarray(matrix_rows, np.float64) @ to_ecef
    # 1 means an optical depth per cell, whatever the tile's level
    cell = np.linalg.norm(to_ecef[:3, :3], axis=0)
    density = grid["mask"].astype(np.float32) / float(np.cbrt(cell.prod()))
    arrays = {"density": density, **grid["grids"]}
    grids = []
    for name, values in arrays.items():
        g = openvdb.FloatGrid()
        g.copyFromArray(np.ascontiguousarray(values))
        g.name = name
        grids.append(g)
    if grid["colors"] is not None:
        g = openvdb.Vec3SGrid()
        g.copyFromArray(np.ascontiguousarray(grid["colors"]))
        g.name = "color"
        grids.append(g)
    folder = bpy.app.tempdir or tempfile.gettempdir()
    path = os.path.join(folder, f"ogc3d_voxel_{abs(hash(key)):x}.vdb")
    openvdb.write(path, grids=grids)

    if bpy.app.version < (5, 1, 0):
        # 4.5's EEVEE draws nothing past its volumetric range, 100 m by default (5.0 not tested)
        scene.eevee.volumetric_end = max(scene.eevee.volumetric_end, 100000.0)
    vol = bpy.data.volumes.new(_short_name(key))
    vol.filepath = path
    vol.materials.append(voxel_volume_material(scene))
    obj = bpy.data.objects.new(_short_name(key), vol)
    obj["tile_url"] = redact_url(key)        # saved in the .blend: no key or token
    coll.objects.link(obj)
    obj.parent = root
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_world = root.matrix_world @ Matrix(world.tolist())
    obj.hide_viewport = hidden
    obj.hide_render = hidden
    obj.select_set(False)
    return obj.name, [vol.name]


def _set_vertex_normals(me, normals, unit: bool = False) -> None:
    """The tile's own normals, one per vertex. ``normals_split_custom_set_from_vertices`` converts them to a
    normal per face corner in a space of its own, 17 ms for a 12,000 triangle tile and 46 % of all the time
    spent building tiles on a walk through tilesets with normals. Since Blender 4.5 a ``custom_normal``
    vector attribute on the vertices is read as it is: no conversion, the same shading."""
    import numpy as np
    arr = np.ascontiguousarray(normals, dtype=np.float32).reshape(-1, 3)
    if bpy.app.version >= (4, 5, 0):
        try:
            if not unit:                        # the load thread normally did it (native_mesh._unit_normals)
                length = np.linalg.norm(arr, axis=1, keepdims=True)
                arr = np.where(length > 1e-8, arr / np.maximum(length, 1e-8), np.float32((0.0, 0.0, 1.0)))
            attr = me.attributes.new("custom_normal", "FLOAT_VECTOR", "POINT")
            attr.data.foreach_set("vector", np.ascontiguousarray(arr, dtype=np.float32).ravel())
            return
        except Exception:                       # noqa: BLE001
            pass
    try:
        me.normals_split_custom_set_from_vertices(arr)
    except Exception:                           # noqa: BLE001
        pass


def c_buf(values):
    """An array as Blender's ``foreach_set`` / ``foreach_get`` take it without a copy: contiguous, and 32-bit
    integers typed as C ``int``. On Windows numpy's int32 reports itself as a C ``long`` (buffer format ``l``),
    which Blender does not recognise: it then reads the array one element at a time. A 20,000 triangle tile's
    corner indices took 2.5 ms that way, 0.008 ms typed as ``int`` (Blender 5.3). For signed attributes; a
    property declared unsigned in RNA (``loop_start``, ``edges.vertices``...) wants ``np.uintc`` (format ``I``)."""
    import numpy as np
    a = np.ascontiguousarray(values)
    if a.dtype.kind in "iu" and a.dtype.itemsize == 4 and a.dtype.char != "i":
        a = a.astype(np.int32, copy=False).view(np.intc)
    return a


def _fill(me, attribute: str, field: str, values, slow) -> None:
    """Write an array into a mesh attribute by its name. ``vertices.foreach_set("co")`` and its kin go through a
    setter per element; the attribute takes the buffer as it is (a 33,000 triangle tile: 9 ms instead of 19.5,
    the same mesh). ``slow``: the old call, for a Blender that names the attribute otherwise."""
    try:
        me.attributes[attribute].data.foreach_set(field, c_buf(values))
    except Exception:                           # noqa: BLE001
        slow()


# ── tile pool ────────────────────────────────────────────────────────────────
# After a streaming step, Blender updates its dependency graph. Any new object, new material on a mesh, or new
# image in a material makes it build the relations of the whole scene again: 91 ms with 1,000 tiles shown
# (Blender 5.3, in a window), whatever the number of tiles the step added. Writing a new mesh and new image
# bytes into datablocks that are already there costs 28 ms. So a plain textured mesh tile (one material from a
# template, one image) takes a pool object: an empty mesh, a copy of the template with an image of its own,
# linked, parented and hidden by the eye, made a batch at a time (one rebuild for the batch). A tile
# cesium-native unloads gives its object back, when nothing changed its material or added a modifier since it
# was built; else it is deleted as before. Pool objects carry POOL_PROP and no ``tile_url``: nothing that
# looks for tiles sees them. Stop, Clear, and any change of a checkbox or a mode of the panel delete them.
#   The idea of reusing datablocks instead of making new ones for each tile is Ben Dyson's: his fork pools tile
# meshes (https://github.com/BenDyson-Arch/blender_ogc3dtiles/tree/experimental, issue 6 on jo-chemla's
# repository), and so is parking tiles hidden for a while and recycling the unloaded ones into the pool instead of
# deleting them ("tiles hidden, parked and recycled", his comment of 27 November 2026 there). The pool here is
# built differently (whole objects with their materials, images and modifiers, the eye, parking with
# hide_viewport in steps that rebuild anyway).
POOL_PROP = "ogc3d_pool"            # on a pool object waiting for a tile
POOL_KEY = "ogc3d_pool_key"         # on a tile built from one: its pool key (its materials' template keys)
POOL_SIG = "ogc3d_pool_sig"         # ... and _pool_signature() once built
POOL_NAME = "tile"                  # pool objects ("tile 12", a new number each time one waits) and meshes ...
POOL_MATERIAL = "tile material"     # ... their materials and images: remove_tiles looks a name up in each kind
POOL_IMAGE = "tile image"           # of data, so no two kinds share a name
POOL_MAX = 2048                     # objects waiting per key, parked ones included: more are deleted
POOL_READY = 192                    # ... of which in the depsgraph, hidden by the eye (about 14 us per update
#                                     each); the others are parked with hide_viewport (pool_park), out of it
POOL_MATERIALS = 16                 # a tile with more materials than this is built the long way (4 until the
#                                     sets were counted: photomeshes cut in large tiles have up to 12)
POOL_BATCH = [16]                   # made at once when a build finds none (the streaming step sets it)
POOL_STATS = {"made": 0, "taken": 0, "recycled": 0, "deleted": 0, "parked": 0, "unparked": 0}
FAST = {"pool": None, "eye": None}  # None: the Tile pool preference; True / False: forced (measurements)
_POOL: dict = {}                    # pool key -> names of the objects waiting
_RESERVE: dict = {}                 # pool key -> names of the parked ones (hide_viewport: a rebuild to take one)
_pool_count = [0]


def _pool_name() -> str:
    """A name no object had before. A tile from the pool keeps it: renaming an object makes Blender put it
    back in its sorted list of objects (0.22 ms with 2,500 objects, a quarter of a pooled tile's build), so it
    is named once per tile, when it goes back to wait, and after every ``t_...`` tile name: at the list's end,
    where Blender looks first. A new name each time: whatever remembers a tile by its name finds nothing once
    the tile is gone, as when it was deleted."""
    _pool_count[0] += 1
    return f"{POOL_NAME} {_pool_count[0]}"
_placeholder = []


def _fast(what: str) -> bool:
    forced = FAST.get(what)
    return bool(addon_pref("tile_pool", True)) if forced is None else bool(forced)


def _pool_ok(scene, root) -> bool:
    """Tiles of this tileset can come from the pool. With Shared geometry nodes on they still do: the pool
    objects are made with its modifier, first in their stack as apply_tile_geometry puts it (the option is in
    the toggle signature, so in the pool key), and it is switched off while the eye hides them (_mods_shown)."""
    return True


# A pool object carries the modifiers its tiles would get: Points on a point tile, the tileset's clip group on
# a tile of a tileset that is clipped (on points always, on meshes with "cut the geometry"). Adding a modifier
# to an object, like making the object, has Blender build its relations again; a pool object's are there from
# the batch it was made in. Such a tile is hidden by the eye like a mesh without modifiers.
#   An object hidden by the eye stays evaluated. Measured with 300 point tiles of 27,000 points (Blender 5.3,
# in a window, medians of 7, two runs): a value of the Points group written, 31 and 37 ms of update with all of
# them shown, 29 and 35 ms with half hidden by the eye, 17 ms with the modifiers of that half switched off
# (``show_viewport``: no rebuild, 4 ms for 10 tiles); showing 10 tiles again, 2.3 ms with their modifiers left
# on, 5.7 and 6.7 ms switched back on (they are evaluated then). So a hidden point tile's modifiers are
# switched off while the Points group follows the view (POINT_MODS_FOLLOW), and left on otherwise: showing it
# again is then free. The clip group of a mesh tile is left on: it is evaluated again only when a clip volume
# moves. (``hide_viewport`` on 10 of these tiles: 20 to 25 ms of update, 45 to 61 ms with 600 tiles.)
POOL_MODS = ("Points", "OGC3D Clip", "Splats")       # the second is clip_nodes.GN_MOD
SHARED_MOD = "OGC3D Geometry"                        # TILE_GEOMETRY_MOD, below: Shared geometry nodes, the user's graph
POINT_KEY = "points|"                                # how a point tile's template key starts
SPLAT_KEY = "points|splats|"                         # ... and a splat tile's: its pool objects carry Splats
POINT_MODS_FOLLOW = [True]                           # points_follow_view() of the scene (the streaming step, and
#                                                      sync_point_mods when a point setting changes)


def points_follow_view(props) -> bool:
    """The Points groups are written while the view moves: sizes clamped in pixels (Attenuated, the default)
    or set in pixels (Screen pixels), discs that face the eye. Every tile that uses them is evaluated again."""
    return (getattr(props, "point_radius_mode", "ADAPTIVE") in ("ADAPTIVE", "SCREEN")
            or getattr(props, "point_display", "POINTS") == "DISCS")


def sync_point_mods(scene=None) -> int:
    """A point setting changed: the pool's point tiles that the eye hides get their modifiers off or on for it."""
    try:
        scene = scene or bpy.context.scene
        follow = POINT_MODS_FOLLOW[0] = points_follow_view(scene.ogc3dtiles)
    except AttributeError:
        return 0
    n = 0
    layers = _layers()
    for o in bpy.data.objects:
        if o.type != "MESH" or o.hide_viewport or not (POOL_KEY in o or POOL_PROP in o) or not len(o.modifiers):
            continue
        for vl in layers:
            try:
                if o.hide_get(view_layer=vl):
                    _mods_shown(o, not follow)
                    n += 1
                    break
            except RuntimeError:                     # not in that view layer
                pass
    return n


def _untextured(tkey: str) -> bool:
    """A template key whose material has no texture of the tile's own: points, plain colours."""
    return tkey.startswith(POINT_KEY) or tkey.endswith(PLAIN)


def _pool_mods_ok(o, points: bool) -> bool:
    """A pool object's modifiers are the pool's: Geometry Nodes ones of POOL_MODS, each with its group; a
    point tile has Points or Splats, a mesh neither."""
    seen = False
    for m in o.modifiers:
        if (m.name not in POOL_MODS and m.name != SHARED_MOD) or m.type != "NODES" or m.node_group is None:
            return False
        seen = seen or m.name in (POOL_MODS[0], POOL_MODS[2])
    return seen == points


def eye_ok(o) -> bool:
    """This object is hidden by the eye, not with hide_viewport: a mesh without modifiers, or one from the
    pool, whose modifiers are the pool's own."""
    return o.type == "MESH" and (not len(o.modifiers) or POOL_KEY in o or POOL_PROP in o)


def _mods_shown(o, shown: bool, shared=None) -> None:
    """A point tile from the pool: its modifiers (the pool's own, not one the user added) off while the eye
    hides it. ``shared``: the Shared geometry nodes modifier of any pool tile, off while the eye hides it
    whatever the point settings: its graph is the user's, and may be heavy or follow the frame (the height
    reveal demo); None leaves it as it is."""
    mods = o.modifiers
    if shared is not None:
        g = mods.get(SHARED_MOD)
        if g is not None and g.show_viewport != shared:
            g.show_viewport = shared
    if mods.get(POOL_MODS[0]) is None:
        return
    for m in mods:
        if m.name in POOL_MODS and m.show_viewport != shown:
            m.show_viewport = shown


def _placeholder_bytes() -> bytes:
    """The image of a pool object that has no tile: one pixel."""
    if not _placeholder:
        import numpy as np
        from ..tileset.native_mesh import rgba_tiff
        _placeholder.append(bytes(rgba_tiff(1, 1, np.full((1, 1, 4), 255, np.uint8))))
    return _placeholder[0]


def _pool_image(data: bool = False):
    """A pool object's own image, holding one pixel until a tile's bytes replace it: a copy of a first one.
    Made from bytes, each would need its ``source`` written, which walks every material of the file; loaded
    from a file, each took 0.6 ms (Windows opens the file anew). ``data``: for a normal or metallic-roughness
    map, read as numbers (Non-Color): the copies of a second seed, so that no copy needs its colour space set."""
    i = 2 if data else 1
    seed = bpy.data.images.get(_placeholder[i]) if len(_placeholder) > i and _placeholder[i] else None
    if seed is None or seed.packed_file is None or seed.source != "FILE":
        blank = _placeholder_bytes()
        seed = bpy.data.images.new(POOL_IMAGE, 8, 8)
        seed.pack(data=blank, data_len=len(blank))
        seed.source = "FILE"
        if data:
            seed.colorspace_settings.name = "Non-Color"
        while len(_placeholder) <= i:
            _placeholder.append("")
        _placeholder[i] = seed.name
    return seed.copy()


def _has_maps(tkey: str) -> bool:
    """A template key of a material with a normal, metallic-roughness or emissive map (template_key: the
    field before the last holds their letters, and "v" for vertex colours)."""
    parts = tkey.rsplit("|", 2)
    return len(parts) == 3 and any(c in parts[1] for c in "nme")


def _pool_maps(mat) -> dict:
    """The images of a material's extra maps, by kind: the pool object's own, as its texture."""
    out = {}
    nodes = mat.node_tree.nodes
    for kind, node_name in MAP_NODE.items():
        n = nodes.get(node_name)
        if n is not None:
            out[kind] = n.image
    return out


def _pool_parts(o, root=None):
    """(mesh, [(material, image), ...]) of a pool object or of a tile built from one, or None when it is not
    as the pool made it: each material with its texture node and an image, no modifier but the pool's own
    (POOL_MODS), under its root."""
    try:
        if o is None or o.type != "MESH" or (root is not None and o.parent != root):
            return None
        me = o.data
        if me is None or not len(me.materials):
            return None
        out = []
        points = False
        for mat in me.materials:
            tex = mat.node_tree.nodes.get(TILE_TEX) if mat is not None and mat.node_tree is not None else None
            if tex is None and mat is not None and mat.node_tree is not None:
                tkey = str(mat.get(TEMPLATE_KEY, ""))
                if _untextured(tkey):
                    points = points or tkey.startswith(POINT_KEY)
                    out.append((mat, None))          # no texture: only its colour, or its points', is the tile's
                    continue
            if tex is None or tex.image is None or tex.image.packed_file is None:
                return None
            if _has_maps(str(mat.get(TEMPLATE_KEY, ""))) and any(
                    im is None or im.packed_file is None for im in _pool_maps(mat).values()):
                return None
            out.append((mat, tex.image))
        if len(o.modifiers) or points:
            if not _pool_mods_ok(o, points):
                return None
        return me, out
    except (AttributeError, ReferenceError):
        return None


def _pool_signature(o, mats) -> str:
    """What the tile hooks and the tools may add to a tile after it is built: nodes, links, modifiers."""
    return ";".join(f"{len(m.node_tree.nodes)},{len(m.node_tree.links)},{int(m.use_backface_culling)}"
                    for m in mats) + "|" + ",".join(getattr(m, "name", str(m)) for m in o.modifiers)


POOL_LAPS = None                    # a dict: seconds spent in each step of _pool_make (measurements)


def _pool_make(pkey: str, root, coll, n: int, inverse=None, top=None) -> int:
    """n more pool objects for a pool key, the template keys of a tile's materials joined by newlines (one
    relations rebuild for all of them). ``inverse``: their parent inverse, when ``root`` is a dataset's Empty;
    ``top``: the tileset's root then (its clip configuration)."""
    tmpls = []
    tkeys = _pool_templates(pkey)
    for tkey in tkeys:
        tmpl = bpy.data.materials.get(MAT_TEMPLATES.get(tkey, ""))
        if tmpl is None or tmpl.get(TEMPLATE_MARK) != tkey or tmpl.node_tree is None \
                or (tmpl.node_tree.nodes.get(TILE_TEX) is None and not _untextured(tkey)):
            return 0
        tmpls.append(tmpl)
    points = pkey.startswith(POINT_KEY)
    splats = pkey.startswith(SPLAT_KEY) and splats_supported()
    from ..clip_nodes import _cfg, apply_to_tile
    cfg = _cfg(root if top is None else top)
    xray_points = None
    try:
        shared = ensure_tile_geometry_group() if bpy.context.scene.ogc3dtiles.tile_geometry else None
    except AttributeError:
        shared = None
    if points:
        try:
            display = bpy.context.scene.ogc3dtiles.point_display
        except AttributeError:
            display = "POINTS"
        try:
            if splats and bpy.context.scene.ogc3dtiles.xray:
                from .. import xray
                xray_points = xray.points_group()
        except AttributeError:
            pass
    laps = POOL_LAPS
    pc = time.perf_counter
    made = []
    for _ in range(n):
        t0 = pc()
        me = bpy.data.meshes.new(POOL_NAME + " mesh")
        imgs = [_pool_image() if tmpl.node_tree.nodes.get(TILE_TEX) is not None else None for tmpl in tmpls]
        t1 = pc()
        mats = []
        for tmpl in tmpls:
            mat = tmpl.copy()                        # "tile material.001": the template has the name
            del mat[TEMPLATE_MARK]
            mats.append(mat)
        t2 = pc()
        for mat, img, tkey in zip(mats, imgs, tkeys):
            if img is not None:
                mat.node_tree.nodes[TILE_TEX].image = img
            if _has_maps(tkey):                      # an image of its own per map, as for the texture
                for kind, node_name in MAP_NODE.items():
                    node = mat.node_tree.nodes.get(node_name)
                    if node is not None:
                        node.image = _pool_image(kind != "emissive")
            _own_overlay_images(mat)
        t3 = pc()
        for mat in mats:
            me.materials.append(mat)
        t4 = pc()
        o = bpy.data.objects.new(_pool_name(), me)
        o[POOL_PROP] = 1
        coll.objects.link(o)
        o.parent = root                              # Blender resets the parent inverse itself when it sets a parent
        if inverse is not None:
            o.matrix_parent_inverse = inverse
        if shared is not None:                       # Shared geometry nodes: first in the stack
            o.modifiers.new(SHARED_MOD, "NODES").node_group = shared
        if splats:                                   # its modifiers, as a tile built the long way gets them
            _add_splats_modifier(o)
            if xray_points is not None:              # X-ray shows splat tiles as points: the group it would swap in
                o.modifiers[POOL_MODS[2]].node_group = xray_points
        elif points:
            _add_points_modifier(o, 0.05, display)
        if cfg and (points or cfg.get("geometry")):
            apply_to_tile(o, cfg)
        made.append(o)
        if laps is not None:
            t5 = pc()
            for k, v in (("mesh, images", t1 - t0), ("material copies", t2 - t1), ("images into the materials", t3 - t2),
                         ("materials onto the mesh", t4 - t3), ("object, link, parent", t5 - t4)):
                laps[k] = laps.get(k, 0.0) + v
    t0 = pc()
    layers = _layers()
    for o in made:                                   # after the links; Disable in Renders: when a tile is in it
        _set_hidden(o, True, layers, render=False)
    if laps is not None:
        laps["hide"] = laps.get("hide", 0.0) + pc() - t0
        laps["objects"] = laps.get("objects", 0) + len(made)
    for o in made:
        _OBJECTS[o.name] = o
    _POOL.setdefault(pkey, []).extend(o.name for o in made)
    POOL_STATS["made"] += len(made)
    REBUILD_DUE[0] = True
    return len(made)


def _pool_take(pkey: str, root, coll, inverse=None, top=None):
    """A pool object for this pool key (a batch of them is made when none waits), or None. Its parts
    (_pool_parts) are left in ``_taken`` for the build, which read them a second time (0.03 ms per tile)."""
    for attempt in (0, 1):
        names = _POOL.get(pkey) or []
        while names:
            o = tile_object(names.pop())
            parts = _pool_parts(o, root) if o is not None and POOL_PROP in o else None
            if parts is not None:
                POOL_STATS["taken"] += 1
                _taken[:] = (o, parts)
                return o
            if o is not None and POOL_PROP in o:     # not as the pool made it (Unpack Resources, a new root)
                _POOL.setdefault(POOL_REJECTED, []).append(o.name)
                pool_clear_key(POOL_REJECTED)
        n = max(1, int(POOL_BATCH[0]))
        if inverse is not None:
            n = min(n, POOL_UNDER_BATCH)             # per dataset: small batches
        if attempt or not (_pool_unpark(pkey, n) or _pool_make(pkey, root, coll, n, inverse, top)):
            return None
    return None


_taken: list = []                   # the pool object _pool_take last gave, and its parts


def _pool_unpark(pkey: str, n: int) -> int:
    """Up to n parked pool objects back among the ones that wait in the depsgraph: one relations rebuild for
    all of them, as for a batch of new ones, and nothing to make (1.5 ms each)."""
    names = _RESERVE.get(pkey) or []
    back = []
    while names and len(back) < n:
        o = tile_object(names.pop())
        if o is None or POOL_PROP not in o:
            continue
        if o.hide_viewport:
            o.hide_viewport = False
        back.append(o.name)
    if back:
        _POOL.setdefault(pkey, []).extend(back)
        POOL_STATS["unparked"] += len(back)
        REBUILD_DUE[0] = True
    return len(back)


def pool_park() -> int:
    """The pool objects that wait beyond POOL_READY per key leave the depsgraph (hide_viewport), the oldest
    first. Each write makes Blender rebuild its relations: called in a step that rebuilds them anyway."""
    n = 0
    for pkey, names in _POOL.items():
        extra = len(names) - (POOL_UNDER_READY if POOL_UNDER in pkey else POOL_READY)
        if extra <= 0 or pkey == POOL_REJECTED:
            continue
        reserve = _RESERVE.setdefault(pkey, [])
        for name in names[:extra]:
            o = tile_object(name)
            if o is not None and POOL_PROP in o:
                if not o.hide_viewport:
                    o.hide_viewport = True
                reserve.append(name)
                n += 1
        del names[:extra]
    if n:
        POOL_STATS["parked"] += n
        REBUILD_DUE[0] = True
    return n


IMAGE_TAG = False       # tag the image after its bytes are swapped: not needed, the tile's mesh is written in the same
#                         step and Blender reads the image again when it draws it (checked on a screenshot); the tag
#                         cost 0.3 ms per tile at the next draw


def _swap_image(img, ip: dict) -> None:
    """A pool image takes a tile's texture: new packed bytes in the same datablock. No material is touched,
    so no node tree is walked and the depsgraph keeps its relations; Blender reads the bytes at the next draw."""
    data = ip["data"]
    img.pack(data=data, data_len=len(data))
    img.buffers_free()
    if ip.get("ext") not in ("jpg", "tif") and img.alpha_mode != "CHANNEL_PACKED":
        img.alpha_mode = "CHANNEL_PACKED"
    if IMAGE_TAG:
        img.update_tag()
    path = ip.get("path")
    if path:                                         # the file the load thread wrote for images.load: not needed
        from ..tileset.native_mesh import texture_done
        texture_done(path)


def pool_recycle(records, scene) -> list:
    """Tiles that go (``records``: (holder name, data names) as for remove_tiles): the ones built from the pool
    and still as built go back to it, emptied and hidden. Returns the records left to delete."""
    if not records or not _fast("pool"):
        return list(records)
    sig_now = f"|{_toggle_sig(scene)}|"
    blank = _placeholder_bytes()
    left, layers = [], None
    for holder, data in records:
        o = tile_object(holder)
        key = o.get(POOL_KEY) if o is not None else None
        parts = _pool_parts(o) if key else None
        names = _POOL.setdefault(key, []) if parts is not None else None
        if parts is None or len(names) + len(_RESERVE.get(key, ())) >= POOL_MAX or o.parent is None \
                or parts[0].users != 1 or any(m.users != 1 or (i is not None and i.users != 1) for m, i in parts[1]) \
                or any(k not in MAT_TEMPLATES or sig_now not in k for k in _pool_templates(key)) \
                or o.get(POOL_SIG) != _pool_signature(o, [m for m, _i in parts[1]]):
            left.append((holder, data))
            POOL_STATS["deleted"] += 1
            continue
        me = parts[0]
        me.clear_geometry()
        for k in list(me.keys()):
            del me[k]
        for mat, img in parts[1]:
            if img is not None:
                img.pack(data=blank, data_len=len(blank))    # the tile's texture leaves the memory, and the GPU
                img.buffers_free()
                if _has_maps(str(mat.get(TEMPLATE_KEY, ""))):
                    for im in _pool_maps(mat).values():      # ... and its maps
                        im.pack(data=blank, data_len=len(blank))
                        im.buffers_free()
            for n in _overlay_nodes(mat):            # and its rasters
                if n.image is not None and n.image.get(OVERLAY_OWN) and n.image.get("ogc_raster"):
                    clear = overlay_blank()
                    n.image.pack(data=clear, data_len=len(clear))
                    n.image.buffers_free()
                    n.image["ogc_raster"] = ""
        for k in list(o.keys()):
            del o[k]
        o[POOL_PROP] = 1
        _render_pending.pop(o.name, None)
        _OBJECTS.pop(o.name, None)
        o.name = _pool_name()
        _OBJECTS[o.name] = o
        if layers is None:
            layers = _layers()
        _set_hidden(o, True, layers, render=False)
        (_RESERVE.setdefault(key, []) if o.hide_viewport else names).append(o.name)   # a parked tile stays parked
        POOL_STATS["recycled"] += 1
    return left


POOL_REJECTED = "(rejected)"       # not a template key: those hold "|"
POOL_UNDER = "\t"                  # in a pool key: after it, the name of the Empty its objects are under


POOL_UNDER_BATCH = 8                # a tileset of tilesets has a pool per dataset: with batches of 32 an aggregate
POOL_UNDER_READY = 24               # of 30 datasets kept 660 objects waiting for 870 tiles, and Blender's update
#                                     took 85 ms instead of 35 (medians): few are made at once, few wait unparked


def _pool_templates(pkey: str) -> list:
    """The template keys of a pool key, one per material."""
    return pkey.split(POOL_UNDER, 1)[0].split("\n")


def pool_clear_key(pkey: str) -> int:
    """pool_clear for the objects of one pool key only."""
    mine = _POOL.get(pkey) or []
    keep = {k: v for k, v in _POOL.items() if k != pkey}
    parked = dict(_RESERVE)
    _POOL.clear()
    _RESERVE.clear()
    _POOL[pkey] = mine
    try:
        return pool_clear()
    finally:
        _POOL.update(keep)
        _RESERVE.update(parked)


def pool_clear(everything: bool = False) -> int:
    """Delete the pool objects that wait for a tile. ``everything``: also the ones a file saved while streaming
    brought back, which no list knows."""
    objs = bpy.data.objects
    found = [objs.get(n) for store in (_POOL, _RESERVE) for names in store.values() for n in names]
    _POOL.clear()
    _RESERVE.clear()
    if everything:
        found += [o for o in objs if POOL_PROP in o]
    ids, seen, gone = [], set(), []
    for o in found:
        if o is None or POOL_PROP not in o or o.as_pointer() in seen:
            continue
        seen.add(o.as_pointer())
        ids.append(o)
        gone.append(o.name)
        me = o.data if o.type == "MESH" else None
        if me is not None and me.users == 1:
            ids.append(me)
            for mat in me.materials:
                if mat is None or mat.users != 1:
                    continue
                ids.append(mat)
                tex = mat.node_tree.nodes.get(TILE_TEX) if mat.node_tree is not None else None
                if tex is not None and tex.image is not None and tex.image.users == 1:
                    ids.append(tex.image)
                ids.extend(n.image for n in _overlay_nodes(mat)
                           if n.image is not None and n.image.get(OVERLAY_OWN) and n.image.users == 1)
    if ids:
        for name in gone:
            _render_pending.pop(name, None)
        bpy.data.batch_remove(ids)
        REBUILD_DUE[0] = True
    return len(seen)


BUILD_PROFILE = None        # a list: each tile built appends its sizes and the time of each step (measurements)


class _Laps:
    """Times the steps of one tile build into BUILD_PROFILE: lap(name) closes the step that name ends."""
    __slots__ = ("t", "rec")

    def __init__(self, rec):
        self.rec = rec
        self.t = time.perf_counter()

    def __call__(self, name):
        t = time.perf_counter()
        self.rec[name] = self.rec.get(name, 0.0) + (t - self.t) * 1e3
        self.t = t


def _no_lap(_name):
    pass


def build_tile_from_payload(payload: dict, key: str, scene: bpy.types.Scene,
                            root: bpy.types.Object, matrix_rows, hidden: bool = True,
                            coll: Optional[bpy.types.Collection] = None,
                            image_cache: Optional[dict] = None, pool: bool = True,
                            under=None, offset_applied: bool = False) -> Optional[Tuple[str, List[str]]]:
    """Create one mesh object from a native_mesh payload (no glTF importer).
    Returns (object_name, data_names). ``pool``: the tile may take a pool object (see "tile pool").
    ``under``: (an Empty under ``root``, its collection or None) a pool object for this tile is parented to and
    linked in, a dataset's Empty in a tileset of tilesets; a tile built the long way is left under ``root``.
    ``offset_applied``: ``matrix_rows`` already holds the payload's offset (worked out in the load thread,
    native_mesh.tile_matrices)."""
    import numpy as np
    from mathutils import Matrix

    if coll is None:
        coll = root.users_collection[0] if root.users_collection else ensure_collection(scene)
    V = np.ascontiguousarray(payload["verts"], dtype=np.float32)
    F = c_buf(np.asarray(payload["faces"], dtype=np.int32))
    n_v, n_f = len(V), len(F)
    rec = None
    if BUILD_PROFILE is not None:
        rec = {"verts": n_v, "tris": n_f, "kind": "splats" if payload.get("splats") else (
            "points" if payload.get("points") else "mesh"), "image_kb": sum(
            len(im.get("data") or b"") for im in (payload.get("images") or {}).values() if isinstance(im, dict)) // 1024,
            "materials": len(bpy.data.materials)}
        BUILD_PROFILE.append(rec)
    lap = _Laps(rec) if rec is not None else _no_lap
    slot = slot_key = None
    why = "off"                                     # for the measurements: why a tile did not take a pool object
    p_mats, p_images = payload.get("materials") or [], payload.get("images") or {}
    if payload.get("instance_matrices") is not None:
        pool, why = False, "instanced"              # its Instances modifier and points object are its own
    if pool and n_f and 1 <= len(p_mats) <= POOL_MATERIALS and _fast("pool"):
        keys = []
        for mp in p_mats:
            textured = mp.get("image") is not None
            if (textured and p_images.get(mp["image"]) is None) or any(
                    mp.get(k) is not None and p_images.get(mp[k]) is None for k in EXTRA_MAPS):
                why = "an image that could not be read"
                break
            tkey = template_key(scene, root, mp, True if textured else None, payload)
            if tkey not in MAT_TEMPLATES:           # a key's first tile is built the long way
                why = "no template key" if tkey is None else "no template yet"
                break
            keys.append(tkey)
        else:
            slot_key = "\n".join(keys)
    elif pool and n_f and _fast("pool"):
        why = f"{len(p_mats)} materials"
    elif pool and not n_f and payload.get("points") and not p_mats and _fast("pool") and (
            not payload.get("splats") or splats_supported()):
        # a point tile coloured by its own colours, or a splat tile: a pool object with its Points or Splats
        # modifier (POOL_MODS)
        cols = payload.get("colors")
        tkey = None
        if (cols is not None and len(cols) == n_v) or (cols is None and payload.get("vertex_columns")):
            tkey = point_template_key(scene, root, payload, bool(payload.get("overlay_uvs")))
        if tkey in MAT_TEMPLATES:
            slot_key = tkey
        else:
            why = "no template key" if tkey is None else "no template yet"
    if slot_key is not None:
        why = "shared geometry nodes"
        if _pool_ok(scene, root):
            if under is None:
                slot = _pool_take(slot_key, root, coll)
            else:                                   # a pool of its own under the dataset's Empty, in its collection
                slot_key += POOL_UNDER + under[0].name
                slot = _pool_take(slot_key, under[0], under[1] or coll,
                                  under[0].matrix_parent_inverse.inverted(), root)
            why = "none to take"
    if rec is not None:
        rec["pooled"] = int(slot is not None)
        if slot is None:
            rec["pool_miss"] = why
    lap("pool")
    me = slot.data if slot is not None else bpy.data.meshes.new(_short_name(key))
    me.vertices.add(n_v)
    _fill(me, "position", "vector", V.ravel(), lambda: me.vertices.foreach_set("co", V.ravel()))
    data_names = [me.name]
    lap("positions")
    if n_f:
        me.loops.add(n_f * 3)
        _fill(me, ".corner_vert", "value", F.ravel(), lambda: me.loops.foreach_set("vertex_index", F.ravel()))
        lap("corners")
        me.polygons.add(n_f)
        # loop_start is unsigned in RNA: only a buffer of format I takes the fast path (0.006 ms instead of 0.9)
        # (the array comes from the load thread, native_mesh._hand_over: a numpy call of some size made here
        # releases Python's lock, and the main thread waits for a load thread to give it back)
        starts = payload.get("loop_start")
        if starts is None or len(starts) != n_f:
            starts = np.arange(0, n_f * 3, 3, dtype=np.uintc)
        me.polygons.foreach_set("loop_start", starts)
        lap("faces")
        fm = payload.get("face_mat")
        if fm is not None and len(fm) == n_f:
            fm = c_buf(np.asarray(fm, dtype=np.int32))
            fm_any = payload.get("face_mat_any")
            if fm.any() if fm_any is None else fm_any:   # all zero is what a mesh has without the attribute
                try:
                    me.attributes.new("material_index", "INT", "FACE").data.foreach_set("value", fm)
                except Exception:               # noqa: BLE001
                    me.polygons.foreach_set("material_index", fm)
        try:
            me.shade_smooth()                   # no sharp faces: nothing to write
        except Exception:                       # noqa: BLE001
            me.polygons.foreach_set("use_smooth", np.ones(n_f, dtype=bool))
        if payload.get("shade_flat"):           # native_mesh._shading: Blender works out each face's normal
            # the attribute written at once, 0.02 ms for 72,000 faces, where Mesh.shade_flat() takes 33 ms and
            # polygons.foreach_set("use_smooth") 7 ms (Blender 5.3). The array comes from the load thread
            sf = payload.get("sharp_face")
            if sf is None or len(sf) != n_f:
                sf = np.ones(n_f, dtype=bool)
            try:
                me.attributes.new("sharp_face", "BOOLEAN", "FACE").data.foreach_set("value", sf)
            except Exception:                   # noqa: BLE001
                me.polygons.foreach_set("use_smooth", ~sf)
        lap("material index, smooth")
        uvs = payload.get("uvs")
        if uvs is not None and len(uvs) == n_f * 3:
            uv_layer = me.uv_layers.new(name="UVMap", do_init=False)
            flat = np.ascontiguousarray(uvs, dtype=np.float32).ravel()
            _fill(me, uv_layer.name, "vector", flat, lambda: uv_layer.data.foreach_set("uv", flat))
        for tid, ouv in sorted((payload.get("overlay_uvs") or {}).items()):
            if len(ouv) != n_f * 3:
                continue
            layer = me.uv_layers.new(name=f"{OVERLAY_UV_PREFIX}{tid}", do_init=False)
            flat = np.ascontiguousarray(ouv, dtype=np.float32).ravel()
            _fill(me, layer.name, "vector", flat, lambda layer=layer, flat=flat: layer.data.foreach_set("uv", flat))
        lap("UVs")
    E, CE = payload.get("edges"), payload.get("corner_edge")
    given = broken = False
    if n_f and E is not None and CE is not None and len(CE) == n_f * 3:
        try:                                    # edges worked out in the load thread (native_mesh._topology)
            me.edges.add(len(E))
            me.attributes[".edge_verts"].data.foreach_set("value", c_buf(E).ravel())
            me.attributes[".corner_edge"].data.foreach_set("value", c_buf(CE))
            given = True
        except Exception:                       # noqa: BLE001
            broken = len(me.edges) > 0          # half written: validate() below mends it
    me.update(calc_edges=not given)
    lap("edges, update")
    # validate() walks the whole mesh, 0.9 ms on the average tile, to find what three array tests tell: an
    # index out of range, a coordinate that is not a number, a triangle using a vertex twice. The load thread
    # answers the first two (payload["sound"]) and drops the third (native_mesh)
    sound = payload.get("sound")
    if sound is None:
        sound = n_f > 0 and bool(np.isfinite(V).all()) and int(F.min()) >= 0 and int(F.max()) < n_v and not bool(
            ((F[:, 0] == F[:, 1]) | (F[:, 1] == F[:, 2]) | (F[:, 0] == F[:, 2])).any())
    sound = bool(sound) and not broken
    if not sound and n_f:                       # points: no faces, nothing for validate() to mend
        me.validate(verbose=False)
        if rec is not None:
            rec["unsound"] = ("not finite" if not np.isfinite(V).all() else
                              "index range" if int(F.min()) < 0 or int(F.max()) >= n_v else "degenerate")
    lap("checks")
    nrm = payload.get("normals")
    sharp = payload.get("sharp_edge")
    if n_f and nrm is not None and len(nrm) == n_v:
        _set_vertex_normals(me, nrm, unit=bool(payload.get("normals_unit")))
    elif n_f and payload.get("shade_flat"):
        pass                                    # flat faces: nothing to split
    elif n_f and given and sharp is not None and len(sharp) == len(me.edges):
        sharp_any = payload.get("sharp_any")
        if sharp.any() if sharp_any is None else sharp_any:      # marked in the load thread (native_mesh._topology)
            me.attributes.new("sharp_edge", "BOOLEAN", "EDGE").data.foreach_set(
                "value", np.ascontiguousarray(sharp, dtype=bool))
    elif n_f:
        # No normals in the tile (Google Photorealistic, most photogrammetry): Blender averages each vertex's
        # faces. Tiles end in a skirt, a near-vertical band that hides cracks between levels of detail; averaged
        # in, it bends the normals along every tile edge and each tile shades like a pillow, most visible on
        # flat water. Edges sharper than SKIRT_SHARP_DEG split the normals instead.
        try:
            me.set_sharp_from_angle(angle=float(np.radians(SKIRT_SHARP_DEG)))
        except Exception:                       # noqa: BLE001
            pass
    lap("normals")
    if not n_f and payload.get("points") and nrm is not None and len(nrm) == n_v:
        try:                                    # oriented disc splats
            na = me.attributes.new(NORMAL_ATTR, "FLOAT_VECTOR", "POINT")
            na.data.foreach_set("vector", np.ascontiguousarray(nrm, dtype=np.float32).ravel())
        except Exception:
            pass
    overlay_points = {}
    if not n_f and payload.get("points") and not payload.get("splats"):
        overlay_points = payload.get("overlay_uvs") or {}
    for tid, ouv in sorted(overlay_points.items()):     # a mesh without faces has no UV maps
        layer = me.attributes.new(f"{OVERLAY_UV_PREFIX}{tid}", "FLOAT2", "POINT")
        layer.data.foreach_set("vector", np.ascontiguousarray(ouv, dtype=np.float32).ravel())
    if payload.get("splats"):
        _store_splat_attributes(me, payload)
    cols = payload.get("colors")
    if cols is not None and len(cols) == n_v:
        attr = me.color_attributes.new("Col", "FLOAT_COLOR", "POINT")
        attr.data.foreach_set("color", np.ascontiguousarray(cols, dtype=np.float32).ravel())
        me.color_attributes.render_color_index = 0
        me.color_attributes.active_color_index = 0

    if payload.get("voxel"):
        _voxel_colors_on(scene)
    _add_feature_attributes(me, payload.get("features"), scene)
    for name, values in (payload.get("vertex_columns") or {}).items():
        kind = "INT" if values.dtype.kind == "i" else "FLOAT"
        me.attributes.new(name, kind, "POINT").data.foreach_set("value", c_buf(values))

    lap("point, splat, colour, feature attributes")
    # colorless points still take imagery or a metadata ramp
    point_source = bool(overlay_points or payload.get("vertex_columns"))

    # materials (one slot per payload material, textures packed from bytes)
    image_cache = image_cache if image_cache is not None else {}
    images = payload.get("images") or {}
    if slot is not None:                             # its materials are there: only the images' bytes change
        lap("material")
        parts = _taken[1][1] if len(_taken) == 2 and _taken[0] is slot else _pool_parts(slot)[1]
        del _taken[:]
        # a tileset without raster overlays has no overlay image to look for in each material's nodes
        slots = bool(root.get(SLOTS_PROP)) if root is not None else True
        if not p_mats:                               # a point tile: its one material, as it is
            data_names += [mat.name for mat, _img in parts]
        for (mat, img), mp in zip(parts, p_mats):
            if img is not None:
                _swap_image(img, images[mp["image"]])
                data_names.append(img.name)
            else:
                _plain_color(mat, mp)
            if any(mp.get(k) is not None for k in EXTRA_MAPS):       # its maps: bytes into the pool object's images
                for kind, im in _pool_maps(mat).items():
                    if mp.get(kind) is not None:
                        _swap_image(im, images[mp[kind]])
                        data_names.append(im.name)
                _set_map_values(mat.node_tree, mp, None)
            data_names.append(mat.name)
            if slots:
                data_names += own_overlay_names([mat])
        lap("image")
    for mp in (payload.get("materials") or []) if slot is None else ():
        img = None
        ii = mp.get("image")
        if ii is not None and images.get(ii) is not None:
            ck = (key, ii)
            img = image_cache.get(ck)
            if img is None:
                lap("material")
                img = _image_from_payload(images[ii], key)
                image_cache[ck] = img
                data_names.append(img.name)
                lap("image")
        maps = {}
        for kind in EXTRA_MAPS:                     # normal, metallic-roughness, emissive: data, not colour
            ji = mp.get(kind)
            if ji is not None and images.get(ji) is not None:
                ck = (key, ji)
                im = image_cache.get(ck)
                if im is None:
                    im = _image_from_payload(images[ji], key)
                    if kind != "emissive":
                        im.colorspace_settings.name = "Non-Color"
                    image_cache[ck] = im
                    data_names.append(im.name)
                maps[kind] = im
        vcol = me.color_attributes.get("Col") is not None and not (payload.get("points") or payload.get("voxel"))
        mat = _material_from_payload(mp, img, key, template_key(scene, root, mp, img, payload), maps, vcol=vcol)
        if (payload.get("points") or payload.get("voxel")) and (cols is not None or point_source):
            _wire_point_colors(mat)
        me.materials.append(mat)
        data_names.append(mat.name)
        data_names += own_overlay_names([mat])      # of a template copy with overlay slots
    if payload.get("points") and not me.materials and (cols is not None or point_source):
        mat = _material_from_payload({"name": "points", "double_sided": True}, None, key,
                                     point_template_key(scene, root, payload, point_source))
        _wire_point_colors(mat)
        me.materials.append(mat)
        data_names.append(mat.name)

    if payload.get("texels"):
        _add_texels(me, payload, scene)
    lap("material")
    if slot is not None:
        obj = slot                                  # it keeps its name (_pool_name): its tile is in tile_url
        del obj[POOL_PROP]
    else:
        obj = bpy.data.objects.new(_short_name(key), me)
        REBUILD_DUE[0] = True
    lap("object: new, or renamed")
    obj["tile_url"] = redact_url(key)        # saved in the .blend: no key or token
    obj[SINGLE_PROP] = True
    lap("object: tile_url, single")
    feats = payload.get("features") or payload.get("instance_features")
    if feats:
        # the JSON text comes from the load thread (feature_meta.combine)
        obj[FEATURES_PROP] = feats.get("table_json") or json.dumps(feats["table"], separators=(",", ":"))
    tile_meta = _tileset_metadata_import().by_content.get(key.split("?", 1)[0])
    if tile_meta:
        obj[TILE_META_PROP] = json.dumps(tile_meta, separators=(",", ":"))
    lap("object: features and tile metadata as JSON")
    if slot is None:
        coll.objects.link(obj)
        lap("object: collection link")
        obj.parent = root               # (no matrix_parent_inverse write: setting a parent resets it, 0.006 ms)
        lap("object: parent")
    if slot is not None and under is not None:
        # under a dataset's Empty, whose parent inverse the pool object undoes: the tile's matrix in the
        # tileset's frame is its own matrix (the Empty may have been made in this step, its world matrix not yet)
        obj.matrix_basis = Matrix(matrix_rows if offset_applied else apply_payload_offset(matrix_rows, payload))
    else:
        obj.matrix_world = root.matrix_world @ Matrix(
            matrix_rows if offset_applied else apply_payload_offset(matrix_rows, payload))
    lap("object: matrix_world")
    if payload.get("instance_matrices") is not None:
        data_names += add_instances(obj, payload, key, scene)
        lap("instances")
    if payload.get("splats") and splats_supported():
        obj["splats"] = True
        if slot is None or obj.modifiers.get(POOL_MODS[2]) is None:      # a pool object has it
            _add_splats_modifier(obj)
    elif payload.get("points"):
        if payload.get("splats"):
            obj["splats"] = True            # shown as coloured points below Blender 5.3
        spacing = float(payload.get("point_spacing") or 0.0)
        obj["point_radius_auto"] = min(max(0.6 * spacing, 0.01), 2.0) if spacing > 0 else 0.05
        mod = obj.modifiers.get(POOL_MODS[0]) if slot is not None else None
        if mod is not None:                         # a pool object: the modifier is there, its inputs are the tile's
            _point_slot_inputs(obj, mod, point_radius_for(scene, payload))
        else:
            _add_points_modifier(obj, point_radius_for(scene, payload),
                                 getattr(scene.ogc3dtiles, "point_display", "POINTS"))
    lap("point / splat modifier")
    if getattr(scene.ogc3dtiles, "auto_relight", False) and not obj.get("splats"):
        from ..materials import apply_relight
        for m in me.materials:
            apply_relight(m)
    lap("settings: relight")
    _new_tile_hooks(scene, [obj], list(me.materials), root)
    lap("settings: tile hooks")
    from .. import xray
    xray.new_tiles(scene, [obj])        # last: in front of whatever the hooks put before the output
    lap("settings: x-ray")
    if slot is not None:
        obj[POOL_KEY] = slot_key
        obj[POOL_SIG] = _pool_signature(obj, me.materials)
        _set_hidden(obj, hidden)                    # it waited hidden by the eye: mostly nothing to write
    elif hidden:                        # a new object is shown and not selected: each write resyncs the view layer
        _set_hidden(obj, True, now=True)            # (a new object rebuilds the relations anyway)
    lap("hide")
    _OBJECTS[obj.name] = obj
    return obj.name, data_names


from ..tileset.native_mesh import SKIRT_SHARP_DEG  # noqa: E402


def apply_payload_offset(matrix_rows, payload):
    """matrix · Translate(payload["offset"]) in float64 → row-major list."""
    import numpy as np
    off = payload.get("offset")
    if not off:
        return matrix_rows
    M = np.asarray(matrix_rows, dtype=np.float64).reshape(4, 4)
    T = np.eye(4)
    T[:3, 3] = off
    return (M @ T).tolist()


def _point_slot_inputs(obj, mod, radius: float) -> None:
    """A pool object's Points modifier for the tile it takes: its radius, and no octree mask (the tile before
    may have left one; the box comes with set_octree_box). Only what differs is written."""
    obj["point_radius"] = float(radius)
    for item in mod.node_group.interface.items_tree:
        if getattr(item, "in_out", "") != "INPUT":
            continue
        if item.name == "Radius":
            if abs(float(_mod_input_get(mod, item.identifier)) - float(radius)) > 1e-9:
                _mod_input_set(mod, item.identifier, float(radius))
        elif item.name == OCTREE_MASK:
            if int(_mod_input_get(mod, item.identifier)):
                _mod_input_set(mod, item.identifier, 0)


def point_radius_for(scene, payload) -> float:
    props = scene.ogc3dtiles
    if getattr(props, "point_radius_mode", "AUTO") == "UNIFORM":
        return float(props.point_radius)
    spacing = float(payload.get("point_spacing") or 0.0)
    return min(max(0.6 * spacing, 0.01), 2.0) if spacing > 0 else 0.05


def apply_point_radius(scene) -> int:
    """Re-apply the radius of every point tile (mode or uniform value changed)."""
    props = scene.ogc3dtiles
    mode = getattr(props, "point_radius_mode", "AUTO")
    uniform = mode == "UNIFORM"
    for display, name in _GROUP_FOR_MODE.items():
        ng = bpy.data.node_groups.get(name)
        if ng is None:
            continue
        ng = _points_nodegroup(display)            # upgrades an old group in place
        for node_name, val in ((OCTREE_NODE, 1.0 if getattr(props, "point_adaptive", True) else 0.0),
                               (SCREEN_MODE_NODE, 1.0 if mode == "SCREEN" else 0.0),
                               (ADAPT_MODE_NODE, 1.0 if mode == "ADAPTIVE" else 0.0),
                               (PX_SIZE_NODE, float(props.point_px) * 0.5),   # diameter → radius
                               (PX_MIN_NODE, float(props.point_px_min_m)),
                               (PX_MAX_NODE, float(props.point_px_max_m))):
            node = ng.nodes.get(node_name)
            if node is not None:                    # (the one that changed, not all six: see node_writes)
                put(node.outputs[0], "default_value", val)
    if mode in EYE_MODES:
        ensure_view_proxy(scene)
    if mode == "ADAPTIVE":
        update_adaptive(scene, force=True)
    # per-object Radius inputs only change to / from Uniform; touching them
    # otherwise would re-evaluate every point tile for nothing
    n = 0
    for o in bpy.data.objects:
        mod = o.modifiers.get("Points") if o.type == "MESH" else None
        if mod is None or mod.type != "NODES" or mod.node_group is None:
            continue
        r = float(props.point_radius) if uniform else float(o.get("point_radius_auto", o.get("point_radius", 0.05)))
        cur = _points_input(mod, mod.node_group, "Radius")
        if cur is None or abs(cur - r) > 1e-9:
            _set_points_inputs(mod, mod.node_group, r, None)
            o.update_tag()
            n += 1
    sync_point_mods(scene)
    return n


_last_adapt = [None]
_last_dir = [None]


def update_adaptive(scene, dist=None, p11=None, height_px=None, force=False):
    """Adaptive mode: Adapt Min / Max M = pixel bounds × metres-per-pixel at
    ``dist`` (eye → view pivot in the viewport, camera → point tiles when
    rendering; 1 for orthographic views).  Written to the shared groups only
    when a bound moves by more than 15 %, so point tiles re-evaluate while
    zooming, not while orbiting."""
    props = scene.ogc3dtiles
    if dist is None:
        from ..camera import viewport_focus
        vf = viewport_focus()
        if vf is None:
            return False
        dist, p11, height_px = (vf.dist if vf.persp else 1.0), vf.p11, vf.height
    mpp = float(dist) * 2.0 / max(abs(float(p11)) * float(height_px), 1e-6)
    lo = 0.5 * float(props.point_adapt_min_px) * mpp
    hi = max(0.5 * float(props.point_adapt_max_px) * mpp, lo)
    last = _last_adapt[0]
    if (not force and last is not None
            and abs(lo - last[0]) <= 0.15 * max(last[0], 1e-9)
            and abs(hi - last[1]) <= 0.15 * max(last[1], 1e-9)):
        return False
    _last_adapt[0] = (lo, hi)
    for name in POINT_GROUPS:
        ng = bpy.data.node_groups.get(name)
        if ng is None:
            continue
        for node_name, val in ((ADAPT_MIN_NODE, lo), (ADAPT_MAX_NODE, hi)):
            node = ng.nodes.get(node_name)
            if node is not None and abs(node.outputs[0].default_value - val) > 1e-6 * max(abs(val), 1e-9):  # unchanged writes re-evaluate too
                node.outputs[0].default_value = val
    return True


def update_view_dir(direction, force=False):
    """Disc splats without normals face the eye: one world-space direction for
    the whole scene (updated when it turns by more than ~2°)."""
    ng = bpy.data.node_groups.get(POINTS_DISC_NODEGROUP)
    node = ng.nodes.get(VIEW_DIR_NODE) if ng else None
    if node is None:
        return False
    d = tuple(float(v) for v in direction)
    n = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5
    if n < 1e-9:
        return False
    d = (d[0] / n, d[1] / n, d[2] / n)
    last = _last_dir[0]
    if not force and last is not None and (d[0] * last[0] + d[1] * last[1] + d[2] * last[2]) > 0.9994:
        return False
    _last_dir[0] = d
    node.vector = d
    return True


def point_tiles_distance(scene, eye) -> float:
    """Distance from ``eye`` to the centre of the visible point tiles (render
    stand-in for the viewport's view distance); 100 m without any."""
    from mathutils import Vector
    lo = Vector((1e30, 1e30, 1e30))
    hi = -lo
    n = 0
    for o in scene.objects:
        if o.type != "MESH" or o.hide_render or o.modifiers.get("Points") is None or POOL_PROP in o:
            continue                                 # (a pool object that waits has no tile: an empty mesh)
        for c in o.bound_box:
            p = o.matrix_world @ Vector(c)
            lo = Vector((min(lo.x, p.x), min(lo.y, p.y), min(lo.z, p.z)))
            hi = Vector((max(hi.x, p.x), max(hi.y, p.y), max(hi.z, p.z)))
        n += 1
    if not n:
        return 100.0
    return max(((lo + hi) * 0.5 - Vector(eye)).length, 1e-3)


POINTS_NODEGROUP = "OGC3D Points"
POINTS_MESH_NODEGROUP = "OGC3D Points (Mesh)"
POINTS_DISC_NODEGROUP = "OGC3D Points (Discs)"
OVERLAY_UV_PREFIX = "_CESIUMOVERLAY_"
SPLATS_NODEGROUP = "OGC3D Splats"          # Mesh → Points → 3D Gaussian Splat (Blender 5.3+)
SPLAT_SH_C0 = 0.28209479177387814          # Y00: colour = 0.5 + C0 * dc


def splats_supported() -> bool:
    """Blender 5.3 added the Gaussian splat point cloud type and the Set
    Point Cloud Type node."""
    return tuple(bpy.app.version) >= (5, 3, 0) and hasattr(bpy.types, "GeometryNodePointsSetType")


def _store_splat_attributes(me, payload) -> None:
    """Blender's native splat attributes on the vertex-only mesh: they survive
    Mesh → Points. radiance:base = spherical-harmonic DC term + opacity, scale
    in metres, rotation as (w, x, y, z), radiance:sh_n for higher degrees."""
    import numpy as np
    n = len(me.vertices)
    rot, scl = payload.get("splat_rotation"), payload.get("splat_scale")
    cols = payload.get("colors")
    if rot is None or scl is None or len(rot) != n or len(scl) != n:
        return
    base = payload.get("splat_base")            # worked out in the load thread (native_mesh._splat_ready)
    if base is None or len(base) != n:
        if cols is not None and len(cols) == n:
            rgb, alpha = cols[:, :3], cols[:, 3:4]
        else:
            rgb, alpha = np.full((n, 3), 0.5, np.float32), np.ones((n, 1), np.float32)
        base = np.concatenate([(rgb - 0.5) / SPLAT_SH_C0, alpha], axis=1).astype(np.float32)
    for name, dtype, key, arr in (("radiance:base", "FLOAT4", "vector", base),
                                  ("scale", "FLOAT_VECTOR", "vector", scl),
                                  ("rotation", "QUATERNION", "value", rot)):
        a = me.attributes.get(name) or me.attributes.new(name, dtype, "POINT")
        a.data.foreach_set(key, np.ascontiguousarray(arr, dtype=np.float32).ravel())
    for i, coef in enumerate(payload.get("splat_sh") or []):
        if len(coef) != n:
            break
        a = me.attributes.new(f"radiance:sh_{i}", "FLOAT_VECTOR", "POINT")
        a.data.foreach_set("vector", np.ascontiguousarray(coef, dtype=np.float32).ravel())


def _splats_nodegroup():
    ng = bpy.data.node_groups.get(SPLATS_NODEGROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(SPLATS_NODEGROUP, "GeometryNodeTree")
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    gi = ng.nodes.new("NodeGroupInput")
    gi.location = (-400, 0)
    m2p = ng.nodes.new("GeometryNodeMeshToPoints")
    m2p.location = (-150, 0)
    st = ng.nodes.new("GeometryNodePointsSetType")
    st.location = (100, 0)
    st.inputs["Type"].default_value = "3D Gaussian Splat"
    go = ng.nodes.new("NodeGroupOutput")
    go.location = (350, 0)
    ng.links.new(gi.outputs[0], m2p.inputs["Mesh"])
    ng.links.new(m2p.outputs[0], st.inputs[0])
    ng.links.new(st.outputs[0], go.inputs[0])
    from ..node_layout import arrange
    arrange(ng)
    return ng


def _add_splats_modifier(obj) -> None:
    try:
        mod = obj.modifiers.new("Splats", "NODES")
        mod.node_group = _splats_nodegroup()
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] splats modifier failed: {e}")
POINT_GROUPS = (POINTS_NODEGROUP, POINTS_MESH_NODEGROUP, POINTS_DISC_NODEGROUP)
_GROUP_FOR_MODE = {"POINTS": POINTS_NODEGROUP, "MESH": POINTS_MESH_NODEGROUP,
                   "DISCS": POINTS_DISC_NODEGROUP}
POINT_SCALE_NODE = "Point Scale"


def _display_mode(mode) -> str:
    """Accept the legacy bool (mesh_mode) or the point_display enum string."""
    if mode is True:
        return "MESH"
    if mode is False or mode is None:
        return "POINTS"
    return mode if mode in _GROUP_FOR_MODE else "POINTS"


def _points_nodegroup(mesh_mode=False):
    """Shared Geometry Nodes group for vertex-only tiles.

    POINTS mode: Mesh → Points.  Cheapest; coloured in Material Preview /
    Rendered (the material reads the ``Col`` attribute) but Solid mode draws
    point clouds with the material colour only.

    MESH mode: each point becomes a tiny tetrahedron (4 verts) and the result
    is realised as a mesh whose active colour attribute is ``Col``, so Solid
    mode with Color → Attribute shows the point colours too.  The input mesh
    is joined first (that is what carries the active-colour name through
    Blender's realise step) and its loose vertices are deleted afterwards.

    DISCS mode: each point becomes an 8-gon disc instance (not realised),
    oriented along the point's glTF normal when the tile has one, otherwise
    facing the eye ("View Dir" vector, refreshed per tick / render).

    All groups take Geometry / Radius / Material and multiply the radius by
    a Value node named "Point Scale" that the sidebar exposes."""
    display = _display_mode(mesh_mode)
    mesh_mode = display == "MESH"
    name = _GROUP_FOR_MODE[display]
    ng = bpy.data.node_groups.get(name)
    if ng is not None:
        if ng.nodes.get(OCTREE_NODE) is not None:
            return ng
        # group saved by an older version: rebuild the nodes, keep the
        # interface sockets (modifiers reference them by identifier)
        for n in list(ng.nodes):
            ng.nodes.remove(n)
    else:
        ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    iface = ng.interface
    have = {it.name for it in iface.items_tree if getattr(it, "item_type", "") == "SOCKET"}
    if "Geometry" not in have:
        iface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        iface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    if "Radius" not in have:
        radius = iface.new_socket("Radius", in_out="INPUT", socket_type="NodeSocketFloat")
        radius.default_value = 0.04
        radius.min_value = 0.0
    if "Material" not in have:
        iface.new_socket("Material", in_out="INPUT", socket_type="NodeSocketMaterial")
    for i, name in enumerate(OCTREE_VECTORS):         # the tile's box in its own space, see octree_mask
        if name not in have:
            sock = iface.new_socket(name, in_out="INPUT", socket_type="NodeSocketVector")
            sock.default_value = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)][i]
    if OCTREE_MASK not in have:
        iface.new_socket(OCTREE_MASK, in_out="INPUT", socket_type="NodeSocketInt").default_value = 0
    N, L = ng.nodes.new, ng.links.new
    n_in = N("NodeGroupInput")
    n_out = N("NodeGroupOutput")
    scale = N("ShaderNodeValue")
    scale.name = scale.label = POINT_SCALE_NODE
    scale.outputs[0].default_value = 1.0
    mul0 = N("ShaderNodeMath")
    mul0.operation = "MULTIPLY"
    L(n_in.outputs["Radius"], mul0.inputs[0])
    L(scale.outputs[0], mul0.inputs[1])
    oct_mul = _octree_radius_nodes(ng, n_in, mul0.outputs[0])       # smaller where finer tiles are shown
    mul = _screen_radius_nodes(ng, oct_mul.outputs[0])  # metres ↔ screen-pixel radius
    m2p = N("GeometryNodeMeshToPoints")
    m2p.mode = "VERTICES"
    L(n_in.outputs["Geometry"], m2p.inputs["Mesh"])
    setmat = N("GeometryNodeSetMaterial")   # points do not inherit the mesh material
    n_in.location, scale.location, mul.location = (-700, 0), (-700, -200), (-500, -150)
    m2p.location, setmat.location, n_out.location = (-300, 0), (500, 0), (750, 0)
    if display == "POINTS":
        L(mul.outputs[0], m2p.inputs["Radius"])
        L(m2p.outputs["Points"], setmat.inputs["Geometry"])
    elif display == "DISCS":
        circle = N("GeometryNodeMeshCircle")
        circle.fill_type = "NGON"
        circle.inputs["Vertices"].default_value = 8
        circle.inputs["Radius"].default_value = 1.0
        L(circle.outputs["Mesh"], setmat.inputs["Geometry"])     # material on the disc mesh
        iop = N("GeometryNodeInstanceOnPoints")
        L(m2p.outputs["Points"], iop.inputs["Points"])
        L(setmat.outputs["Geometry"], iop.inputs["Instance"])
        L(mul.outputs[0], iop.inputs["Scale"])
        # orientation: glTF normal when the tile carries one, else the eye
        named = N("GeometryNodeInputNamedAttribute")
        named.data_type = "FLOAT_VECTOR"
        named.inputs["Name"].default_value = NORMAL_ATTR
        vdir = N("FunctionNodeInputVector")
        vdir.name = vdir.label = VIEW_DIR_NODE
        vdir.vector = (0.0, 0.0, 1.0)
        self_obj = N("GeometryNodeSelfObject")
        info = N("GeometryNodeObjectInfo")
        L(self_obj.outputs[0], info.inputs["Object"])
        inv = N("FunctionNodeInvertMatrix")
        L(info.outputs["Transform"], inv.inputs[0])
        tdir = N("FunctionNodeTransformDirection")     # world view dir → object space
        L(vdir.outputs[0], tdir.inputs["Direction"])
        L(inv.outputs[0], tdir.inputs["Transform"])
        nlen = N("ShaderNodeVectorMath")
        nlen.operation = "LENGTH"
        L(named.outputs["Attribute"], nlen.inputs[0])
        has_n = N("FunctionNodeCompare")
        has_n.data_type = "FLOAT"
        has_n.operation = "GREATER_THAN"
        has_n.inputs[1].default_value = 0.5
        L(nlen.outputs["Value"], has_n.inputs[0])
        sw = N("GeometryNodeSwitch")
        sw.input_type = "VECTOR"
        L(has_n.outputs["Result"], sw.inputs["Switch"])
        L(tdir.outputs[0], sw.inputs["False"])
        L(named.outputs["Attribute"], sw.inputs["True"])
        align = N("FunctionNodeAlignRotationToVector")
        align.axis = "Z"
        align.pivot_axis = "AUTO"
        L(sw.outputs[0], align.inputs["Vector"])
        L(align.outputs["Rotation"], iop.inputs["Rotation"])
        L(iop.outputs["Instances"], n_out.inputs["Geometry"])
        circle.location, iop.location, named.location = (-300, -300), (100, 0), (-300, 300)
        vdir.location, tdir.location, align.location = (-500, 450), (-300, 450), (-100, 350)
    else:
        cone = N("GeometryNodeMeshCone")            # 3 side vertices → tetrahedron
        cone.inputs["Vertices"].default_value = 3
        cone.inputs["Radius Bottom"].default_value = 1.0
        cone.inputs["Depth"].default_value = 1.6
        iop = N("GeometryNodeInstanceOnPoints")
        L(m2p.outputs["Points"], iop.inputs["Points"])
        L(cone.outputs["Mesh"], iop.inputs["Instance"])
        L(mul.outputs[0], iop.inputs["Scale"])
        real = N("GeometryNodeRealizeInstances")
        L(iop.outputs["Instances"], real.inputs["Geometry"])
        tag = N("GeometryNodeStoreNamedAttribute")
        tag.domain, tag.data_type = "POINT", "BOOLEAN"
        tag.inputs["Name"].default_value = "ogc3d_orig"
        tag.inputs["Value"].default_value = True
        L(n_in.outputs["Geometry"], tag.inputs["Geometry"])
        join = N("GeometryNodeJoinGeometry")
        L(real.outputs["Geometry"], join.inputs[0])
        L(tag.outputs["Geometry"], join.inputs[0])     # linked last = first input
        dele = N("GeometryNodeDeleteGeometry")
        dele.domain, dele.mode = "POINT", "ALL"
        named = N("GeometryNodeInputNamedAttribute")
        named.data_type = "BOOLEAN"
        named.inputs["Name"].default_value = "ogc3d_orig"
        L(join.outputs["Geometry"], dele.inputs["Geometry"])
        L(named.outputs["Attribute"], dele.inputs["Selection"])
        L(dele.outputs["Geometry"], setmat.inputs["Geometry"])
        cone.location, iop.location, real.location = (-300, -300), (-100, 0), (100, 0)
        tag.location, join.location, dele.location = (-100, 250), (300, 0), (400, -150)
    L(n_in.outputs["Material"], setmat.inputs["Material"])
    if display != "DISCS":
        L(setmat.outputs["Geometry"], n_out.inputs["Geometry"])
    from ..node_layout import arrange
    arrange(ng)
    return ng


VIEW_PROXY = "OGC3D View"            # Empty following the eye (viewport / camera)
SCREEN_MODE_NODE = "Screen Mode"     # 0 = metres (Radius × Point Scale), 1 = screen pixels
VIEW_SCALE_NODE = "View Scale"       # metres per pixel at distance 1 (perspective)
VIEW_PERSP_NODE = "View Persp"       # 1 perspective, 0 orthographic
PX_SIZE_NODE = "Point Pixels"
PX_MIN_NODE = "Min Radius"
PX_MAX_NODE = "Max Radius"
ADAPT_MODE_NODE = "Adaptive Mode"   # 1 = metres radius clamped to [Adapt Min M, Adapt Max M]
ADAPT_MIN_NODE = "Adapt Min M"      # metres = pixel bound × metres-per-pixel at the view pivot
ADAPT_MAX_NODE = "Adapt Max M"
VIEW_DIR_NODE = "View Dir"          # unit vector towards the eye (world); disc splats face it
NORMAL_ATTR = "ogc3d_normal"        # per-point glTF NORMAL, kept for oriented disc splats
EYE_MODES = ("SCREEN",)             # modes that need the per-point eye proxy


def _value(ng, name, default):
    n = ng.nodes.new("ShaderNodeValue")
    n.name = n.label = name
    n.outputs[0].default_value = default
    return n


OCTREE_NODE = "Octree Adapt"        # 1 = points shrink where finer tiles are shown over them
OCTREE_VECTORS = ("Octree Centre", "Octree X", "Octree Y", "Octree Z")
OCTREE_MASK = "Octree Mask"         # 3 bits per octant: finer levels shown there (tileset.octree_mask)
OCTREE_BOX_PROP = "ogc3d_octree"            # on a point tile: centre and three half axes, 12 floats, local
OCTREE_MASK_PROP = "ogc3d_octree_mask"      # ... and its integer, when not 0


def _octree_radius_nodes(ng, n_in, metres_socket):
    """radius = metres / 2 ** depth, depth = the 3 bits of Octree Mask for the octant of the tile's box the
    point is in. A mask of 0, the default, leaves the radius alone. Float math is exact here: the mask is
    below 2 ** 24 and the divisors are powers of two."""
    N, L = ng.nodes.new, ng.links.new

    def math(op, a=None, b=None, c=None):
        n = N("ShaderNodeMath")
        n.operation = op
        for i, v in enumerate((a, b, c)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                L(v, n.inputs[i])
        return n

    on = _value(ng, OCTREE_NODE, 1.0)
    pos = N("GeometryNodeInputPosition")
    rel = N("ShaderNodeVectorMath")
    rel.operation = "SUBTRACT"
    L(pos.outputs[0], rel.inputs[0])
    L(n_in.outputs[OCTREE_VECTORS[0]], rel.inputs[1])
    octant = None
    for i, axis in enumerate(OCTREE_VECTORS[1:]):
        dot = N("ShaderNodeVectorMath")
        dot.operation = "DOT_PRODUCT"
        L(rel.outputs[0], dot.inputs[0])
        L(n_in.outputs[axis], dot.inputs[1])
        side = math("GREATER_THAN", dot.outputs["Value"], 0.0)
        octant = side if octant is None else math("MULTIPLY_ADD", side.outputs[0], float(1 << i), octant.outputs[0])
    shift = math("ROUND", math("POWER", 8.0, octant.outputs[0]).outputs[0])
    field = math("FLOOR", math("DIVIDE", n_in.outputs[OCTREE_MASK], shift.outputs[0]).outputs[0])
    depth = math("MODULO", field.outputs[0], 8.0)
    depth.name = "Octree Depth"
    shrink = math("POWER", 0.5, math("MULTIPLY", depth.outputs[0], on.outputs[0]).outputs[0])
    out = math("MULTIPLY", metres_socket, shrink.outputs[0])
    out.name = "Octree Radius"
    return out


def set_octree_box(holder_name: str, centre, axes) -> None:
    """A point tile's box in the tile's own space: its points find their octant from it."""
    holder = tile_object(holder_name)
    if holder is None:
        return
    flat = [float(v) for v in centre] + [float(v) for ax in axes for v in ax]
    for o in tile_family(holder):
        mod = o.modifiers.get("Points") if o.type == "MESH" else None
        if mod is None or mod.type != "NODES" or mod.node_group is None or o.get("splats"):
            continue
        o[OCTREE_BOX_PROP] = flat
        _set_octree_inputs(mod, mod.node_group, o)


def set_octree_masks(masks: dict) -> int:
    """{holder name: integer}: only the tiles whose integer changed. Each one re-evaluates its points."""
    n = 0
    for holder_name, mask in masks.items():
        holder = bpy.data.objects.get(holder_name)
        if holder is None:
            continue
        for o in tile_family(holder):
            if OCTREE_BOX_PROP not in o or int(o.get(OCTREE_MASK_PROP, 0)) == int(mask):
                continue
            o[OCTREE_MASK_PROP] = int(mask)
            mod = o.modifiers.get("Points")
            if mod is not None and mod.type == "NODES" and mod.node_group is not None:
                _set_octree_inputs(mod, mod.node_group, o, mask_only=True)
                o.update_tag()
                n += 1
    return n


def _set_octree_inputs(mod, ng, obj, mask_only=False) -> None:
    box = obj.get(OCTREE_BOX_PROP)
    if box is None or len(box) != 12:
        return
    for item in ng.interface.items_tree:
        if getattr(item, "in_out", "") != "INPUT":
            continue
        if item.name == OCTREE_MASK:                 # (each only when it differs: a write evaluates the tile again)
            mask = int(obj.get(OCTREE_MASK_PROP, 0))
            if int(_mod_input_get(mod, item.identifier)) != mask:
                _mod_input_set(mod, item.identifier, mask)
        elif item.name in OCTREE_VECTORS and not mask_only:
            i = 3 * OCTREE_VECTORS.index(item.name)
            vec = (float(box[i]), float(box[i + 1]), float(box[i + 2]))
            if differs(_mod_input_get(mod, item.identifier), vec, 1e-7, 1e-12):
                _mod_input_set(mod, item.identifier, vec)


def _screen_radius_nodes(ng, metres_socket):
    """Screen mode:   radius = clamp(px × dist_eff × view_scale, min_m, max_m)
    Adaptive mode: radius = clamp(metres, min_px × m_per_px, max_px × m_per_px)
    with m_per_px = dist_eff × view_scale, dist_eff = |P_world − eye| in
    perspective, 1 in orthographic.  All parameters are Value nodes shared by
    every tile (set from the panel / the streaming tick), the eye is the
    'OGC3D View' Empty."""
    N, L = ng.nodes.new, ng.links.new
    mode = _value(ng, SCREEN_MODE_NODE, 0.0)
    amode = _value(ng, ADAPT_MODE_NODE, 0.0)
    amin = _value(ng, ADAPT_MIN_NODE, 0.01)
    amax = _value(ng, ADAPT_MAX_NODE, 1.0)
    vscale = _value(ng, VIEW_SCALE_NODE, 0.002)
    persp = _value(ng, VIEW_PERSP_NODE, 1.0)
    px = _value(ng, PX_SIZE_NODE, 3.0)
    rmin = _value(ng, PX_MIN_NODE, 0.005)
    rmax = _value(ng, PX_MAX_NODE, 2.0)
    self_obj = N("GeometryNodeSelfObject")
    info_self = N("GeometryNodeObjectInfo")
    L(self_obj.outputs[0], info_self.inputs["Object"])
    pos = N("GeometryNodeInputPosition")
    world = N("FunctionNodeTransformPoint")
    L(pos.outputs[0], world.inputs["Vector"])
    L(info_self.outputs["Transform"], world.inputs["Transform"])
    info_eye = N("GeometryNodeObjectInfo")
    info_eye.name = "Eye Info"
    info_eye.inputs["Object"].default_value = bpy.data.objects.get(VIEW_PROXY)
    dist = N("ShaderNodeVectorMath")
    dist.operation = "DISTANCE"
    L(world.outputs[0], dist.inputs[0])
    L(info_eye.outputs["Location"], dist.inputs[1])
    # dist_eff = dist × persp + (1 − persp)
    d_mul = N("ShaderNodeMath")
    d_mul.operation = "MULTIPLY_ADD"
    L(dist.outputs["Value"], d_mul.inputs[0])
    L(persp.outputs[0], d_mul.inputs[1])
    one_minus = N("ShaderNodeMath")
    one_minus.operation = "SUBTRACT"
    one_minus.inputs[0].default_value = 1.0
    L(persp.outputs[0], one_minus.inputs[1])
    L(one_minus.outputs[0], d_mul.inputs[2])
    r_px = N("ShaderNodeMath")
    r_px.operation = "MULTIPLY"
    L(d_mul.outputs[0], r_px.inputs[0])
    L(vscale.outputs[0], r_px.inputs[1])
    r_px2 = N("ShaderNodeMath")
    r_px2.operation = "MULTIPLY"
    L(r_px.outputs[0], r_px2.inputs[0])
    L(px.outputs[0], r_px2.inputs[1])
    clamp = N("ShaderNodeClamp")
    L(r_px2.outputs[0], clamp.inputs["Value"])
    L(rmin.outputs[0], clamp.inputs["Min"])
    L(rmax.outputs[0], clamp.inputs["Max"])
    # adaptive: the metres radius clamped to [Adapt Min M, Adapt Max M].  Both
    # are set from Python (pixel bounds × metres-per-pixel at the distance
    # eye → view pivot), so every tile of one LOD level gets the same radius
    # and the tiles only re-evaluate when the view distance changes, not on
    # every eye move
    aclamp = N("ShaderNodeClamp")
    L(metres_socket, aclamp.inputs["Value"])
    L(amin.outputs[0], aclamp.inputs["Min"])
    L(amax.outputs[0], aclamp.inputs["Max"])
    amix = N("ShaderNodeMix")
    amix.data_type = "FLOAT"
    L(amode.outputs[0], amix.inputs["Factor"])
    L(metres_socket, amix.inputs[2])
    L(aclamp.outputs[0], amix.inputs[3])
    mix = N("ShaderNodeMix")
    mix.data_type = "FLOAT"
    L(mode.outputs[0], mix.inputs["Factor"])
    L(amix.outputs[0], mix.inputs[2])
    L(clamp.outputs[0], mix.inputs[3])
    return mix


def ensure_view_proxy(scene):
    obj = bpy.data.objects.get(VIEW_PROXY)
    if obj is None:
        obj = bpy.data.objects.new(VIEW_PROXY, None)
        obj.empty_display_type = "SPHERE"
        obj.empty_display_size = 0.5
        obj.hide_viewport = True
        obj.hide_render = True
        obj.hide_select = True
        obj["ogc3dtiles_view_proxy"] = True
        ensure_collection(scene).objects.link(obj)
    for name in POINT_GROUPS:
        ng = bpy.data.node_groups.get(name)
        node = ng.nodes.get("Eye Info") if ng else None
        if node is not None and node.inputs["Object"].default_value is not obj:
            node.inputs["Object"].default_value = obj
    return obj


_last_eye = [None]


def update_view_proxy(scene, eye_world, p11, height_px, is_persp):
    """Called every streaming tick (viewport) and on render_pre (camera):
    radius_m = px × dist × 2 / (p11 × H)   →   View Scale = 2 / (p11 × H)."""
    key = (tuple(round(v, 3) for v in eye_world), round(p11, 5), height_px, is_persp)
    if key == _last_eye[0]:
        return
    _last_eye[0] = key
    obj = ensure_view_proxy(scene)
    obj.location = eye_world
    vscale = 2.0 / max(abs(p11) * float(height_px), 1e-6)
    for name in POINT_GROUPS:
        ng = bpy.data.node_groups.get(name)
        if ng is None:
            continue
        for node_name, val in ((VIEW_SCALE_NODE, vscale), (VIEW_PERSP_NODE, 1.0 if is_persp else 0.0)):
            n = ng.nodes.get(node_name)
            if n is not None and abs(n.outputs[0].default_value - val) > 1e-6 * max(abs(val), 1e-9):
                n.outputs[0].default_value = val


def _mod_input_get(mod, identifier):
    """A Geometry Nodes modifier input. Blender 5.3 moved them from ID
    properties to ``mod.properties.inputs.<identifier>.value``."""
    props = getattr(mod, "properties", None)
    if props is not None:
        return getattr(props.inputs, identifier).value
    return mod[identifier]


def _mod_input_set(mod, identifier, value) -> None:
    props = getattr(mod, "properties", None)
    if props is not None:
        getattr(props.inputs, identifier).value = value
    else:
        mod[identifier] = value


def _points_input(mod, ng, name):
    for item in ng.interface.items_tree:
        if getattr(item, "in_out", "") == "INPUT" and item.name == name:
            try:
                return float(_mod_input_get(mod, item.identifier))
            except Exception:          # noqa: BLE001
                return None
    return None


def _set_points_inputs(mod, ng, radius, mat):
    for item in ng.interface.items_tree:
        if getattr(item, "in_out", "") != "INPUT":
            continue
        if item.name == "Material" and mat is not None:
            _mod_input_set(mod, item.identifier, mat)
        elif item.name == "Radius":
            _mod_input_set(mod, item.identifier, float(radius))
    _set_octree_inputs(mod, ng, mod.id_data)        # kept on the object: a group switch brings them along


TILE_GEOMETRY_GROUP = "OGC3D Tile Geometry"
TILE_GEOMETRY_MOD = SHARED_MOD


def ensure_tile_geometry_group():
    """Shared, user-editable Geometry Nodes group applied to every tile when
    'Shared geometry nodes' is on.  Created as a pass-through."""
    ng = bpy.data.node_groups.get(TILE_GEOMETRY_GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(TILE_GEOMETRY_GROUP, "GeometryNodeTree")
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    return _pass_through(ng)


def reset_tile_geometry_group():
    """Back to a pass-through, in place: the tiles' modifiers keep the group."""
    ng = bpy.data.node_groups.get(TILE_GEOMETRY_GROUP)
    if ng is None:
        return ensure_tile_geometry_group()
    ng.nodes.clear()
    return _pass_through(ng)


def _pass_through(ng):
    gi = ng.nodes.new("NodeGroupInput")
    gi.location = (-300, 0)
    go = ng.nodes.new("NodeGroupOutput")
    go.location = (300, 0)
    ng.links.new(gi.outputs[0], go.inputs[0])
    return ng


def apply_tile_geometry(obj) -> bool:
    """Add the shared modifier first in the stack (before the Points display)."""
    if obj is None or obj.type != "MESH" or obj.modifiers.get(TILE_GEOMETRY_MOD) is not None:
        return False
    mod = obj.modifiers.new(TILE_GEOMETRY_MOD, "NODES")
    mod.node_group = ensure_tile_geometry_group()
    if len(obj.modifiers) > 1:                       # nothing to move on a mesh tile without another modifier
        # ``modifiers.move`` first: the operator took 15 to 45 ms per tile with hundreds of tiles in the scene
        # (it was called for every tile, 16 ms of a tile's build, and switching the option on with 760 tiles
        # loaded took 36 s)
        try:
            obj.modifiers.move(len(obj.modifiers) - 1, 0)
        except Exception:                            # noqa: BLE001
            try:
                with bpy.context.temp_override(object=obj):
                    bpy.ops.object.modifier_move_to_index(modifier=mod.name, index=0)
            except Exception:                        # noqa: BLE001
                pass
    return True


def remove_tile_geometry(obj) -> bool:
    mod = obj.modifiers.get(TILE_GEOMETRY_MOD) if obj is not None and obj.type == "MESH" else None
    if mod is None:
        return False
    obj.modifiers.remove(mod)
    return True


def tile_mesh_objects():
    from ..materials import _is_tile_object
    for o in bpy.data.objects:
        if o.type == "MESH" and o.data is not None and _is_tile_object(o):
            yield o


def set_tile_geometry(enabled: bool) -> int:
    """The Shared geometry nodes modifier on every tile, or off them. A tile from the pool that the eye hides
    gets it switched off, as the pool's own (_mods_shown): it is evaluated when the tile is shown."""
    n = 0
    layers = _layers()
    for o in list(tile_mesh_objects()):
        done = bool(apply_tile_geometry(o) if enabled else remove_tile_geometry(o))
        n += done
        if done and enabled and POOL_KEY in o and not o.hide_viewport:
            for vl in layers:
                try:
                    if o.hide_get(view_layer=vl):
                        o.modifiers[SHARED_MOD].show_viewport = False
                        break
                except RuntimeError:                 # not in that view layer
                    pass
    return n


def _new_tile_hooks(scene, objs, mats, root=None):
    """Per-scene toggles that every newly built tile must honour. ``root``: the tileset's root, when the tile
    is not parented to it (a pool tile under its dataset's Empty)."""
    props = scene.ogc3dtiles
    if getattr(props, "clip_materials", False):
        from ..materials import apply_clip
        for m in mats:
            apply_clip(m)
    by_column = getattr(props, "meta_source", "COLUMN") == "COLUMN"
    if getattr(props, "read_metadata", False) or (not by_column and getattr(props, "meta_color", False)):
        from ..materials import apply_metadata, new_tiles_color, sync_metadata
        if by_column:
            sync_metadata(scene)
        else:
            new_tiles_color(scene, objs)
        if getattr(props, "meta_color", False):
            for m in mats:
                apply_metadata(m)
    if getattr(props, "voxel_display", "") == "PROJECT":
        from ..voxel_lookup import apply_material
        for m in mats:
            apply_material(m)
    from ..materials import apply_backface, set_shadeless
    for m in mats:
        apply_backface(m, getattr(props, "backface_mode", "DOUBLE"))
        if getattr(props, "shadeless", False):
            set_shadeless(m, True)
    if getattr(props, "tile_geometry", False):
        for o in objs:
            apply_tile_geometry(o)
    from ..clip_nodes import CFG_PROP, _cfg, apply_to_tile
    for o in objs:
        if o is not None and o.parent is not None and CFG_PROP in o.parent:
            apply_to_tile(o)
        elif o is not None and root is not None and CFG_PROP in root:
            apply_to_tile(o, _cfg(root))


INSTANCES_GROUP = "OGC3D Instances"
INSTANCES_MOD = "Instances"
INSTANCES_PROP = "ogc3d_instances"       # on an instanced tile: the name of its points object
INSTANCE_MATRIX_ATTR = "ogc3d_instance"   # 4 x 4 matrix per point of that object
INSTANCES_PARTS_GROUP = "OGC3D Instances (parts)"
INSTANCE_PART_ATTR = "ogc3d_part"        # a tile of several parts: each vertex's part, and each instance's


def instances_nodegroup():
    """Shared Geometry Nodes group of instanced tiles (EXT_mesh_gpu_instancing): the tile's mesh once on each
    point of its points object, transformed by the point's matrix, which also carries its translation. The
    points' attributes (feature id, metadata columns) go to the instances; ``Realize`` makes real geometry of
    them, for a shader to read those as it reads a mesh's own (the Geometry lookup of an Attribute node does not
    see instance attributes)."""
    ng = bpy.data.node_groups.get(INSTANCES_GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(INSTANCES_GROUP, "GeometryNodeTree")
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Points", in_out="INPUT", socket_type="NodeSocketObject")
    ng.interface.new_socket("Realize", in_out="INPUT", socket_type="NodeSocketBool")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N, L = ng.nodes.new, ng.links.new
    gi, go = N("NodeGroupInput"), N("NodeGroupOutput")
    info = N("GeometryNodeObjectInfo")
    info.transform_space = "ORIGINAL"              # the points as stored: the tile's own space
    iop = N("GeometryNodeInstanceOnPoints")
    put = N("GeometryNodeSetInstanceTransform")
    mat = N("GeometryNodeInputNamedAttribute")
    mat.data_type = "FLOAT4X4"
    mat.inputs["Name"].default_value = INSTANCE_MATRIX_ATTR
    real = N("GeometryNodeRealizeInstances")
    L(gi.outputs["Points"], info.inputs["Object"])
    L(info.outputs["Geometry"], iop.inputs["Points"])
    L(gi.outputs["Geometry"], iop.inputs["Instance"])
    L(iop.outputs["Instances"], put.inputs["Instances"])
    L(mat.outputs["Attribute"], put.inputs["Transform"])
    L(put.outputs["Instances"], real.inputs["Geometry"])
    L(gi.outputs["Realize"], real.inputs["Selection"])
    L(real.outputs["Geometry"], go.inputs["Geometry"])
    for i, n in enumerate((gi, info, iop, mat, put, real, go)):
        n.location = (200.0 * i - 600.0, 0.0)
    return ng


def instances_parts_nodegroup():
    """``instances_nodegroup`` for a tile of several parts (several instanced nodes, or instanced and plain
    ones: native_mesh ``instance_parts``): Split to Instances cuts the tile's mesh into its parts by the
    vertices' part, and Instance on Points picks for each point the part its own part attribute names."""
    ng = bpy.data.node_groups.get(INSTANCES_PARTS_GROUP)
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new(INSTANCES_PARTS_GROUP, "GeometryNodeTree")
    ng.is_modifier = True
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Points", in_out="INPUT", socket_type="NodeSocketObject")
    ng.interface.new_socket("Realize", in_out="INPUT", socket_type="NodeSocketBool")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N, L = ng.nodes.new, ng.links.new
    gi, go = N("NodeGroupInput"), N("NodeGroupOutput")
    info = N("GeometryNodeObjectInfo")
    info.transform_space = "ORIGINAL"
    part_v = N("GeometryNodeInputNamedAttribute")
    part_v.data_type = "INT"
    part_v.inputs["Name"].default_value = INSTANCE_PART_ATTR
    split = N("GeometryNodeSplitToInstances")
    split.domain = "POINT"
    part_p = N("GeometryNodeInputNamedAttribute")
    part_p.data_type = "INT"
    part_p.inputs["Name"].default_value = INSTANCE_PART_ATTR
    iop = N("GeometryNodeInstanceOnPoints")
    iop.inputs["Pick Instance"].default_value = True
    put = N("GeometryNodeSetInstanceTransform")
    mat = N("GeometryNodeInputNamedAttribute")
    mat.data_type = "FLOAT4X4"
    mat.inputs["Name"].default_value = INSTANCE_MATRIX_ATTR
    real = N("GeometryNodeRealizeInstances")
    L(gi.outputs["Points"], info.inputs["Object"])
    L(gi.outputs["Geometry"], split.inputs["Geometry"])
    L(part_v.outputs["Attribute"], split.inputs["Group ID"])
    L(info.outputs["Geometry"], iop.inputs["Points"])
    L(split.outputs["Instances"], iop.inputs["Instance"])
    L(part_p.outputs["Attribute"], iop.inputs["Instance Index"])
    L(iop.outputs["Instances"], put.inputs["Instances"])
    L(mat.outputs["Attribute"], put.inputs["Transform"])
    L(put.outputs["Instances"], real.inputs["Geometry"])
    L(gi.outputs["Realize"], real.inputs["Selection"])
    L(real.outputs["Geometry"], go.inputs["Geometry"])
    for i, n in enumerate((gi, part_v, split, info, part_p, iop, mat, put, real, go)):
        n.location = (200.0 * i - 900.0, 0.0)
    return ng


def add_instances(obj, payload, key, scene) -> list:
    """Draw an instanced tile's mesh once per instance: a points object (a mesh of loose vertices, in no
    collection, like the add-on's demo objects) holds each instance's matrix, in the tile object's space, and
    its features; an Instances modifier (``instances_nodegroup``) puts the tile's mesh on each point. The tile
    keeps one copy of its mesh whatever the count. Returns the names of the data made, for the tile's record."""
    import numpy as np
    X = np.ascontiguousarray(payload["instance_matrices"], dtype=np.float32)
    n = len(X)
    me = bpy.data.meshes.new(_short_name(key) + ".instances")
    me.vertices.add(n)
    co = np.ascontiguousarray(X[:, :3, 3])
    _fill(me, "position", "vector", co.ravel(), lambda: me.vertices.foreach_set("co", co.ravel()))
    # a matrix attribute is stored column after column
    me.attributes.new(INSTANCE_MATRIX_ATTR, "FLOAT4X4", "POINT").data.foreach_set(
        "value", np.ascontiguousarray(X.transpose(0, 2, 1)).ravel())
    feats = payload.get("instance_features")
    if feats:
        _add_feature_attributes(me, feats, scene)
    parts = payload.get("instance_part")
    if parts is not None:                             # several parts: which one each instance draws
        me.attributes.new(INSTANCE_PART_ATTR, "INT", "POINT").data.foreach_set(
            "value", np.ascontiguousarray(parts, dtype=np.int32))
        obj.data.attributes.new(INSTANCE_PART_ATTR, "INT", "POINT").data.foreach_set(
            "value", np.ascontiguousarray(payload["vertex_part"], dtype=np.int32))
    pts = bpy.data.objects.new(me.name, me)
    obj[INSTANCES_PROP] = pts.name
    try:
        ng = instances_nodegroup() if parts is None else instances_parts_nodegroup()
        mod = obj.modifiers.new(INSTANCES_MOD, "NODES")
        mod.node_group = ng
        if len(obj.modifiers) > 1:                    # first: what comes after works on every instance
            obj.modifiers.move(len(obj.modifiers) - 1, 0)
        for item in ng.interface.items_tree:
            if getattr(item, "in_out", "") != "INPUT":
                continue
            if item.name == "Points":
                _mod_input_set(mod, item.identifier, pts)
            elif item.name == "Realize":
                _mod_input_set(mod, item.identifier, bool(feats))
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] instances modifier failed: {e}")
    return [me.name]


def realize_instances(objs, on: bool) -> list:
    """Switch the Realize input of the Instances modifier of these tiles (for Freeze, which copies meshes, and
    a mesh has no instances). Returns the tiles whose input changed."""
    changed = []
    for o in objs:
        mod = o.modifiers.get(INSTANCES_MOD) if o.type == "MESH" else None
        if mod is None or mod.node_group is None:
            continue
        for item in mod.node_group.interface.items_tree:
            if getattr(item, "in_out", "") == "INPUT" and item.name == "Realize":
                if bool(_mod_input_get(mod, item.identifier)) != on:
                    _mod_input_set(mod, item.identifier, on)
                    changed.append(o)
    return changed


def feature_mesh(o):
    """The mesh that holds a tile's feature ids and metadata columns: its own, or for an instanced tile its
    points' mesh (features per instance), or its own again when its features are per vertex."""
    name = o.get(INSTANCES_PROP) if INSTANCES_PROP in o else None
    pts = bpy.data.objects.get(name) if name else None
    if pts is not None and pts.data is not None:
        from ..tileset.feature_meta import FEATURE_ID_ATTR
        if pts.data.attributes.get(FEATURE_ID_ATTR) is not None:
            return pts.data
    return o.data


def _add_points_modifier(obj, radius: float = 0.04, mesh_mode=False):
    try:
        display = _display_mode(mesh_mode)
        created = bpy.data.node_groups.get(_GROUP_FOR_MODE[display]) is None
        ng = _points_nodegroup(display)
        if created:
            apply_point_radius(bpy.context.scene)     # push the panel values into the new group
        mod = obj.modifiers.new("Points", "NODES")
        mod.node_group = ng
        obj["point_radius"] = float(radius)
        mat = obj.data.materials[0] if obj.data.materials else None
        _set_points_inputs(mod, ng, radius, mat)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] points modifier failed: {e}")


def apply_point_display(mode: str) -> int:
    """Switch every point tile between the point / tetrahedra / disc groups
    (Gaussian splat tiles keep their own group)."""
    ng = _points_nodegroup(_display_mode(mode))
    n = 0
    for o in bpy.data.objects:
        mod = o.modifiers.get("Points") if o.type == "MESH" else None
        if mod is None or mod.type != "NODES" or mod.node_group is ng or o.get("splats") or o.get("ogc3d_xray"):
            continue
        mod.node_group = ng
        mat = o.data.materials[0] if o.data.materials else None
        if mat is not None:
            _ensure_instancer_color(mat)
            set_point_lit(mat)
        _set_points_inputs(mod, ng, o.get("point_radius", 0.05), mat)
        o.update_tag()
        n += 1
    sync_point_mods()
    return n


def apply_point_scale(scale: float) -> None:
    for name in POINT_GROUPS:
        ng = bpy.data.node_groups.get(name)
        node = ng.nodes.get(POINT_SCALE_NODE) if ng else None
        if node is not None:
            put(node.outputs[0], "default_value", float(scale))


SINGLE_PROP = "ogc3d_single"            # on a tile made of one object: it has no children to look for
_OBJECTS: dict = {}                     # name -> object, see tile_object


def tile_object(name: str):
    """``bpy.data.objects.get(name)``, remembered. Blender finds a name by going through the objects of the
    file one by one (12 to 25 us with 1,000 to 2,000 objects), and the streaming step asks for a tile by its
    name six times while it builds it and once each time it shows or hides it. An object that was removed
    raises ReferenceError when read, and one that was renamed no longer has the name: both are looked up again."""
    o = _OBJECTS.get(name)
    if o is not None:
        try:
            if o.name == name:
                return o
        except ReferenceError:
            pass
    o = bpy.data.objects.get(name) if name else None
    if o is None:
        _OBJECTS.pop(name, None)
    else:
        _OBJECTS[name] = o
    return o


def tile_root(obj):
    """A tile's tileset root: its parent, or its parent's parent when the tile is under a dataset's Empty (a
    tileset of tilesets, a tileset with nested tilesets). Never the Globe Empty, which is above the roots."""
    p = obj.parent
    if p is not None and not p.get("ogc3dtiles_root") and p.parent is not None and p.parent.get("ogc3dtiles_root"):
        return p.parent
    return p


def tileset_tiles(root) -> list:
    """The tile objects of a tileset: under its root, or under a dataset's Empty that is (one pass over the
    file's objects; ``root.children`` is such a pass too, and misses the second kind)."""
    out = []
    for o in bpy.data.objects:
        p = o.parent
        if p is not None and "tile_url" in o and (p == root or p.parent == root):
            out.append(o)
    return out


def tile_family(holder) -> list:
    """A tile's holder and its descendants. Blender's ``children_recursive`` goes through every object of the
    file at each call (6% of the streaming tick with 750 objects); a tile built from a payload is one object."""
    if holder.get(SINGLE_PROP):
        return [holder]
    return [holder, *holder.children_recursive]


# ── tile visibility ──────────────────────────────────────────────────────────
# ``hide_viewport`` takes an object out of the depsgraph: each write of it (and of ``hide_render``) makes
# Blender build the relations of the whole scene again at its next update, 113 ms with 1,000 tiles shown
# (Blender 5.3, in a window). The eye of the outliner (``Object.hide_set``) only flips a flag of the view
# layer: 10 ms. So a mesh tile without modifiers is hidden by the eye, on every view layer of the scene.
#   Objects with modifiers (splats, shared geometry nodes, points and clipped tiles built the long way) keep
# ``hide_viewport``: hidden by the eye they stay evaluated, and their nodes follow the view. A tile from the
# pool is hidden by the eye whatever its modifiers, which are the pool's own (POOL_MODS).
#   Renders do not look at the eye. ``hide_render`` still follows each tile, but late: the changes are kept
# (``_render_pending``) and written together by ``flush_render_visibility`` (one rebuild): when a step
# rebuilds the relations anyway, once the streams have settled, before a save, at Stop, and at once while a
# render waits for its tiles (RENDER_NOW).
#   Alt+H shows every object hidden by the eye: ``audit_hidden`` (from the streaming step) hides the tiles
# again.
RENDER_NOW = [False]          # a render is waiting for tiles, or no window: hide_render is written at once
REBUILD_DUE = [False]         # this step made or removed objects: Blender rebuilds its relations anyway
_render_pending: dict = {}    # object name -> the hide_render it is owed
RENDER_PENDING_SINCE = [0.0]  # monotonic time of the oldest change kept back


def _layers() -> list:
    try:
        return list(bpy.context.scene.view_layers)
    except (AttributeError, RuntimeError):
        return []


def _set_hidden(o, hidden: bool, layers=None, now: bool = False, render: bool = True) -> None:
    """Hide or show one tile object (see "tile visibility"). ``now``: hide_render at once; ``render`` false:
    hide_render left as it is (a pool object without a tile: an empty mesh renders nothing)."""
    fast = _fast("eye")
    eye = hidden and fast and eye_ok(o)
    if len(o.modifiers) and (POOL_KEY in o or POOL_PROP in o):       # (also with the pool preference turned off
        _mods_shown(o, not (eye and POINT_MODS_FOLLOW[0]), not eye)   # mid-stream: shown, its modifiers are on)
    on_a_layer = False
    for vl in ((_layers() if layers is None else layers) if fast or not hidden else ()):   # showing: an eye left by
        # the pool preference turned off mid-stream is cleared too
        try:
            if o.hide_get(view_layer=vl) != eye:
                o.hide_set(eye, view_layer=vl)
            on_a_layer = True
        except RuntimeError:                         # not in that view layer (an excluded collection)
            pass
    # hidden with hide_viewport already (a parked tile, see ui "parking"): it stays out of the depsgraph
    slow = hidden and (not (eye and on_a_layer) or o.hide_viewport)
    wrote = o.hide_viewport != slow
    if wrote:
        o.hide_viewport = slow
        REBUILD_DUE[0] = True
    if o.hide_render == hidden or not (render or slow):
        _render_pending.pop(o.name, None)
    elif now or wrote or slow or RENDER_NOW[0] or not fast:
        o.hide_render = hidden
        REBUILD_DUE[0] = True
        _render_pending.pop(o.name, None)
    else:
        if not _render_pending:
            RENDER_PENDING_SINCE[0] = time.monotonic()
        _render_pending[o.name] = hidden


def tile_hidden(o) -> bool:
    """Hidden as the stream hides tiles: ``hide_viewport``, or the eye (on the context's view layer)."""
    if o.hide_viewport:
        return True
    try:
        return bool(o.hide_get())
    except RuntimeError:                             # not in the view layer
        return True


def set_tile_visible(holder_name: str, visible: bool) -> None:
    holder = tile_object(holder_name)
    if holder is None:
        return
    layers = _layers()
    for o in tile_family(holder):
        _set_hidden(o, not visible, layers)


def render_visibility_pending() -> int:
    return len(_render_pending)


def flush_render_visibility() -> int:
    """Write the hide_render changes that were kept (one relations rebuild for all of them)."""
    n = 0
    for name, hidden in list(_render_pending.items()):
        o = tile_object(name)                        # (objects.get goes through the list: 12 ms for a flush over Rome)
        if o is not None and o.hide_render != hidden:
            o.hide_render = hidden
            n += 1
    _render_pending.clear()
    return n


def audit_hidden(holder_names) -> int:
    """Tiles that must be hidden and are shown (Alt+H, a view layer added since): hidden again."""
    layers = _layers()
    n = 0
    for name in holder_names:
        holder = tile_object(name)
        if holder is None:
            continue
        for o in tile_family(holder):
            if not o.hide_viewport:
                shown = False
                for vl in layers:
                    try:
                        if not o.hide_get(view_layer=vl):
                            shown = True
                            break
                    except RuntimeError:             # a view layer that excludes the tileset collection
                        pass
                if shown:
                    _set_hidden(o, True, layers)
                    n += 1
    return n


def _forget_file(_dummy=None):
    """Another file was loaded: the names kept here were its objects'."""
    _POOL.clear()
    _RESERVE.clear()
    _render_pending.clear()
    _OBJECTS.clear()
    del _placeholder[1:]


def _forget_objects(*_args):
    _OBJECTS.clear()


def park_eye_hidden() -> int:
    """Tiles hidden by the eye get ``hide_viewport`` instead (one relations rebuild), so that Alt+H, once
    no stream undoes it, does not show every level of detail and every waiting pool object: at Stop and
    in a saved file."""
    vl_list = _layers()
    n = 0
    for o in bpy.data.objects:
        if o.hide_viewport or not ("tile_url" in o or POOL_PROP in o):
            continue
        for vl in vl_list:
            try:
                if o.hide_get(view_layer=vl):
                    o.hide_viewport = True
                    o.hide_set(False, view_layer=vl)
                    if len(o.modifiers):             # a point tile's, switched off with the eye: back on, the
                        _mods_shown(o, True, True)   # object is out of the depsgraph now
                    n += 1
                    break
            except RuntimeError:
                pass
    return n


def _save_pre(_dummy=None):
    """A file saved while streaming: its tiles render as the viewport shows them, and hidden ones stay out of
    Alt+H (they keep hide_viewport until the stream shows them again)."""
    try:
        flush_render_visibility()
        park_eye_hidden()
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] render visibility: {e}")


def remove_tiles(records, extra_objects=()) -> int:
    """Delete tile objects (and their descendants) plus the data they created,
    in one ``bpy.data.batch_remove``.  Removing IDs one by one is quadratic:
    every ``objects.remove(do_unlink=True)`` and ``children_recursive``
    scans all objects of the file, which froze Blender for seconds when a
    stream with ~1000 tiles was torn down.  ``records``: (holder name,
    data names) pairs."""
    objs = bpy.data.objects
    roots = [o for o in (tile_object(h) for h, _d in records if h) if o is not None]
    roots += [o for o in extra_objects if o is not None]
    if not roots and not any(d for _h, d in records):
        return 0
    ids, seen = [], set()

    def add(idb):
        if idb is not None and idb.as_pointer() not in seen:
            seen.add(idb.as_pointer())
            ids.append(idb)

    if roots:
        children = {}
        for o in (objs if any(not r.get(SINGLE_PROP) for r in roots) else ()):   # one scan for the whole batch
            if o.parent is not None:
                children.setdefault(o.parent.as_pointer(), []).append(o)
        stack = list(roots)
        while stack:
            o = stack.pop()
            add(o)
            stack.extend(children.get(o.as_pointer(), ()))
            pts = objs.get(o.get(INSTANCES_PROP, "")) if INSTANCES_PROP in o else None
            if pts is not None:                      # an instanced tile's points: in no collection, only its own
                add(pts)
                add(pts.data)
    from ..materials import TEXEL_NODE
    # a tile's data, reached from its objects: looking each name up in every kind of data goes through the
    # whole file for each (with 2,000 tiles loaded, 600 tiles took 0.77 s to remove; 300 ms per call on average)
    wanted = {n for _h, data_names in records for n in data_names}
    for o in list(ids) if wanted else ():
        d = getattr(o, "data", None)
        if d is None:
            continue
        if d.name in wanted:
            wanted.discard(d.name)
            add(d)
        for m in getattr(d, "materials", ()):
            if m is None or m.name not in wanted:
                continue
            wanted.discard(m.name)
            add(m)
            for node in (m.node_tree.nodes if m.node_tree is not None else ()):
                im = getattr(node, "image", None) if node.type == "TEX_IMAGE" else None
                if im is not None and (im.name in wanted or node.name == TEXEL_NODE):
                    wanted.discard(im.name)
                    add(im)
    for _h, data_names in records:
        for n in data_names:
            if n not in wanted:                      # found above
                continue
            for store in (bpy.data.meshes, bpy.data.volumes, bpy.data.materials, bpy.data.images):
                d = store.get(n)
                if d is not None:
                    add(d)
                    if store is bpy.data.materials and d.node_tree is not None:    # its property texture image
                        tx = d.node_tree.nodes.get(TEXEL_NODE)
                        if tx is not None and tx.image is not None:
                            add(tx.image)
                    break
    if ids:
        for o in roots:
            _render_pending.pop(o.name, None)
            _OBJECTS.pop(o.name, None)
        bpy.data.batch_remove(ids)
        REBUILD_DUE[0] = True
    return len(roots)


def tile_data_names(o) -> list:
    """The names of a tile object's own data, as its record keeps them: its mesh, its materials, and the
    images of its own texture nodes (not the overlay rasters, which other tiles share)."""
    out = []
    me = o.data if o.type == "MESH" else None
    if me is None:
        return out
    out.append(me.name)
    own = {TILE_TEX, *MAP_NODE.values()}
    for m in me.materials:
        if m is None:
            continue
        out.append(m.name)
        for node in (m.node_tree.nodes if m.node_tree is not None else ()):
            if node.type == "TEX_IMAGE" and node.name in own and node.image is not None:
                out.append(node.image.name)
    return out


def remove_tile(holder_name: str, data_names: List[str]) -> None:
    remove_tiles([(holder_name, data_names)])


def import_gltf_bytes(glb_data: bytes, tile: Tile, scene: bpy.types.Scene,
                      transform_matrix=None) -> Optional[str]:
    """Legacy entry point (bytes → temp file → import under a root)."""
    import tempfile

    from ..tileset.traversal import build_ecef_to_enu_matrix
    if not glb_data:
        return None
    props = scene.ogc3dtiles
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".glb", prefix="tile_")
    tmp.write(glb_data)
    tmp.close()
    try:
        root = ensure_root_empty(scene, "3D Tiles Root")
        enu = build_ecef_to_enu_matrix(*origin_lla(props))
        m = tile_world_matrix(tile.transform, None, enu)
        r = import_glb_file(tmp.name, tile.content_uri or "tile", scene, root, m, hidden=False)
        return r[0] if r else None
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def _short_name(url: str) -> str:
    name = url.split("?", 1)[0].rstrip("/").split("/")[-1] or "tile"
    return ("t_" + name)[:60]


def _render_pre(scene, _depsgraph=None, cam=None):
    """Rendering: the eye is the scene camera (or ``cam``, the evaluated one of a command-line render),
    pixels are the render height."""
    try:
        import threading
        if _render_pending and threading.current_thread() is threading.main_thread():
            flush_render_visibility()       # F12 calls this on the render job's thread, where nothing is written
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] render visibility: {e}")
    try:
        cam = cam or scene.camera
        if cam is None:
            return
        props = scene.ogc3dtiles
        import math
        h = max(int(scene.render.resolution_y * scene.render.resolution_percentage / 100), 1)
        data = cam.data
        if data.type == "ORTHO":
            p11 = 2.0 / max(data.ortho_scale, 1e-6)
            persp = False
        else:
            p11 = 1.0 / math.tan(data.angle_y / 2.0)
            persp = True
        eye = tuple(cam.matrix_world.translation)
        mode = props.point_radius_mode
        if mode == "SCREEN" and bpy.data.objects.get(VIEW_PROXY) is not None:
            update_view_proxy(scene, eye, p11, h, persp)
        elif mode == "ADAPTIVE":
            update_adaptive(scene, point_tiles_distance(scene, eye) if persp else 1.0, p11, h, force=True)
        if getattr(props, "point_display", "") == "DISCS":
            update_view_dir(tuple(cam.matrix_world.col[2].xyz), force=True)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] render view update failed: {e}")


def _upgrade_points_groups(_dummy=None):
    """Files saved with older point groups get the current nodes on load."""
    try:
        for display, name in _GROUP_FOR_MODE.items():
            if bpy.data.node_groups.get(name) is not None:
                _points_nodegroup(display)
        # point colours were wired to Emission (unlit) before: the scene's lights now shade them
        for o in bpy.data.objects:
            if o.type == "MESH" and o.modifiers.get("Points") is not None and not o.get("splats"):
                for mat in o.data.materials:
                    set_point_lit(mat)
        if bpy.data.objects.get(VIEW_PROXY) is not None:
            ensure_view_proxy(bpy.context.scene)
    except Exception as e:                           # noqa: BLE001
        print(f"[3DTiles] points group upgrade failed: {e}")


def pack_generated(_dummy=None):
    """save_pre: the float images the add-on makes (property textures, the terrain blending coverage) are
    packed now, so the .blend keeps them. Packing encodes the image: it was done at each tile build and
    each coverage rebuild, on the main thread."""
    from ..materials import TEXEL_NODE
    for img in bpy.data.images:
        if (img.source == "GENERATED" and not img.packed_file and img.users
                and (img.name.startswith(TEXEL_NODE) or img.name.startswith("OGC3D Blend"))):
            try:
                img.pack()
            except Exception as e:                   # noqa: BLE001
                print(f"[3DTiles] pack {img.name}: {e}")


def register():
    handlers = getattr(getattr(bpy, "app", None), "handlers", None)
    if handlers is not None:
        if not any(getattr(h, "__name__", "") == "pack_generated" for h in handlers.save_pre):
            handlers.save_pre.append(handlers.persistent(pack_generated))
        if not any(getattr(h, "__name__", "") == "_save_pre" for h in handlers.save_pre):
            handlers.save_pre.append(handlers.persistent(_save_pre))
        # @persistent: handlers without it are dropped when a .blend is loaded
        if not any(getattr(h, "__name__", "") == "_render_pre" for h in handlers.render_pre):
            handlers.render_pre.append(handlers.persistent(_render_pre))
        if not any(getattr(h, "__name__", "") == "_upgrade_points_groups" for h in handlers.load_post):
            handlers.load_post.append(handlers.persistent(_upgrade_points_groups))
        if not any(getattr(h, "__name__", "") == "_forget_file" for h in handlers.load_post):
            handlers.load_post.append(handlers.persistent(_forget_file))
        for hl in (handlers.undo_post, handlers.redo_post):     # an undo makes the file's objects anew
            if not any(getattr(h, "__name__", "") == "_forget_objects" for h in hl):
                hl.append(handlers.persistent(_forget_objects))
    _register_rest()


def _register_rest():
    pass


def unregister():
    handlers = getattr(getattr(bpy, "app", None), "handlers", None)
    if handlers is not None:
        for h in list(handlers.render_pre):
            if getattr(h, "__name__", "") == "_render_pre":
                handlers.render_pre.remove(h)
        for h in list(handlers.save_pre):
            if getattr(h, "__name__", "") in ("pack_generated", "_save_pre"):
                handlers.save_pre.remove(h)
        for h in list(handlers.load_post):
            if getattr(h, "__name__", "") in ("_upgrade_points_groups", "_forget_file"):
                handlers.load_post.remove(h)
        for hl in (handlers.undo_post, handlers.redo_post):
            for h in list(hl):
                if getattr(h, "__name__", "") == "_forget_objects":
                    hl.remove(h)
    _unregister_rest()


def _unregister_rest():
    pass
