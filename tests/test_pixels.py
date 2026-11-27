"""Decoded pixels for the object pool's images (native_mesh.pixels_rgba)."""
import numpy as np

from blender_ogc3dtiles.tileset.native_mesh import pixels_rgba


def test_rgba_bottom_row_first_and_exact_bytes():
    rng = np.random.default_rng(0)
    px = rng.integers(0, 256, (3, 5, 4), dtype=np.uint8)
    f = pixels_rgba(px).reshape(3, 5, 4)
    assert f.dtype == np.float32
    # Blender rows go bottom-up
    assert np.array_equal(np.rint(f * 255).astype(np.uint8), px[::-1])


def test_rgb_gets_opaque_alpha_and_grey_spreads():
    rgb = np.full((2, 2, 3), (10, 20, 30), np.uint8)
    f = pixels_rgba(rgb).reshape(2, 2, 4)
    assert np.allclose(f[..., 3], 1.0) and np.allclose(f[0, 0, :3] * 255, (10, 20, 30))
    ga = np.zeros((2, 2, 2), np.uint8)
    ga[..., 0], ga[..., 1] = 100, 50
    g = pixels_rgba(ga).reshape(2, 2, 4) * 255
    assert np.allclose(g[..., :3], 100) and np.allclose(g[..., 3], 50)
    grey = np.full((2, 2, 1), 7, np.uint8)
    assert np.allclose(pixels_rgba(grey).reshape(2, 2, 4)[..., :3] * 255, 7)


def test_pixels_only_for_pooled_tiles():
    """finalize_payload's last step: a tile the pool takes keeps the decoded pixels (as float RGBA),
    any other tile gets the file form, which Blender reads faster when the image is new."""
    from blender_ogc3dtiles.tileset.native_mesh import _pixels_or_file
    u8 = np.full((4, 4, 3), 9, np.uint8)
    file_form = {"kind": "file", "data": b"x", "ext": "jpg"}

    def payload(pooled):
        ip = {"kind": "pixels", "w": 4, "h": 4, "u8": u8, "file": lambda: dict(file_form)}
        p = {"images": {0: ip}}
        if pooled:
            p["mesh_arrays"] = {}
        return p
    p = payload(True)
    _pixels_or_file(p)
    ip = p["images"][0]
    assert ip["kind"] == "pixels" and "u8" not in ip and "file" not in ip
    assert len(ip["px"]) == 4 * 4 * 4
    p = payload(False)
    _pixels_or_file(p)
    assert p["images"][0] == file_form
