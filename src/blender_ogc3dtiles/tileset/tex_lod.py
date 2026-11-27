"""Texture detail by screen size (no bpy): a tile's texture at the resolution its size on screen
needs.

cesium-native shows a tile once its parent's screen-space error is too large, and replaces it by
its children as soon as its own is: a tile that has children never gets much bigger on screen
than when it was chosen (about SSE x size / geometric error pixels across; ~60-120 px for
Google-like tiles at the default detail), while its texture is usually 256 px or more. So the
worker also makes box-filtered halvings of the decoded pixels (``mips``), and the main thread
writes the smallest one that still has at least TEX_FACTOR texels per pixel of the tile's
projected diameter (never under TEX_MIN). The GPU samples a halving of the texture at that size
anyway (mipmaps), so what is drawn hardly changes, while the upload, the image's memory and the
pixel write shrink 4-16x.

A tile that grows on screen before it is replaced (the view moving closer to a tile whose
children are not in yet) gets more texels again (``need_px`` checked on each selection,
cesium-native's decoded pixels rewritten); renders (F12, command line), Freeze, saving and Stop
write every reduced tile at full resolution first, so they see exactly what they did before.
Pooled mesh tiles only (their image is written from decoded pixels)."""
from __future__ import annotations

import math

import numpy as np

CONFIG = {"enabled": False}
# texels per pixel of the tile's projected diameter (diameter >= the side: margin)
TEX_FACTOR = 1.0
TEX_MIN = 64            # never below this many texels across
LEVELS = 2              # halvings made by the worker (256 -> 128 -> 64)
# True: the finest tiles always at full resolution (they can come arbitrarily close); False:
LEAF_FULL = False
                        # like the others, given more texels as they grow on screen (within
                        # TEX_CHECK_S)
# a reduced tile gets more texels once it needs more than it has (no hysteresis needed:
GROW = 1.0
                        # it only ever goes up)


def configure(enabled: bool) -> None:
    CONFIG["enabled"] = bool(enabled)


def halve(a):
    """(h, w, c) uint8 -> (h/2, w/2, c) uint8, 2x2 box filter, rounded."""
    return (
        (a[0::2, 0::2].astype(np.uint16) + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) // 4
    ).astype(np.uint8)


def mips(px_u8) -> list:
    """(h, w, c) uint8 top row first -> [(w, h, float32 RGBA bottom-up flat), ...] halvings, box
    filter."""
    from .native_mesh import pixels_rgba

    out = []
    a = np.asarray(px_u8)
    for _ in range(LEVELS):
        h, w = a.shape[:2]
        if h % 2 or w % 2 or min(h, w) // 2 < TEX_MIN:
            break
        a = halve(a)
        out.append((a.shape[1], a.shape[0], pixels_rgba(a)))
    return out


def shape_sphere(shape):
    """(centre ECEF (3,), radius m) of a native_backend.volume_shape, or None."""
    try:
        kind = shape[0]
        if kind == "sphere":
            return np.asarray(shape[1], np.float64), float(shape[2])
        if kind == "box":
            ax = np.asarray(shape[2], np.float64)
            return np.asarray(shape[1], np.float64), float(np.sqrt((ax * ax).sum()))
        if kind == "region":
            w, s, e, n, h0, h1 = shape[1]
            from .traversal import geodetic_to_ecef

            deg = math.degrees
            c = np.asarray(
                geodetic_to_ecef(deg((s + n) / 2), deg((w + e) / 2), (h0 + h1) / 2), np.float64
            )
            a = np.asarray(geodetic_to_ecef(deg(s), deg(w), h0), np.float64)
            return c, float(np.linalg.norm(c - a))
    except Exception:  # noqa: BLE001
        return None
    return None


def need_px(sphere, views) -> float:
    """Largest projected diameter (px) of the sphere in the views [(eye ECEF, viewport height px,
    tan(vfov/2) or None, ortho half height m or None)]; inf when unknown."""
    if sphere is None or not views:
        return math.inf
    c, r = sphere
    best = 0.0
    for eye, h, tan_half, ortho_hh in views:
        if ortho_hh:
            best = max(best, 2.0 * r * h / (2.0 * ortho_hh))
            continue
        d = max(float(np.linalg.norm(c - eye)) - r, 0.05 * r, 1e-3)
        best = max(best, 2.0 * r * h / (2.0 * d * tan_half))
    return best


def pick(full_w, levels, px) -> int:
    """Index into [full] + levels (0 = full): the smallest with at least TEX_FACTOR * px (and
    TEX_MIN) texels."""
    want = max(TEX_MIN, TEX_FACTOR * px)
    best = 0
    for i, (w, _h, _p) in enumerate(levels, 1):
        if w >= want:
            best = i
    return best
