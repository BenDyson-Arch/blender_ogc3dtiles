"""Memory cap (tileset.memory): the multiplier steps up over the budget and back under it."""
from blender_ogc3dtiles.tileset import memory


def test_steps_up_over_the_budget_and_is_bounded():
    f = 1.0
    for _ in range(100):
        f = memory.mem_factor(f, 9000.0, 8000.0)
    assert f == memory.MAX_FACTOR
    assert memory.mem_factor(1.0, 9000.0, 8000.0) == memory.STEP


def test_relaxes_only_when_settled_and_well_under():
    assert memory.mem_factor(2.0, 7900.0, 8000.0) == 2.0                 # inside the band: hold
    assert memory.mem_factor(2.0, 1000.0, 8000.0, settled=False) == 2.0
    assert abs(memory.mem_factor(2.0, 1000.0, 8000.0) - 2.0 / memory.STEP) < 1e-9
    assert memory.mem_factor(1.05, 1000.0, 8000.0) == 1.0


def test_no_budget_or_no_figure_means_no_cap():
    assert memory.mem_factor(3.0, 9000.0, 0.0) == 1.0
    assert memory.mem_factor(3.0, None, 8000.0) == 1.0


def test_budget_setting_and_automatic_share():
    assert memory.budget_mb(8.0) == 8192.0
    ram = memory.physical_mb()
    if ram:
        assert abs(memory.budget_mb(0.0) - ram * memory.AUTO_SHARE) < 1e-6
