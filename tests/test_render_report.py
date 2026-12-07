"""Frames rendered at Max wait: the list the Render panel and the operator's report read."""
from blender_ogc3dtiles import render_report as rr


def setup_function(_fn):
    rr.reset()


def test_nothing_to_say_when_every_frame_had_its_tiles():
    assert rr.lines() == []
    assert rr.summary() == ""


def test_one_frame():
    rr.note(12, 40)
    assert rr.lines() == ["Max wait reached on 1 frame", "12 (40 tiles)"]
    assert rr.summary() == "Max wait reached on 1 frame: frame 12 (40 tiles)"


def test_frames_in_render_order_with_unknown_and_large_counts():
    rr.note(3, 1234)
    rr.note(1, None)
    rr.note(2, "?")
    assert rr.frames() == [(3, 1234), (1, None), (2, None)]
    assert rr.lines() == ["Max wait reached on 3 frames", "3 (1,234 tiles), 1 (?), 2 (?)"]


def test_a_frame_rendered_twice_keeps_its_last_count():
    rr.note(5, 9)
    rr.note(5, 2)
    assert rr.frames() == [(5, 2)]


def test_long_lists_are_cut():
    for f in range(1, 11):
        rr.note(f, f)
    head, rest = rr.lines(limit=4)
    assert head == "Max wait reached on 10 frames"
    assert rest == "1 (1 tile), 2 (2), 3 (3), 4 (4), and 6 more"


def test_reset_starts_a_new_render():
    rr.note(1, 1)
    rr.reset()
    assert rr.frames() == []


def test_a_frame_with_no_tile_left_was_still_settling():
    rr.note(1, 0)
    rr.note(2, 7)
    rr.note(3, 2)
    assert rr.lines()[1] == "1 (settling), 2 (7 tiles), 3 (2)"
