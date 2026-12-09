"""Lens shift: the frame a camera sees off its optical axis is the frame the tiles are selected for (see "Lens
shift" in docs/features/rendering). The extents handed to cesium-native are those of Blender's own
projection matrix."""
import math

import numpy as np
import pytest

from blender_ogc3dtiles.tileset import native_backend as nb
from blender_ogc3dtiles.tileset.traversal import ViewState


def blender_perspective(left, right, bottom, top, near=0.1, far=1000.0):
    """Blender's (and OpenGL's) off-centre perspective matrix, as Object.calc_matrix_camera returns it."""
    return np.array([[2 * near / (right - left), 0.0, (right + left) / (right - left), 0.0],
                     [0.0, 2 * near / (top - bottom), (top + bottom) / (top - bottom), 0.0],
                     [0.0, 0.0, -(far + near) / (far - near), -2 * far * near / (far - near)],
                     [0.0, 0.0, -1.0, 0.0]])


def test_no_shift_is_the_symmetric_frame():
    hf, vf = math.radians(60.0), math.radians(35.0)
    l, r, b, t = nb.shift_extents(hf, vf, 0.0, 0.0)
    assert (l, b) == (-r, -t)
    assert r == pytest.approx(math.tan(hf / 2)) and t == pytest.approx(math.tan(vf / 2))
    assert ViewState(position=(0.0, 0.0, 0.0)).shift == (0.0, 0.0)


@pytest.mark.parametrize("frame", [(-0.2, 0.6, -0.225, 0.225),      # shifted right by half a frame
                                   (-0.4, 0.4, -0.45, 0.0),         # shifted down by half a frame
                                   (-0.7, 0.1, -0.1, 0.35)])
def test_extents_are_those_of_blenders_projection(frame):
    """From a window matrix: p00, p11 give the two angles and [0][2], [1][2] the shift; shift_extents gives the
    frame back, at unit distance."""
    left, right, bottom, top = frame
    near = 0.1
    win = blender_perspective(left, right, bottom, top, near)
    hf, vf = 2 * math.atan(1 / win[0][0]), 2 * math.atan(1 / win[1][1])
    got = nb.shift_extents(hf, vf, win[0][2], win[1][2])
    assert got == pytest.approx(tuple(v / near for v in frame))
    # the corners of the frame are the corners of clip space
    for x, y, nx, ny in ((got[0], got[2], -1, -1), (got[1], got[3], 1, 1)):
        clip = win @ np.array([x, y, -1.0, 1.0])
        assert clip[0] / clip[3] == pytest.approx(nx) and clip[1] / clip[3] == pytest.approx(ny)


def test_extents_scale_with_the_near_plane():
    a = nb.shift_extents(1.0, 0.6, 0.5, -0.25)
    b = nb.shift_extents(1.0, 0.6, 0.5, -0.25, near=nb.SHIFT_NEAR)
    assert b == pytest.approx(tuple(v * nb.SHIFT_NEAR for v in a))
