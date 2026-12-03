"""budget.py — cap on the points and vertices shown, by coarsening the SSE; and the time a streaming step may
spend building tiles (``build_budget_ms``).

Neither backend can drop part of a selection without leaving holes, so the cap
works as feedback: while the visible tiles hold more elements than the cap, the
screen-space error of every tileset is multiplied by a growing factor; once the
view has finished loading well under the cap, the factor relaxes back to 1.
"""
from __future__ import annotations

import math

MAX_FACTOR = 64.0
RELAX_BELOW = 0.8       # share of the cap under which detail may come back


def cap_factor(factor: float, total: float, cap: float, settled: bool = True) -> float:
    """Next SSE multiplier. ``total``: elements visible now; ``cap``: the limit
    (0 or less: no cap); ``settled``: nothing is loading, so a low total is the
    real one and not a view still filling."""
    if cap <= 0:
        return 1.0
    if total > cap:         # elements fall roughly with the square of the SSE
        return min(MAX_FACTOR, factor * min(2.0, max(1.05, math.sqrt(total / cap))))
    if settled and factor > 1.0 and total < RELAX_BELOW * cap:
        return max(1.0, factor * max(0.8, math.sqrt(max(total, 1.0) / cap)))
    return factor


# ── build budget ─────────────────────────────────────────────────────────────
# After every streaming step that builds, shows or hides a tile, Blender updates its dependency graph and
# redraws the viewport: with a thousand tiles that is 150 to 250 ms, whatever the number of tiles the step
# changed (Performance page). A step that builds for 48 ms then spends a sixth of the main thread's time on
# tiles. While nobody touches Blender, a step may build for as long as Blender took after the last ones: half
# the time goes to tiles, and the view still updates about twice a second.
IDLE_CAP = 5.0          # ... at most this many times the Imports / tick budget
SATURATED = 1.2         # a step starting later than this many timer intervals after the last: Blender was busy
SMOOTH = 0.5            # weight of the newest measure


def blender_ms(gap_s: float, step_s: float, interval_s: float, previous=None) -> float:
    """Blender's own time after a streaming step that changed the scene (update, redraw), in ms, smoothed.
    ``gap_s``: from that step's start to the next one's; ``step_s``: the step itself. A loop that keeps up
    with its timer waited for it: nothing to count."""
    own = 0.0 if gap_s <= SATURATED * interval_s else max(0.0, gap_s - step_s) * 1e3
    return own if previous is None else (1.0 - SMOOTH) * previous + SMOOTH * own


def build_budget_ms(full: float, nav: float = 0.0, navigating: bool = False, idle: bool = False,
                    blender: float = 0.0) -> float:
    """Milliseconds of tile building for one streaming step. ``full``: the Imports / tick budget; ``nav``:
    the budget while the view moves (0: none); ``idle``: no click, wheel or key for a while and the view at rest;
    ``blender``: ``blender_ms``."""
    if navigating and nav > 0:
        return min(full, nav)
    if idle:
        return min(max(full, blender), IDLE_CAP * full)
    return full


# ── cesium-native's cache: is it too small for this view? ─────────────────────
CACHE_FULL_SHARE = 0.9      # of the cache size, counted by cesium-native
CACHE_UNLOADS = 20          # tiles unloaded in the window below
CACHE_WINDOW_S = 10.0


def note_unloads(times: list, now: float, count: int) -> None:
    """Remember ``count`` tiles unloaded at ``now`` in ``times`` ([time, count] pairs), and forget what is older
    than the window."""
    if count > 0:
        times.append([now, int(count)])
    while times and now - times[0][0] > CACHE_WINDOW_S:
        times.pop(0)


def cache_too_small(used_bytes: float, cache_mb: float, times: list, now: float) -> int:
    """How many tiles were unloaded in the last CACHE_WINDOW_S seconds while cesium-native's cache was full, or
    0 when nothing says the cache is too small. cesium-native keeps the tiles that left the view up to its
    cache size, and counts their decoded textures in it (about 0.6 MB per Google tile): once full, a tile
    that leaves the view is unloaded at once, and loaded again when the view comes back. That is memory of
    the computer, not of the graphics card."""
    if cache_mb <= 0 or used_bytes < CACHE_FULL_SHARE * cache_mb * 1024 * 1024:
        return 0
    n = sum(c for t, c in times if now - t <= CACHE_WINDOW_S)
    return n if n >= CACHE_UNLOADS else 0
