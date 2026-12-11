"""Offline unit tests for catia_hole direction handling.

Live evidence (V5-6R2024, B34 SP4): AddNewHoleFromSketch drills opposite to the
sketch plane's normal, so a hole sketched on a face with material on the
normal's side removed nothing and still reported success. Hole.Reverse() flips
it. These tests fake the volume CATIA would measure for each direction.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools

SOLID = 100000.0
EXPECTED = math.pi * 3**2 * 10  # D6 x 10 mm blind hole


class FakeCollection:
    def __init__(self, items: list | None = None) -> None:
        self._items = list(items or [])

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, key: int | str):
        if isinstance(key, int):
            return self._items[key - 1]
        for item in self._items:
            if getattr(item, "Name", None) == key:
                return item
        raise KeyError(key)


class FakeConnection(CATIAConnection):
    def __init__(self, part, body) -> None:
        super().__init__()
        self._part, self._body = part, body

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._body

    def refresh_display(self) -> None:  # type: ignore[override]
        return None


def make_tools(*, removed_default: float, removed_reversed: float):
    """A part whose hole removes ``removed_default`` / ``removed_reversed`` mm3."""
    state = {"reversed": False, "hole": None, "reverse_calls": 0}

    class Hole:
        Name = "Hole.1"
        BottomType = 0
        Diameter = SimpleNamespace(Value=0)

        def Reverse(self) -> None:
            state["reversed"] = not state["reversed"]
            state["reverse_calls"] += 1

    class Factory:
        def AddNewHoleFromSketch(self, sketch, depth):
            state["hole"] = Hole()
            return state["hole"]

    sketch = SimpleNamespace(Name="Sketch.2", Parent=None)
    body = SimpleNamespace(
        Name="PartBody",
        Sketches=FakeCollection([sketch]),
        Shapes=FakeCollection([SimpleNamespace(Name="Pad.1")]),
    )
    part = SimpleNamespace(
        MainBody=body, InWorkObject=None, ShapeFactory=Factory(), UpdateObject=lambda obj: None,
        Update=lambda: None,
    )
    tools = PartDesignTools(FakeConnection(part, body))

    def volume(_part, _body):
        if state["hole"] is None:
            return SOLID
        return SOLID - (removed_reversed if state["reversed"] else removed_default)

    tools._body_volume_mm3 = volume  # type: ignore[method-assign]
    return tools, state


def run(tools, **extra):
    return tools.execute("catia_hole", {"diameter": 6, "depth": 10, **extra})


def test_hole_that_drills_out_of_the_material_is_flipped_automatically():
    tools, state = make_tools(removed_default=0.0, removed_reversed=EXPECTED)

    message = run(tools)

    assert state["reverse_calls"] == 1 and state["reversed"] is True
    assert "auto-flipped" in message
    assert f"Removed {EXPECTED:.1f} mm3" in message
    assert "WARNING" not in message


def test_hole_that_already_cuts_is_left_alone():
    tools, state = make_tools(removed_default=EXPECTED, removed_reversed=0.0)

    message = run(tools)

    assert state["reverse_calls"] == 0
    assert "auto-flipped" not in message
    assert f"Removed {EXPECTED:.1f} mm3" in message


def test_hole_with_no_effect_in_either_direction_says_so_and_restores_the_direction():
    tools, state = make_tools(removed_default=0.0, removed_reversed=0.0)

    message = run(tools)

    assert message.startswith("FEATURE_NO_EFFECT")
    assert "either direction" in message
    assert state["reverse_calls"] == 2 and state["reversed"] is False  # flipped, then restored


def test_explicit_reverse_is_honoured_and_never_second_guessed():
    tools, state = make_tools(removed_default=EXPECTED, removed_reversed=0.0)

    message = run(tools, reverse=True)

    assert state["reverse_calls"] == 1 and state["reversed"] is True
    assert message.startswith("FEATURE_NO_EFFECT")
    assert "requested direction" in message


def test_depth_counted_from_a_sketch_plane_inside_the_solid_triggers_a_warning():
    # The B34 observation: a D6 x 10 hole sketched on a mid-plane removed 60 mm of material.
    removed = math.pi * 3**2 * 60
    tools, state = make_tools(removed_default=removed, removed_reversed=0.0)

    message = run(tools)

    assert state["reverse_calls"] == 0
    assert "WARNING" in message and "sketch plane" in message


@pytest.mark.parametrize("hole_type", ["counterbored", "countersunk", "tapered"])
def test_no_depth_warning_for_hole_types_with_a_different_volume(hole_type):
    tools, _ = make_tools(removed_default=EXPECTED * 1.5, removed_reversed=0.0)

    assert "WARNING" not in run(tools, type=hole_type)
