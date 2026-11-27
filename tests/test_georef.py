"""Scene georeference from BlenderGIS's GeoScene keys (issue 6, step 1): SRID parsing, backends,
the fit."""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from blender_ogc3dtiles.tileset import georef as G
from blender_ogc3dtiles.tileset.traversal import (
    build_ecef_to_enu_matrix,
    build_enu_to_ecef_matrix,
    geodetic_to_ecef,
)

try:
    import pyproj
except ImportError:
    pyproj = None
needs_pyproj = pytest.mark.skipif(pyproj is None, reason="pyproj not installed")


# ── SRID
# ──────────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "value, want",
    [
        ("EPSG:7856", "EPSG:7856"),
        ("epsg:7856", "EPSG:7856"),
        (" EPSG:07856 ", "EPSG:7856"),
        (7856, "EPSG:7856"),
        ("7856", "EPSG:7856"),
        ("+init=epsg:7856", "EPSG:7856"),
        ("ESRI:102100", "ESRI:102100"),
        (
            "+proj=utm +zone=56 +south  +ellps=GRS80 +units=m",
            "+proj=utm +zone=56 +south +ellps=GRS80 +units=m",
        ),
    ],
)
def test_parse_srid_forms(value, want):
    assert G.parse_srid(value) == want


@pytest.mark.parametrize("value", ["EPSG:7856+5711", "7856+5711", "epsg:7856 + 5711"])
def test_parse_srid_refuses_compound(value):
    with pytest.raises(G.GeorefError, match="compound"):
        G.parse_srid(value)


@pytest.mark.parametrize(
    "value", ["", "  ", True, 3.5, "IGNF:LAMB93", "EPSG:1:2", 'PROJCS["x"]', "utm 56"]
)
def test_parse_srid_refuses_the_rest(value):
    with pytest.raises(G.GeorefError):
        G.parse_srid(value)


def test_read_keys():
    assert G.read_keys({}) is None
    assert G.read_keys({"SRID": "EPSG:7856", "crs x": 1.0}) is None  # partial: no sync
    k = G.read_keys({"SRID": "EPSG:7856", "crs x": 216381.123, "crs y": 6677574})
    assert (k.srid, k.x, k.y, k.lat, k.lon) == ("EPSG:7856", 216381.123, 6677574.0, None, None)
    k = G.read_keys({"SRID": 7856, "crs x": 1, "crs y": 2, "latitude": -30.0, "longitude": 150.06})
    assert (k.srid, k.lat, k.lon) == ("EPSG:7856", -30.0, 150.06)
    with pytest.raises(G.GeorefError):
        G.read_keys({"SRID": "EPSG:7856", "crs x": "216381", "crs y": 2.0})
    with pytest.raises(G.GeorefError, match="compound"):
        G.read_keys({"SRID": "EPSG:7856+5711", "crs x": 1.0, "crs y": 2.0})
    assert (
        G.has_keys({"SRID": "x"}) and G.has_keys({"crs y": 0}) and not G.has_keys({"latitude": 1})
    )


# ── backend selection
# ──────────────────────────────────────────────────────────────────────────────────────────
class FakeSRS:
    def __init__(self, crs):
        crs = str(crs)
        auth, _, code = crs.partition(":") if ":" in crs else ("EPSG", "", crs)
        if not code.isdigit():
            raise ValueError("Invalid CRS : " + crs)
        self.code = int(code)
        self.isWGS84 = self.code == 4326
        self.isWM = self.code == 3857
        self.isUTM = 32601 <= self.code <= 32660 or 32701 <= self.code <= 32760


def fake_blendergis(engine="AUTO", gdal=False, pyproj_=False):
    made = []

    class Reproj:
        def __init__(self, a, b):
            made.append((a, b))
            self.a = a

        def pts(self, pts):  # a stand-in: degrees to "metres" and back
            k = 1e5 if self.a == 4326 else 1e-5
            return [(x * k, y * k) for x, y in pts]

    return SimpleNamespace(
        srs=SimpleNamespace(SRS=FakeSRS),
        reproj=SimpleNamespace(Reproj=Reproj),
        settings=SimpleNamespace(proj_engine=engine),
        checkdeps=SimpleNamespace(HAS_GDAL=gdal, HAS_PYPROJ=pyproj_),
    ), made


def test_select_projection_without_anything():
    with pytest.raises(G.GeorefError, match="no pyproj, and BlenderGIS is not enabled"):
        G.select_projection("EPSG:7856", None, pyproj=None)


def test_blendergis_builtin_utm_is_used_offline():
    bgis, made = fake_blendergis()
    p = G.select_projection("EPSG:32756", bgis, pyproj=None)
    assert p.backend == "BlenderGIS (built-in)"
    assert made == [(4326, "EPSG:32756"), ("EPSG:32756", 4326)]
    x, y = p.forward(np.array([150.0]), np.array([-30.0]))
    assert (x[0], y[0]) == (150.0e5, -30.0e5)


def test_blendergis_web_service_is_refused_before_it_is_built():
    bgis, made = fake_blendergis()  # no GDAL, no pyproj: MGA would go to MapTiler
    with pytest.raises(G.GeorefError, match="MapTiler web service"):
        G.select_projection("EPSG:7856", bgis, pyproj=None)
    # forced in BlenderGIS's preferences, even for UTM
    bgis2, made2 = fake_blendergis(engine="EPSGIO")
    with pytest.raises(G.GeorefError, match="MapTiler"):
        G.select_projection("EPSG:32756", bgis2, pyproj=None)
    assert made == [] and made2 == []  # its engine pings the service as it is made


def test_blendergis_other_engines():
    bgis, _ = fake_blendergis(gdal=True)
    assert G.select_projection("EPSG:7856", bgis, pyproj=None).backend == "BlenderGIS (GDAL)"
    bgis, _ = fake_blendergis(engine="BUILTIN")
    with pytest.raises(G.GeorefError, match="UTM and Web Mercator"):
        G.select_projection("EPSG:7856", bgis, pyproj=None)
    bgis, _ = fake_blendergis(engine="GDAL")
    with pytest.raises(G.GeorefError, match="not installed"):
        G.select_projection("EPSG:7856", bgis, pyproj=None)
    bgis, _ = fake_blendergis(gdal=True)
    with pytest.raises(G.GeorefError, match="degrees"):
        G.select_projection("EPSG:4326", bgis, pyproj=None)
    with pytest.raises(G.GeorefError, match="degrees"):
        G.select_projection("+proj=longlat +datum=WGS84", bgis, pyproj=None)


@needs_pyproj
def test_pyproj_first_and_its_refusals():
    bgis, made = fake_blendergis(gdal=True)
    assert G.select_projection("EPSG:7856", bgis).backend == "pyproj"
    assert made == []
    with pytest.raises(G.GeorefError, match="not a projected CRS"):
        G.select_projection("EPSG:4326")
    with pytest.raises(G.GeorefError, match="compound"):
        # parse_srid stops it first in the add-on; pyproj too
        G.select_projection("EPSG:7856+5711")
    with pytest.raises(G.GeorefError, match="does not know"):
        G.select_projection("EPSG:999999")


# ── the fit
# ──────────────────────────────────────────────────────────────────────────────────────────────────
def test_fit_similarity_recovers_a_similarity():
    rng = np.random.default_rng(1)
    src = rng.uniform(-500, 500, (50, 2))
    a = 1.0004 * np.exp(1j * math.radians(-1.5))
    dst = (src @ [1, 1j]) * a + (3.0 - 2.0j)
    got_a, got_b = G.fit_similarity(src, np.c_[dst.real, dst.imag])
    assert abs(got_a - a) < 1e-12 and abs(got_b - (3.0 - 2.0j)) < 1e-9
    with pytest.raises(G.GeorefError):
        G.fit_similarity(np.zeros((4, 2)), np.ones((4, 2)))


def linear_projection(lat0, lon0, rot_deg, scale):
    """A made-up CRS: the ENU plane at (lat0, lon0), turned and scaled, offset by (5e5, 6e6)."""
    to_enu = np.asarray(build_ecef_to_enu_matrix(lat0, lon0, 0.0))
    to_ecef = np.asarray(build_enu_to_ecef_matrix(lat0, lon0, 0.0))
    a = scale * np.exp(1j * math.radians(rot_deg))
    from blender_ogc3dtiles.tileset.traversal import ecef_to_geodetic

    def forward(lon, lat):
        p = np.array([geodetic_to_ecef(b, c, 0.0) for b, c in zip(lat, lon, strict=True)])
        en = (p @ to_enu[:3, :3].T + to_enu[:3, 3])[:, :2] @ [1, 1j]
        z = en * a + (5e5 + 6e6j)
        return z.real, z.imag

    def inverse(x, y):
        en = ((np.asarray(x) + 1j * np.asarray(y)) - (5e5 + 6e6j)) / a
        out = [ecef_to_geodetic(*(to_ecef @ [e.real, e.imag, 0.0, 1.0])[:3]) for e in en]
        return np.array([o[1] for o in out]), np.array([o[0] for o in out])

    return G.Projection("TEST:1", "test", forward, inverse)


def test_fit_root_on_a_linear_projection():
    proj = linear_projection(45.0, 7.0, 2.0, 0.9996)
    keys = G.GeoKeys("TEST:1", "TEST:1", 5e5, 6e6)
    origin = G.georef_origin(keys, proj)
    assert origin == pytest.approx((45.0, 7.0, 0.0), abs=1e-9)
    centre = np.asarray(geodetic_to_ecef(*origin))
    fit = G.fit_root(origin, keys, proj, {"sphere": (centre, 80.0)})
    assert fit.rotation_deg == pytest.approx(2.0, abs=1e-6)
    assert fit.scale == pytest.approx(0.9996, abs=1e-8)
    F = fit.as_array()
    assert abs(F[0, 3]) < 1e-4 and abs(F[1, 3]) < 1e-4  # the ENU origin sits at crs x / crs y
    assert fit.radius_m == pytest.approx(80.0, rel=0.01)


def test_footprint_whole_clamped_and_global():
    origin = (-30.0, 150.06, 0.0)
    to_ecef = np.asarray(build_enu_to_ecef_matrix(*origin))

    def at(e, n, u=0.0):
        return (to_ecef @ [e, n, u, 1.0])[:3]

    R = to_ecef[:3, :3]
    lat, lon, h, span = G.footprint(
        origin, {"box": (at(300, 0, 400), R @ np.diag([60.0, 40.0, 10.0]))}
    )
    assert span == pytest.approx(math.hypot(60, 40), rel=0.02) and h == pytest.approx(400, abs=0.1)
    # a city 20 km across around the origin: the disc of FIT_RADIUS_M about the origin
    lat, lon, h, span = G.footprint(origin, {"sphere": (at(1000, 0, 50), 10000.0)})
    assert span == pytest.approx(G.FIT_RADIUS_M, rel=0.01)
    to_enu = np.asarray(build_ecef_to_enu_matrix(*origin))
    en = np.array([to_enu @ [*geodetic_to_ecef(a, b, 0.0), 1.0]
                   for a, b in zip(lat, lon, strict=True)])[:, :2]
    assert np.abs(en.mean(axis=0)).max() < 1.0
    # one far away, larger than the disc: the part of it nearest the origin
    lat, lon, h, span = G.footprint(origin, {"sphere": (at(30000, 0), 5000.0)})
    en = np.array([to_enu @ [*geodetic_to_ecef(a, b, 0.0), 1.0]
                   for a, b in zip(lat, lon, strict=True)])[:, :2]
    assert en.mean(axis=0)[0] == pytest.approx(30000 - 5000 + G.FIT_RADIUS_M, abs=5.0)
    # Google's globe: no place, the disc about the origin at the origin's height
    lat, lon, h, span = G.footprint(origin, {"box": (np.zeros(3), np.eye(3) * 6.4e6)})
    assert span == pytest.approx(G.FIT_RADIUS_M, rel=0.01) and h == 0.0
    lat2, lon2, h2, _ = G.footprint(origin, {"global": True})
    assert np.allclose(lat, lat2) and np.allclose(lon, lon2)


def test_volume_of_tile_volumes():
    from blender_ogc3dtiles.tileset.traversal import BoundingVolume

    T = np.eye(4)
    T[:3, 3] = (1.0, 2.0, 3.0)
    v = G.volume_of(BoundingVolume(box=[0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0, 4]), T.tolist())
    c, H = v["box"]
    assert np.allclose(c, (1, 2, 3)) and np.allclose(H, np.diag([2, 3, 4]))
    assert G.volume_of(BoundingVolume(sphere=[0, 0, 0, 5]), T.tolist())["sphere"][1] == 5.0
    assert G.volume_of(BoundingVolume(region=[0, 0, 0.1, 0.1, 0, 10]))["region"][5] == 10.0


@needs_pyproj
@pytest.mark.parametrize("half, tol_max", [(50.0, 0.001), (500.0, 0.03)])
def test_mga56_near_the_zone_edge(half, tol_max):
    """GDA2020 / MGA zone 56 at 150.06 E, 30 S: about 1.5 degrees of grid convergence. The fitted
    root takes the site to the map within the issue's figures (0.3 mm at 100 m, 25 mm at 1
    km); without it, metres."""
    proj = G.select_projection("EPSG:7856")
    t = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:7856", always_xy=True)
    e0, n0 = (round(v, 3) for v in t.transform(150.06, -30.0))
    keys = G.GeoKeys("EPSG:7856", "EPSG:7856", e0, n0)
    origin = G.georef_origin(keys, proj)
    xs = np.linspace(-half, half, 21)
    X, Y = (a.ravel() for a in np.meshgrid(xs, xs))
    Z = 400.0 + 5.0 * np.sin(X / 37.0)
    lon, lat = t.transform(X + e0, Y + n0, direction="INVERSE")
    to_enu = np.asarray(build_ecef_to_enu_matrix(*origin))
    enu = (
        np.array([geodetic_to_ecef(a, b, c) for a, b, c in zip(lat, lon, Z, strict=True)])
        @ to_enu[:3, :3].T
        + to_enu[:3, 3]
    )
    to_ecef = np.linalg.inv(to_enu)
    mid, hh = (enu.max(0) + enu.min(0)) / 2, (enu.max(0) - enu.min(0)) / 2
    volume = {"box": (to_ecef[:3, :3] @ mid + to_ecef[:3, 3], to_ecef[:3, :3] @ np.diag(hh))}
    fit = G.fit_root(origin, keys, proj, volume)
    F = fit.as_array()
    err = np.linalg.norm(enu @ F[:3, :3].T + F[:3, 3] - np.c_[X, Y, Z], axis=1)
    raw = np.linalg.norm(enu - np.c_[X, Y, Z], axis=1)
    assert err.max() < tol_max
    assert np.median(raw) > 300 * tol_max
    gamma = pyproj.Proj("EPSG:7856").get_factors(150.06, -30.0).meridian_convergence
    assert abs(fit.rotation_deg) == pytest.approx(abs(gamma), abs=0.01)
    assert 1.4 < abs(fit.rotation_deg) < 1.6
    k = pyproj.Proj("EPSG:7856").get_factors(150.06, -30.0).meridional_scale
    # grid scale x height factor
    assert fit.scale == pytest.approx(k / (1 + 400.0 / 6.371e6), abs=2e-6)


# ── the root's own transform
# ───────────────────────────────────────────────────────────────────────────────────
def _fit(rot_deg, s, t):
    c, sn = s * math.cos(math.radians(rot_deg)), s * math.sin(math.radians(rot_deg))
    return np.array([[c, -sn, 0, t[0]], [sn, c, 0, t[1]], [0, 0, 1, t[2]], [0, 0, 0, 1.0]])


def test_compose_keeps_what_the_user_did():
    F1, F2 = _fit(1.5, 1.0005, (0.01, -0.02, 0.03)), _fit(1.4, 1.0004, (0.0, 0.0, 0.01))
    assert np.allclose(G.compose(np.eye(4), None, F1), F1)  # a new root: the fit
    assert np.allclose(G.compose(F1, F1, F2), F2)  # refit: replaced
    # moved and turned by hand
    U = _fit(30.0, 1.0, (100.0, 0.0, 12.0))
    assert np.allclose(G.compose(U @ F1, F1, F2), U @ F2)
    # unticked: the hand-made part stays
    assert np.allclose(G.compose(U @ F1, F1, None), U)
    # Blender's float32 matrices
    noisy = (F1 @ np.eye(4)).astype(np.float32).astype(np.float64)
    assert np.array_equal(G.compose(noisy, F1, F2), F2)
