"""Native Tile Helpers: the per-tile worker kernels in C (no bpy; worker threads).

``native/tilekern.c`` (built for every platform by ``scripts/build_tile_native.py``, shipped in
``tileset/native_lib/<platform>/``) does what these numpy functions do, ~3x faster per tile and without the GIL:

* ``weld.plan`` (no vertex colours): the shared vertices,
* ``seam_normals.corner_normals``: the corner normals across seams,
* ``mesh_arrays.edges_of``: the edges and corner edges,
* ``native_mesh.pixels_rgba``: decoded pixels as Blender image floats.

The library is plain C with no dependencies (not a Python extension: one build per platform serves every Python),
loaded with ``ctypes.CDLL``, which releases the GIL for the duration of each call; the kernels are pure, so any
number of cesium-native load threads run them at once. Only the cesium-native backend uses them: the tile is
prepared inside ``use()`` (``native_mesh.extract_mesh_payload``); the Python backend's tiles keep numpy.

Fallback to numpy, always: when the preference is off, when there is no library for this platform, when it does
not load, when its version is not ours, or when the self-check (each kernel on a small fixed tile, compared with
numpy) fails. ``STATE`` says which, for the Developer preferences. Weld, edges and pixels are bit-identical to
numpy; seam normals agree within one 1/32767 quantisation step (float32 sums in another order), checked under
0.05 degrees.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import platform
import sys
import threading

import numpy as np

LIB_VERSION = 1
NORMAL_TOL_DEG = 0.05            # self-check tolerance for the seam normals (the quantisation step is ~0.0035 deg)
CONFIG = {"enabled": False}
STATE = {"loaded": False, "path": None, "error": None, "platform": None}
_lib = [None]
_tls = threading.local()
_load_lock = threading.Lock()
_P = ctypes.c_void_p
_I = ctypes.c_int64


def platform_tag():
    """Blender's platform name for this machine (the extension manifest's), or None."""
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else ("x64" if m in ("x86_64", "amd64") else m)
    if sys.platform.startswith("linux"):
        return f"linux-{arch}"
    if sys.platform == "darwin":
        return f"macos-{arch}"
    if sys.platform == "win32":
        return f"windows-{arch}"
    return None


def library_path():
    tag = platform_tag()
    if tag is None:
        return None
    name = {"linux": "libtilekern.so", "macos": "libtilekern.dylib", "windows": "tilekern.dll"}[tag.split("-")[0]]
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "native_lib", tag, name)


def _bind(lib):
    lib.tk_version.restype = ctypes.c_int
    lib.tk_version.argtypes = []
    lib.tk_weld_scratch.restype = _I
    lib.tk_weld_scratch.argtypes = [_I]
    lib.tk_weld.restype = _I
    lib.tk_weld.argtypes = [_P, _I, _P, _I, _P, _P, _P, _P, _P]
    lib.tk_seam_scratch.restype = _I
    lib.tk_seam_scratch.argtypes = [_I, _I]
    lib.tk_seam_normals.restype = None
    lib.tk_seam_normals.argtypes = [_P, _I, _P, _I, ctypes.c_float, _P, _P]
    lib.tk_edges_scratch.restype = _I
    lib.tk_edges_scratch.argtypes = [_I, _I]
    lib.tk_edges.restype = _I
    lib.tk_edges.argtypes = [_P, _I, _I, _P, _P, _P]
    lib.tk_pixels.restype = None
    lib.tk_pixels.argtypes = [_P, _I, _I, _I, _P]


def load(force: bool = False) -> bool:
    """Load the library and self-check it (once; ``force`` again). True when the kernels are usable."""
    with _load_lock:
        if STATE["path"] is not None and not force:
            return STATE["loaded"]
        _lib[0] = None
        STATE.update(loaded=False, error=None, platform=platform_tag(), path=library_path() or "")
        path = STATE["path"]
        if not path or not os.path.isfile(path):
            STATE["error"] = f"no library for {STATE['platform']}"
            return False
        try:
            lib = ctypes.CDLL(path)                       # CDLL (not PyDLL): calls release the GIL
            _bind(lib)
            v = int(lib.tk_version())
            if v != LIB_VERSION:
                raise RuntimeError(f"library version {v}, expected {LIB_VERSION}")
            _lib[0] = lib
            err = self_check()
            if err:
                raise RuntimeError("self-check: " + err)
        except Exception as e:                             # noqa: BLE001
            _lib[0] = None
            STATE["error"] = f"{type(e).__name__}: {e}"
            print(f"[3DTiles] Native Tile Helpers unavailable, using numpy ({STATE['error']})")
            return False
        STATE["loaded"] = True
        return True


def configure(enabled: bool) -> bool:
    """Main thread, at Start: the "Native Tile Helpers" preference. Returns whether they are in use."""
    CONFIG["enabled"] = bool(enabled) and load()
    return CONFIG["enabled"]


@contextlib.contextmanager
def use():
    """The cesium-native tile being prepared on this thread may use the kernels (see the module docstring)."""
    prev = getattr(_tls, "on", False)
    _tls.on = True
    try:
        yield
    finally:
        _tls.on = prev


def on() -> bool:
    return CONFIG["enabled"] and _lib[0] is not None and getattr(_tls, "on", False)


def _ptr(a):
    return a.ctypes.data


# ── the kernels (same signatures and results as the numpy functions they stand for) ───────────────────────
def weld_plan(V, F):
    """``weld.plan(V, F)`` without vertex colours: (kept-face mask, rep, faces on the shared vertices, mergeable)."""
    lib = _lib[0]
    V = np.ascontiguousarray(np.asarray(V, np.float32).reshape(-1, 3))
    F = np.ascontiguousarray(np.asarray(F).reshape(-1, 3), np.int32)
    n_v, n_f = len(V), len(F)
    keep = np.empty(n_f, np.uint8)
    rep = np.empty(n_v, np.int32)
    wf = np.empty((n_f, 3), np.int32)
    nk = ctypes.c_int64(0)
    scratch = np.empty(int(lib.tk_weld_scratch(n_v)), np.int32)
    n_rep = int(lib.tk_weld(_ptr(V), n_v, _ptr(F), n_f, _ptr(keep), _ptr(rep), _ptr(wf), ctypes.addressof(nk),
                            _ptr(scratch)))
    return keep.view(bool), rep[:n_rep].copy(), wf[:nk.value].copy(), np.ones(n_v, bool)


def corner_normals(V, F, sharp_deg):
    """``seam_normals.corner_normals``: (F*3, 3) float32."""
    lib = _lib[0]
    V = np.ascontiguousarray(np.asarray(V, np.float32).reshape(-1, 3))
    F = np.ascontiguousarray(np.asarray(F).reshape(-1, 3), np.int32)
    out = np.zeros((F.size, 3), np.float32)
    if not F.size:
        return out
    scratch = np.empty(int(lib.tk_seam_scratch(len(V), len(F))), np.uint8)
    cos = float(np.float32(np.cos(np.radians(sharp_deg))))
    lib.tk_seam_normals(_ptr(V), len(V), _ptr(F), len(F), cos, _ptr(out), _ptr(scratch))
    return out


def edges_of(corner_vert, n_f):
    """``mesh_arrays.edges_of``: (edge_verts (E, 2) int32, corner_edge (n_f*3,) int32)."""
    lib = _lib[0]
    cv = np.ascontiguousarray(np.asarray(corner_vert).reshape(-1), np.int32)
    n_v = int(cv.max()) + 1 if cv.size else 1
    ev = np.empty((max(cv.size, 1), 2), np.int32)
    ce = np.empty(cv.size, np.int32)
    scratch = np.empty(int(lib.tk_edges_scratch(n_v, n_f)), np.int32)
    ne = int(lib.tk_edges(_ptr(cv), n_f, n_v, _ptr(ev), _ptr(ce), _ptr(scratch)))
    return ev[:ne].copy(), ce


def pixels_rgba(px):
    """``native_mesh.pixels_rgba``: (h, w, c) uint8, top row first -> float32 RGBA, bottom row first, flattened."""
    lib = _lib[0]
    px = np.ascontiguousarray(px, np.uint8)
    h, w, c = px.shape
    out = np.empty(h * w * 4, np.float32)
    lib.tk_pixels(_ptr(px), w, h, c, _ptr(out))
    return out


# ── self-check ─────────────────────────────────────────────────────────────────────────────────────────
def check_mesh():
    """A small fixed tile that reaches every branch: two UV charts (seam copies), a -0.0 copy, a crease, a fan of
    70 triangles on one position (> GROUP_CAP corners), a zero-area face and a face on one position twice."""
    V, F = [], []
    for chart in range(2):                       # 3x3 quads per chart, the charts share their border column
        base = len(V)
        for j in range(4):
            for i in range(4):
                x = float(i + 3 * chart)
                V.append((x, float(j), 0.25 * (x == 3.0) + 0.1 * j * j))
        for j in range(3):
            for i in range(3):
                a = base + 4 * j + i
                F += [(a, a + 1, a + 4), (a + 1, a + 5, a + 4)]
    V.append((-0.0, 0.0, 0.0))                   # a copy of vertex 0 with a negative zero
    F.append((len(V) - 1, 5, 4))
    c0 = len(V)
    V.append((10.0, 10.0, 0.0))
    for k in range(70):                          # the fan, with a crease halfway round
        t0, t1 = 2 * np.pi * k / 70, 2 * np.pi * (k + 1) / 70
        z = 0.0 if k < 35 else 3.0
        V += [(10 + np.cos(t0), 10 + np.sin(t0), z), (10 + np.cos(t1), 10 + np.sin(t1), z)]
        F.append((c0, len(V) - 2, len(V) - 1))
    V.append((20.0, 0.0, 0.0))
    V.append((21.0, 0.0, 0.0))
    V.append((22.0, 0.0, 0.0))
    F.append((len(V) - 3, len(V) - 2, len(V) - 1))   # zero area
    F.append((0, 0, 1))                               # one position twice
    return np.asarray(V, np.float32), np.asarray(F, np.int32)


def _angle_deg(a, b):
    a = np.asarray(a, np.float64)
    b = np.asarray(b, np.float64)
    c = (a * b).sum(1) / np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-30)
    return np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))


def compare(V, F, px_list=()):
    """'' when the kernels agree with numpy on this input, else what differs."""
    from . import mesh_arrays, native_mesh, seam_normals, weld
    a = weld._plan_numpy(V, F)
    b = weld_plan(V, F)
    for name, x, y in zip(("keep", "rep", "faces", "mergeable"), a, b, strict=True):
        if x.dtype != y.dtype or not np.array_equal(x, y):
            return f"weld {name}"
    Fk = np.asarray(F).reshape(-1, 3)[a[0]]
    na = seam_normals._corner_normals_numpy(V, Fk, seam_normals.SHARP_DEG)
    nb = corner_normals(V, Fk, seam_normals.SHARP_DEG)
    if na.shape != nb.shape or nb.dtype != np.float32:
        return "seam normals shape"
    if len(na) and float(_angle_deg(na, nb).max()) > NORMAL_TOL_DEG:
        return f"seam normals {float(_angle_deg(na, nb).max()):.4f} deg"
    cv = a[2].reshape(-1)
    ea, eb = mesh_arrays._edges_of_numpy(cv, len(a[2])), edges_of(cv, len(a[2]))
    if not (np.array_equal(ea[0], eb[0]) and np.array_equal(ea[1], eb[1]) and ea[0].dtype == eb[0].dtype
            and ea[1].dtype == eb[1].dtype):
        return "edges"
    for px in px_list:
        pa, pb = native_mesh._pixels_rgba_numpy(px), pixels_rgba(px)
        if pa.dtype != pb.dtype or not np.array_equal(pa, pb):
            return f"pixels {px.shape}"
    return ""


def self_check() -> str:
    V, F = check_mesh()
    px = [((np.arange(3 * 5 * c, dtype=np.int64) * 37) % 256).astype(np.uint8).reshape(3, 5, c) for c in (1, 2, 3, 4)]
    try:
        return compare(V, F, px)
    except Exception as e:                       # noqa: BLE001
        return f"{type(e).__name__}: {e}"
