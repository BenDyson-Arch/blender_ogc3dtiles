"""Exact scene origin (issue 7): doubles behind the single-precision fields."""
import struct

from blender_ogc3dtiles.tileset.origin import (
    ORIGIN_KEY, on_origin_edit, origin_lla, parse_origin_text, set_origin,
)


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


class Props:
    """Mimics the PropertyGroup: FloatProperty fields round to float32 and run
    the update callback; id_data is the scene, a dict for ID properties."""
    def __init__(self):
        self.id_data = {}
        self.__dict__.update(origin_lat=0.0, origin_lon=0.0, origin_height=0.0)

    def __setattr__(self, k, v):
        if k.startswith("origin_"):
            v = f32(v)
            object.__setattr__(self, k, v)
            on_origin_edit(self)
        else:
            object.__setattr__(self, k, v)


LAT, LON, H = -30.0235, 150.0123, 42.3456789


def test_fields_alone_lose_decimetres():
    assert abs(f32(LON) - LON) * 111000 * 0.87 > 0.1     # the reported 0.13 m


def test_set_origin_keeps_doubles():
    p = Props()
    set_origin(p, LAT, LON, H)
    assert origin_lla(p) == (LAT, LON, H)
    assert p.origin_lon == f32(LON)                       # the field shows the rounded value
    assert p.id_data[ORIGIN_KEY] == [LAT, LON, H]


def test_edited_field_replaces_exact_value():
    p = Props()
    set_origin(p, LAT, LON, H)
    p.origin_lat = 12.5                                   # typed in the sidebar
    assert origin_lla(p) == (f32(12.5), f32(LON), f32(H))


def test_stale_store_is_ignored():
    p = Props()
    set_origin(p, LAT, LON, H)
    object.__setattr__(p, "origin_lon", f32(10.0))        # changed without the callback (driver, old file)
    assert origin_lla(p) == (f32(LAT), f32(10.0), f32(H))


def test_no_store_falls_back_to_fields():
    p = Props()
    object.__setattr__(p, "origin_lat", f32(LAT))
    assert origin_lla(p) == (f32(LAT), 0.0, 0.0)
    p.id_data = None
    assert origin_lla(p) == (f32(LAT), 0.0, 0.0)


def test_local_frame_height_exact():
    p = Props()
    set_origin(p, 90.0, -90.0, -6356752.314245 + 17.25)
    assert origin_lla(p)[2] == -6356752.314245 + 17.25
    assert abs(p.origin_height - origin_lla(p)[2]) > 0.01  # float32 keeps 0.5 m at that size


def test_parse_origin_text():
    assert parse_origin_text("-30.0235, 150.0123") == (-30.0235, 150.0123, 0.0)
    assert parse_origin_text("48.858370 2.294481 120.5") == (48.858370, 2.294481, 120.5)
    assert parse_origin_text("48.858370; 2.294481; -1e2") == (48.858370, 2.294481, -100.0)
    assert parse_origin_text("") is None
    assert parse_origin_text("1 2 3 4") is None
    assert parse_origin_text("95, 10") is None


def test_never_a_half_reference():
    """set_origin and edited fields write no GeoScene key: latitude / longitude alone (no SRID)
    are half a reference, which BlenderGIS marks broken. The full reference is written by
    scene_georef.adopt."""
    p = Props()
    set_origin(p, LAT, LON, H)
    p.origin_lat = 12.5                                   # typed in the sidebar
    set_origin(p, 90.0, -90.0, -6356752.314245 + 17.25)   # a tileset that is not georeferenced
    assert not {"latitude", "longitude", "SRID", "crs x", "crs y"} & set(p.id_data)
    q = Props()
    q.id_data.update({"SRID": "EPSG:7856", "crs x": 1.0, "crs y": 2.0, "latitude": 1.0,
                      "longitude": 2.0})
    set_origin(q, LAT, LON, H)
    assert (q.id_data["latitude"], q.id_data["longitude"], q.id_data["crs x"]) == (1.0, 2.0, 1.0)


def test_is_local():
    from blender_ogc3dtiles.tileset.origin import is_local
    assert is_local((90.0, -90.0, -6356752.314245 + 17.25))
    assert not is_local((LAT, LON, H))


def test_parse_origin_text_signs():
    from blender_ogc3dtiles.tileset.origin import read_origin_text
    assert read_origin_text("−27.47, 153.02") == (-27.47, 153.02, 0.0)        # U+2212 minus
    for dash in "‐‑‒–—﹣－":
        assert read_origin_text(f"{dash}27.47 {dash}58.4") == (-27.47, -58.4, 0.0)
    assert read_origin_text("27.47° S, 153.02° E") == (-27.47, 153.02, 0.0)
    assert read_origin_text("27.47S 153.02E 12") == (-27.47, 153.02, 12.0)
    assert read_origin_text("S 27.47, W 58.4") == (-27.47, -58.4, 0.0)
    assert read_origin_text("27.47 south, 58.4 west") == (-27.47, -58.4, 0.0)
    # the letters say which is which
    assert read_origin_text("153.02 E, 27.47 S") == (-27.47, 153.02, 0.0)
    assert read_origin_text("48.8584 N, 2.2945 E, -1e2") == (48.8584, 2.2945, -100.0)


def test_parse_origin_text_dms():
    from blender_ogc3dtiles.tileset.origin import read_origin_text
    lat, lon, h = read_origin_text("12°20′S 132°55′E")
    want = (round(-(12 + 20 / 60), 9), round(132 + 55 / 60, 9), 0.0)
    assert (round(lat, 9), round(lon, 9), h) == want
    lat, lon, _h = read_origin_text("""48°51'29.6"N 2°17'40.2"E""")
    assert abs(lat - (48 + 51 / 60 + 29.6 / 3600)) < 1e-12
    assert abs(lon - (2 + 17 / 60 + 40.2 / 3600)) < 1e-12
    lat, lon, _h = read_origin_text("33°51′54″S, 151°12′34″E")
    assert lat < 0 and lon > 0
    lat, _lon, _h = read_origin_text("-12°20', 132°55'")
    assert abs(lat + (12 + 20 / 60)) < 1e-12
    lat, _lon, _h = read_origin_text("12°20.5'S 132°55'E")
    assert abs(lat + (12 + 20.5 / 60)) < 1e-12


def test_parse_origin_text_refuses_guesses():
    import pytest

    from blender_ogc3dtiles.tileset.origin import OriginTextError, read_origin_text
    for text in ("-27.47 S, 153.02",          # a minus and S
                 "27.47 N, 30 S",             # two latitudes
                 "27.47 E 153.02 W",          # two longitudes
                 "12°75'S 132°E",             # 75 minutes
                 "12.5°20'S 132°E",           # decimal degrees and minutes
                 "20' 30",                    # minutes without degrees
                 "S N 12 13",                 # two letters in a row
                 "12, 13, 14 N",              # a hemisphere on the height
                 "1 2 3 4", "95, 10", "10, 190", ""):
        with pytest.raises(OriginTextError):
            read_origin_text(text)
        assert parse_origin_text(text) is None
