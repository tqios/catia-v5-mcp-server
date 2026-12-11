"""Offline tests for catia_sketch_polyline and catia_extrude_profile."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.profile import ProfileTools, normalize_loop
from catia_mcp.tools.sketcher import SketcherTools


# ------------------------------------------------------------------ polyline
class FakeFactory:
    def __init__(self) -> None:
        self.lines: list[tuple] = []

    def CreateLine(self, *coords):
        self.lines.append(coords)


def make_sketcher():
    sketcher = SketcherTools(CATIAConnection())
    sketcher._active_factory = FakeFactory()
    sketcher._active_sketch = object()
    return sketcher


def test_an_open_polyline_joins_consecutive_points():
    sketcher = make_sketcher()

    message = sketcher.execute("catia_sketch_polyline", {"points": [[0, 0], [10, 0], [10, 5]]})

    assert sketcher._active_factory.lines == [(0, 0, 10, 0), (10, 0, 10, 5)]
    assert "3 points (2 lines)" in message and "closed" not in message


def test_a_closed_polyline_returns_to_the_start():
    sketcher = make_sketcher()

    sketcher.execute("catia_sketch_polyline", {"points": [[0, 0], [40, 0], [0, 30]], "closed": True})

    assert sketcher._active_factory.lines == [(0, 0, 40, 0), (40, 0, 0, 30), (0, 30, 0, 0)]


def test_polyline_point_counts_are_checked():
    sketcher = make_sketcher()
    with pytest.raises(ValueError, match="at least 2"):
        sketcher.execute("catia_sketch_polyline", {"points": [[0, 0]]})
    with pytest.raises(ValueError, match="at least 3"):
        sketcher.execute("catia_sketch_polyline", {"points": [[0, 0], [1, 1]], "closed": True})


# ------------------------------------------------------------------ loop validation
@pytest.mark.parametrize(
    "loop",
    [
        {"shape": "star"},
        "circle",
        {"shape": "polyline", "points": [[0, 0], [1, 1]]},
        {"shape": "polyline", "points": [[0, 0], [1, 1], [2, 2]]},  # collinear: no area
        {"shape": "polyline", "points": [[0, 0], [1, 0], [1]]},
        {"shape": "rectangle", "x1": 0, "y1": 0, "x2": 0, "y2": 5},
        {"shape": "rectangle", "x1": 0, "y1": 0, "x2": 5},
        {"shape": "centered_rectangle", "width": 10, "height": 0},
        {"shape": "circle", "radius": 0},
        {"shape": "circle", "radius": "5"},
        {"shape": "circle", "radius": float("nan")},
    ],
)
def test_bad_loops_are_rejected_with_their_position(loop):
    with pytest.raises(ValueError, match=r"loops\[3\]"):
        normalize_loop(3, loop)


def test_good_loops_are_normalised():
    assert normalize_loop(0, {"shape": "circle", "radius": 5}) == ("circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
    shape, params = normalize_loop(0, {"shape": "polyline", "points": [[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]]})
    assert shape == "polyline" and len(params["points"]) == 6


# ------------------------------------------------------------------ the composite tool
class Recorder:
    def __init__(self, replies: dict[str, object] | None = None, fail_on: str | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.replies = replies or {}
        self.fail_on = fail_on

    def execute(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        if name == self.fail_on:
            raise RuntimeError(f"{name} refused")
        return self.replies.get(name, f"{name} ok")


def make_tools(*, fail_sketcher: str | None = None, fail_part_design: str | None = None):
    sketcher = Recorder(
        {
            "catia_create_sketch": "Sketch created on XY (front) plane. Ready for geometry. Sketch axes in 3D: ...",
            "catia_close_sketch": "Sketch 'Sketch.4' closed. You can now apply Part Design features",
        },
        fail_on=fail_sketcher,
    )
    part_design = Recorder(
        {"catia_pad": "Pad created: 10 mm (normal). Feature: 'Pad.1' Volume 0.0 -> 58429.2 mm3 (+58429.2)."},
        fail_on=fail_part_design,
    )
    return ProfileTools(CATIAConnection(), sketcher, part_design), sketcher, part_design


PLATE = {
    "loops": [
        {"shape": "rectangle", "x1": -50, "y1": -30, "x2": 50, "y2": 30},
        {"shape": "circle", "cx": 20, "cy": 0, "radius": 5},
        {"shape": "circle", "cx": -20, "cy": 0, "radius": 5},
    ],
    "length": 10,
}


def test_a_plate_with_holes_is_one_sketch_and_one_pad():
    tools, sketcher, part_design = make_tools()

    message = tools.execute("catia_extrude_profile", PLATE)

    assert [name for name, _ in sketcher.calls] == [
        "catia_create_sketch", "catia_sketch_rectangle", "catia_sketch_circle", "catia_sketch_circle",
        "catia_close_sketch",
    ]
    assert sketcher.calls[2][1] == {"cx": 20.0, "cy": 0.0, "radius": 5.0}
    assert part_design.calls == [
        ("catia_pad", {"height": 10.0, "symmetric": False, "sketch_name": "Sketch.4"})
    ]  # the sketch is named: the 'last sketch' is stale right after it is closed
    assert message.startswith("Profile 'Sketch.4' on XY (front) plane: 3 loop(s) (rectangle, circle, circle). Pad created")
    assert "Volume 0.0 -> 58429.2" in message


def test_the_support_arguments_go_to_create_sketch_and_nothing_else_does():
    tools, sketcher, _ = make_tools()

    tools.execute("catia_extrude_profile", {**PLATE, "face": "Face.6"})
    tools.execute("catia_extrude_profile", {**PLATE, "plane": "yz", "offset": 12})

    assert sketcher.calls[0] == ("catia_create_sketch", {"face": "Face.6"})
    creates = [args for name, args in sketcher.calls if name == "catia_create_sketch"]
    assert creates[1] == {"plane": "yz", "offset": 12}


def test_a_polyline_is_drawn_closed():
    tools, sketcher, _ = make_tools()

    tools.execute("catia_extrude_profile", {
        "loops": [{"shape": "polyline", "points": [[0, 0], [40, 0], [0, 30]]}], "length": 10})

    assert ("catia_sketch_polyline", {"points": [[0.0, 0.0], [40.0, 0.0], [0.0, 30.0]], "closed": True}) in sketcher.calls


def test_a_pocket_uses_depth_and_the_direction_is_passed_on():
    tools, _, part_design = make_tools()

    tools.execute("catia_extrude_profile", {**PLATE, "mode": "pocket", "direction": "reverse"})

    assert part_design.calls == [
        ("catia_pocket", {"depth": 10.0, "symmetric": False, "direction": "reverse", "sketch_name": "Sketch.4"})
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"length": 0}, {"length": -3}, {"length": "10"}, {"mode": "rib"},
        {"mode": "pocket", "direction": "both"}, {"direction": "up"},
        {"loops": [{"shape": "circle", "radius": 0}]},
    ],
)
def test_bad_input_is_rejected_before_any_sketch_is_created(bad):
    tools, sketcher, part_design = make_tools()

    with pytest.raises(ValueError):
        tools.execute("catia_extrude_profile", {**PLATE, **bad})

    assert sketcher.calls == [] and part_design.calls == []


def test_a_failure_while_drawing_closes_the_sketch_and_says_so():
    tools, sketcher, part_design = make_tools(fail_sketcher="catia_sketch_circle")

    with pytest.raises(RuntimeError, match="Drawing the profile failed.*catia_sketch_circle refused.*left closed"):
        tools.execute("catia_extrude_profile", PLATE)

    assert sketcher.calls[-1][0] == "catia_close_sketch" and part_design.calls == []


def test_a_failing_pad_names_the_sketch_that_was_left_behind():
    tools, _, _ = make_tools(fail_part_design="catia_pad")

    with pytest.raises(RuntimeError, match="'Sketch.4' was drawn and closed, but the pad failed: catia_pad refused"):
        tools.execute("catia_extrude_profile", PLATE)
