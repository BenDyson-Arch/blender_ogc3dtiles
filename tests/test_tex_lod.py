"""Texture detail by screen size (tileset.tex_lod): halvings, the projected size, the level picked."""
import math

import numpy as np

from blender_ogc3dtiles.tileset import tex_lod
from blender_ogc3dtiles.tileset.native_mesh import pixels_rgba


def test_mips_are_box_filtered_halvings():
    px = (np.arange(256 * 256 * 3) % 251).astype(np.uint8).reshape(256, 256, 3)
    lv = tex_lod.mips(px)
    assert [(w, h) for w, h, _ in lv] == [(128, 128), (64, 64)]
    half = ((px[0::2, 0::2].astype(np.uint16) + px[1::2, 0::2] + px[0::2, 1::2] + px[1::2, 1::2] + 2) // 4)
    assert np.array_equal(lv[0][2], pixels_rgba(half.astype(np.uint8)))
    assert lv[0][2].dtype == np.float32 and lv[0][2].size == 128 * 128 * 4


def test_no_halving_below_the_floor():
    assert tex_lod.mips(np.zeros((64, 64, 4), np.uint8)) == []
    assert len(tex_lod.mips(np.zeros((128, 128, 4), np.uint8))) == 1
    assert tex_lod.mips(np.zeros((255, 256, 3), np.uint8)) == []        # odd size: kept as is


def test_pick_smallest_level_with_enough_texels():
    lv = [(128, 128, None), (64, 64, None)]
    assert tex_lod.pick(256, lv, 30) == 2                # floor 64
    assert tex_lod.pick(256, lv, 100) == 1
    assert tex_lod.pick(256, lv, 200) == 0
    assert tex_lod.pick(256, lv, math.inf) == 0


def test_need_px_perspective_and_ortho():
    sph = (np.array([0.0, 0.0, 100.0]), 10.0)
    views = [(np.zeros(3), 1000.0, math.tan(math.radians(25)), None)]
    px = tex_lod.need_px(sph, views)
    assert abs(px - 2 * 10 * 1000 / (2 * 90 * math.tan(math.radians(25)))) < 1e-6
    assert tex_lod.need_px(sph, [(np.zeros(3), 1000.0, None, 50.0)]) == 2 * 10 * 1000 / 100.0
    assert tex_lod.need_px(None, views) == math.inf
    assert tex_lod.need_px(sph, []) == math.inf
    near = tex_lod.need_px(sph, [(np.array([0.0, 0.0, 95.0]), 1000.0, math.tan(math.radians(25)), None)])
    assert near > px                                     # inside the sphere: large, finite


def test_shapes():
    c, r = tex_lod.shape_sphere(("box", (1.0, 2.0, 3.0), ((3.0, 0, 0), (0, 4.0, 0), (0, 0, 0))))
    assert np.allclose(c, (1, 2, 3)) and abs(r - 5.0) < 1e-9
    assert tex_lod.shape_sphere(("sphere", (0, 0, 0), 7.0))[1] == 7.0
    c, r = tex_lod.shape_sphere(("region", (0.0, 0.0, 0.001, 0.001, 0.0, 10.0)))
    assert 6.3e6 < np.linalg.norm(c) < 6.4e6 and 1000 < r < 10000
    assert tex_lod.shape_sphere(None) is None
