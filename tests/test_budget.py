"""Element cap: the SSE multiplier grows over the cap and relaxes under it."""
from blender_ogc3dtiles.tileset.budget import IDLE_CAP, MAX_FACTOR, blender_ms, build_budget_ms, cap_factor


def test_no_cap_means_no_coarsening():
    assert cap_factor(3.0, 5e6, 0.0) == 1.0


def test_over_the_cap_coarsens_and_is_bounded():
    assert cap_factor(1.0, 4e6, 1e6) == 2.0                 # one step at most doubles
    assert 1.05 <= cap_factor(1.0, 1.01e6, 1e6) < 1.06      # and always moves
    f = 1.0
    for _ in range(40):
        f = cap_factor(f, 9e9, 1e6)
    assert f == MAX_FACTOR


def test_relaxes_only_when_settled_and_well_under():
    assert cap_factor(2.0, 0.9e6, 1e6) == 2.0               # inside the band: hold
    assert cap_factor(2.0, 0.3e6, 1e6, settled=False) == 2.0
    assert cap_factor(2.0, 0.3e6, 1e6) == 1.6
    assert cap_factor(1.1, 0.0, 1e6) == 1.0


def test_converges_on_a_square_law_scene():
    cap, full, f = 1e6, 20e6, 1.0
    for _ in range(30):
        f = cap_factor(f, full / f ** 2, cap)
    assert 0.8 * cap <= full / f ** 2 <= cap


def test_build_budget_follows_blender_only_when_idle():
    assert build_budget_ms(48.0, 8.0, navigating=True, idle=True, blender=200.0) == 8.0     # moving: the small one
    assert build_budget_ms(48.0, 0.0, navigating=True, blender=200.0) == 48.0               # no navigation budget
    assert build_budget_ms(48.0, 8.0, blender=200.0) == 48.0                                # someone is working
    assert build_budget_ms(48.0, 8.0, idle=True, blender=200.0) == 200.0                    # as long as Blender took
    assert build_budget_ms(48.0, 8.0, idle=True, blender=20.0) == 48.0                      # never under the setting
    assert build_budget_ms(48.0, 8.0, idle=True, blender=9000.0) == IDLE_CAP * 48.0         # and bounded
    assert build_budget_ms(12.0, 8.0, idle=True, blender=9000.0) == IDLE_CAP * 12.0         # Imports / tick 1: 60 ms


def test_blender_time_counts_only_a_busy_loop():
    assert blender_ms(0.050, 0.010, 0.05) == 0.0             # the loop waited for its timer
    assert blender_ms(0.300, 0.060, 0.05) == 240.0
    assert blender_ms(0.300, 0.060, 0.05, previous=100.0) == 170.0
    assert blender_ms(0.050, 0.010, 0.05, previous=100.0) == 50.0    # and comes down when Blender keeps up
