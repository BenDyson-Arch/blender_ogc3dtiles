"""Native Tile Helpers (tileset.tile_native): the C kernels agree with numpy, are only used inside use(), and the
add-on falls back to numpy whenever the library cannot be used."""
import threading

import numpy as np
import pytest

from blender_ogc3dtiles.tileset import mesh_arrays, native_mesh, seam_normals, tile_native, weld

HAVE = tile_native.load()
need = pytest.mark.skipif(not HAVE, reason=f"no native library: {tile_native.STATE['error']}")


def _random_tile(seed, n=40, charts=3):
    """A rough grid cut into UV charts (seam copies), with creases, jitter and a few zero-area faces."""
    rng = np.random.default_rng(seed)
    V, F = [], []
    edges = np.linspace(0, n - 1, charts + 1).round().astype(int)
    for cy in range(charts):
        for cx in range(charts):
            base = len(V)
            xs, ys = range(edges[cx], edges[cx + 1] + 1), range(edges[cy], edges[cy + 1] + 1)
            w = len(xs)
            for y in ys:
                for x in xs:
                    z = 3.0 * (((x // 7) + (y // 5)) % 2) + 0.01 * np.sin(x * 1.3 + y)
                    V.append((x * 1.5, y * 1.5, z))
            for j in range(len(ys) - 1):
                for i in range(w - 1):
                    a = base + j * w + i
                    F += [(a, a + 1, a + w), (a + 1, a + w + 1, a + w)]
    V = np.asarray(V, np.float32)
    V[:, 2] += rng.normal(0, 0.05, len(V)).astype(np.float32) * (rng.random(len(V)) < 0.3)
    F = np.asarray(F, np.int32)
    F[rng.integers(0, len(F), 5), 2] = F[rng.integers(0, len(F), 5), 0]        # faces on one position twice
    return V, F


@need
def test_self_check_passes():
    assert tile_native.self_check() == ""


@need
@pytest.mark.parametrize("seed", range(12))
def test_kernels_match_numpy(seed):
    V, F = _random_tile(seed)
    px = np.random.default_rng(seed).integers(0, 256, (17, 23, 1 + seed % 4), dtype=np.uint8)
    assert tile_native.compare(V, F, [px]) == ""


@need
def test_normals_identical_to_numpy_on_a_tile():
    V, F = _random_tile(99, n=60)
    a = seam_normals._corner_normals_numpy(V, F)
    b = tile_native.corner_normals(V, F, seam_normals.SHARP_DEG)
    assert b.dtype == np.float32 and b.shape == a.shape
    assert float(tile_native._angle_deg(a, b).max()) <= tile_native.NORMAL_TOL_DEG


@need
def test_fixed_mesh_reaches_every_branch():
    V, F = tile_native.check_mesh()
    keep, rep, wf, _m = tile_native.weld_plan(V, F)
    assert not keep.all()                        # the face on one position twice is dropped
    assert len(rep) < len(V)                     # seam and -0.0 copies are shared
    n = tile_native.corner_normals(V, F[keep], seam_normals.SHARP_DEG)
    assert np.isfinite(n).all() and np.allclose(np.linalg.norm(n, axis=1), 1.0, atol=1e-4)


@need
def test_only_inside_use():
    V, F = _random_tile(3)
    tile_native.CONFIG["enabled"] = True
    try:
        assert not tile_native.on()                  # outside use(): numpy (the Python backend's tiles)
        with tile_native.use():
            assert tile_native.on()
            got = weld.plan(V, F)
        assert all(np.array_equal(x, y) for x, y in zip(got, weld._plan_numpy(V, F), strict=True))
    finally:
        tile_native.CONFIG["enabled"] = False
    with tile_native.use():
        assert not tile_native.on()                  # preference off


@need
def test_dispatching_functions_give_numpy_results():
    V, F = _random_tile(5)
    tile_native.CONFIG["enabled"] = True
    try:
        with tile_native.use():
            keep, rep, wf, _ = weld.plan(V, F)
            cn = seam_normals.corner_normals(V, F[keep])
            ev, ce = mesh_arrays.edges_of(wf.reshape(-1), len(wf))
            px = native_mesh.pixels_rgba(np.full((4, 4, 3), 7, np.uint8))
    finally:
        tile_native.CONFIG["enabled"] = False
    ek, er, ewf, _ = weld._plan_numpy(V, F)
    assert np.array_equal(keep, ek) and np.array_equal(rep, er) and np.array_equal(wf, ewf)
    assert tile_native._angle_deg(cn, seam_normals._corner_normals_numpy(V, F[ek])).max() <= tile_native.NORMAL_TOL_DEG
    e2 = mesh_arrays._edges_of_numpy(ewf.reshape(-1), len(ewf))
    assert np.array_equal(ev, e2[0]) and np.array_equal(ce, e2[1])
    assert np.array_equal(px, native_mesh._pixels_rgba_numpy(np.full((4, 4, 3), 7, np.uint8)))


@need
def test_threads_share_the_library():
    """Pure functions: the same results from 8 threads at once (ctypes.CDLL releases the GIL in the calls)."""
    V, F = _random_tile(11, n=50)
    ref = tile_native.corner_normals(V, F, 50.0)
    res, errs = [], []

    def run():
        try:
            for _ in range(5):
                res.append(np.array_equal(tile_native.corner_normals(V, F, 50.0), ref))
        except Exception as e:                       # noqa: BLE001
            errs.append(e)
    ths = [threading.Thread(target=run) for _ in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs and all(res) and len(res) == 40


def test_fallback_when_the_library_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(tile_native, "library_path", lambda: str(tmp_path / "nope.so"))
    try:
        assert tile_native.load(force=True) is False
        assert "no library" in tile_native.STATE["error"]
        assert tile_native.configure(True) is False and not tile_native.CONFIG["enabled"]
        with tile_native.use():
            assert not tile_native.on()
    finally:
        monkeypatch.undo()
        tile_native.load(force=True)
        tile_native.CONFIG["enabled"] = False


def test_fallback_when_the_library_does_not_load(monkeypatch, tmp_path):
    bad = tmp_path / "libtilekern.so"
    bad.write_bytes(b"not a library")
    monkeypatch.setattr(tile_native, "library_path", lambda: str(bad))
    try:
        assert tile_native.load(force=True) is False
        assert tile_native.STATE["error"]
    finally:
        monkeypatch.undo()
        tile_native.load(force=True)


@need
def test_fallback_when_the_self_check_fails(monkeypatch):
    monkeypatch.setattr(tile_native, "self_check", lambda: "weld rep")
    try:
        assert tile_native.load(force=True) is False
        assert "self-check" in tile_native.STATE["error"]
        assert tile_native._lib[0] is None
    finally:
        monkeypatch.undo()
        tile_native.load(force=True)


def test_every_platform_has_a_library():
    import os
    base = os.path.join(os.path.dirname(tile_native.__file__), "native_lib")
    for tag, name in (("linux-x64", "libtilekern.so"), ("macos-arm64", "libtilekern.dylib"),
                      ("macos-x64", "libtilekern.dylib"), ("windows-x64", "tilekern.dll")):
        assert os.path.isfile(os.path.join(base, tag, name)), tag
