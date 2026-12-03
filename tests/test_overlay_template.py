"""native_backend.xyz_template: XYZ row order to cesium-native placeholders."""
from blender_ogc3dtiles.tileset.native_backend import xyz_template


def test_xyz_y_becomes_reverse_y():
    assert xyz_template("https://tile.osm.org/{z}/{x}/{y}.png") == "https://tile.osm.org/{z}/{x}/{reverseY}.png"


def test_tms_order_is_opt_in():
    assert xyz_template("https://tms.example/{z}/{x}/{-y}.png") == "https://tms.example/{z}/{x}/{y}.png"


def test_other_placeholders_untouched():
    u = "https://a.example/{z}/{y}/{x}?k={westDegrees}"
    assert xyz_template(u) == "https://a.example/{z}/{reverseY}/{x}?k={westDegrees}"


def test_percent_encoded_braces_are_decoded():
    u = "https://mt1.example/vt/lyrs=y&x=%7Bx%7D&y=%7by%7d&z=%7Bz%7D"
    assert xyz_template(u) == "https://mt1.example/vt/lyrs=y&x={x}&y={reverseY}&z={z}"


def test_decode_braces_leaves_other_encodings():
    from blender_ogc3dtiles.tileset.native_backend import decode_braces
    assert decode_braces("https://a/%7Bz%7D?u=b%2Fc") == "https://a/{z}?u=b%2Fc"


def test_quadkey():
    from blender_ogc3dtiles.tileset.asset_fixes import quadkey
    assert quadkey(0, 0, 0) == ""
    assert quadkey(1, 1, 0) == "1"
    assert quadkey(3, 3, 5) == "213"          # Bing's documented example
    assert quadkey(2, 3, 3) == "33"


def test_quadkey_and_subdomain_round_trip():
    from blender_ogc3dtiles.tileset.asset_fixes import expand_tile_tokens
    t = xyz_template("https://ecn.t{0-3}.tiles.virtualearth.net/tiles/a{q}.jpeg?g=1")
    assert t == "https://ecn.t~sd03~.tiles.virtualearth.net/tiles/a~qk{z}.{x}.{reverseY}~.jpeg?g=1"
    # what cesium-native requests for XYZ tile z=3 x=3 y=5 (reverseY = XYZ y)
    url = expand_tile_tokens(t.replace("{z}", "3").replace("{x}", "3").replace("{reverseY}", "5"))
    assert url.startswith("https://ecn.t") and url.endswith(".tiles.virtualearth.net/tiles/a213.jpeg?g=1")
    assert url[len("https://ecn.t")] in "0123"
    assert expand_tile_tokens(url) == url


def test_subdomain_is_stable_per_tile():
    from blender_ogc3dtiles.tileset.asset_fixes import expand_tile_tokens
    u = "https://mt~sd03~.google.com/vt/lyrs=y&x=1&y=2&z=3"
    assert expand_tile_tokens(u) == expand_tile_tokens(u)
    assert expand_tile_tokens("https://a/{q}~x") == "https://a/{q}~x"


def test_quadkey_alias_and_no_token_untouched():
    assert "~qk{z}.{x}.{reverseY}~" in xyz_template("https://a/{quadkey}.png")
    assert xyz_template("https://a/{z}/{x}/{y}.png") == "https://a/{z}/{x}/{reverseY}.png"


def test_an_overlay_slot_keeps_its_place_on_the_tile_object():
    import types

    from blender_ogc3dtiles import overlays

    class Obj(dict):
        tags = 0

        def update_tag(self, refresh=None):
            self.tags += 1

    def mapping(linked, loc=(0.25, 0.5, 0.0), scale=(2.0, 4.0, 1.0)):
        return types.SimpleNamespace(inputs={"Location": types.SimpleNamespace(is_linked=linked, default_value=loc),
                                             "Scale": types.SimpleNamespace(is_linked=linked, default_value=scale)})
    o = Obj()
    assert overlays._set_mapping_props(o, "ov1", (0.1, 0.2), (3.0, 5.0)) and o.tags == 1
    assert o[overlays.LOC_PROP + "ov1"] == (0.1, 0.2, 0.0) and o[overlays.SCALE_PROP + "ov1"] == (3.0, 5.0, 1.0)
    assert not overlays._set_mapping_props(o, "ov1", (0.1, 0.2), (3.0, 5.0)) and o.tags == 1    # the same: no tag
    assert overlays._set_mapping_props(o, "ov1", (0.1, 0.2), (6.0, 5.0)) and o.tags == 2
    assert overlays.mapping_values(mapping(True), o, "ov1") == ((0.1, 0.2), (6.0, 5.0))
    assert overlays.mapping_values(mapping(True), o, "other") == ((0.0, 0.0), (0.0, 0.0))        # no raster yet
    # a material built before the slots, or a tile without its object at hand: the node's own values
    assert overlays.mapping_values(mapping(False), o, "ov1") == ((0.25, 0.5), (2.0, 4.0))
    assert overlays.mapping_values(mapping(True), None, "ov1") == ((0.25, 0.5), (2.0, 4.0))


def test_geojson_style_defaults_and_values():
    from blender_ogc3dtiles.tileset.native_backend import geojson_style
    white = (255, 255, 255, 255)
    assert geojson_style({}) == {"color": white, "stroke": white, "line_m": 4.0}
    st = geojson_style({"color": (0.0, 0.5, 1.0, 0.25), "line_m": 12.5})
    assert st == {"color": (0, 128, 255, 64), "stroke": (0, 128, 255, 64), "line_m": 12.5}     # strokes in its fill
    st = geojson_style({"color": (0.0, 0.5, 1.0, 0.25), "stroke": (1.0, 0.0, 0.0, 1.0)})
    assert st["stroke"] == (255, 0, 0, 255) and st["color"] == (0, 128, 255, 64)
    assert geojson_style({"color": (1.0, 0.0, 0.0)})["color"] == (255, 0, 0, 255)
    assert geojson_style({"color": (2.0, -1.0, 0.0, 1.0)})["color"][:2] == (255, 0)
    assert geojson_style({"line_m": -3})["line_m"] == 0.0


def test_premultiplied_vector_rasters_become_straight_alpha():
    import numpy as np
    from blender_ogc3dtiles.tileset.native_backend import straight_alpha
    px = np.zeros((3, 4, 4), np.uint8)
    px[1, 1] = (128, 128, 128, 128)                  # white at 0.5, as cesium-native draws it
    px[1, 2] = (13, 39, 128, 128)                    # (26, 77, 255) at 0.5
    px[2, 3] = (10, 20, 30, 255)                     # opaque: as it is
    out = straight_alpha(px)
    assert tuple(out[1, 1]) == (255, 255, 255, 128)
    assert tuple(int(v) for v in out[1, 2]) == (26, 78, 255, 128)
    assert tuple(out[2, 3]) == (10, 20, 30, 255)
    assert (out[:, :, 3] == px[:, :, 3]).all()       # the alpha is not touched
    assert tuple(out[0, 0]) == (255, 255, 255, 0)    # a clear pixel next to a shape takes a neighbour's colour
    assert tuple(out[0, 3])[3] == 0 and out[0, 3, :3].max() > 0
    far = np.zeros((5, 5, 4), np.uint8); far[0, 0] = (255, 0, 0, 255)
    assert tuple(straight_alpha(far)[4, 4]) == (0, 0, 0, 0)        # and one far from any shape stays black
