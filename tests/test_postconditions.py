"""Offline tests: modeling tools check the body's volume before and after.

A result that says "created" proves only that CATIA accepted the call. On V5-6R2024 a hole drilled
out of the material reported success while removing 0.0 mm3, and a fillet on a concave edge added
material. Each modeling tool now reports the measured change, and a feature that changed nothing
starts with FEATURE_NO_EFFECT.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools, _VOLUME_EXPECTATION


class FakeConnection(CATIAConnection):
    def __init__(self) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._body = SimpleNamespace(Name="PartBody")
        self._part = SimpleNamespace(MainBody=self._body)

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._body


def make_tools(volumes: list[float | None], message: str = "Pad created: 10 mm (normal). Feature: 'Pad.2'"):
    """Volumes are served in order: before the call, after the call."""
    tools = PartDesignTools(FakeConnection())
    queue = list(volumes)
    tools._body_volume_mm3 = lambda part, body: queue.pop(0)  # type: ignore[method-assign]
    tools._dispatch = lambda name, arguments: message  # type: ignore[method-assign]
    return tools


def test_a_pad_that_adds_material_reports_the_change():
    result = make_tools([72000.0, 72392.7]).execute("catia_pad", {"height": 5})

    assert result == "Pad created: 10 mm (normal). Feature: 'Pad.2' Volume 72000.0 -> 72392.7 mm3 (+392.7)."


def test_a_pad_inside_the_solid_is_flagged_as_having_no_effect():
    result = make_tools([72000.0, 72000.0]).execute("catia_pad", {"height": 5})

    assert result.startswith("FEATURE_NO_EFFECT: Pad created")
    assert "volume stayed 72000.0 mm3" in result and "catia_delete_feature" in result


@pytest.mark.parametrize("name", sorted(_VOLUME_EXPECTATION))
def test_every_checked_tool_flags_a_feature_that_changed_nothing(name):
    assert make_tools([100.0, 100.0], f"{name} done").execute(name, {}).startswith("FEATURE_NO_EFFECT")


def test_a_tiny_real_change_is_not_mistaken_for_no_effect():
    # 0.2 mm3 out of 72000: well above the 1e-3 mm3 measurement noise
    assert "NO_EFFECT" not in make_tools([72000.0, 71999.8]).execute("catia_fillet", {})


def test_a_fillet_may_add_or_remove_material():
    assert "(+51.5)" in make_tools([1000.0, 1051.5]).execute("catia_fillet", {})  # concave edge
    result = make_tools([1000.0, 914.2]).execute("catia_fillet", {})  # convex edge
    assert "(-85.8)" in result and "WARNING" not in result


def test_a_pad_that_removes_material_is_called_out():
    result = make_tools([1000.0, 900.0]).execute("catia_pad", {})
    assert "WARNING: this feature should add material but removed some." in result


def test_a_groove_that_adds_material_is_called_out():
    result = make_tools([1000.0, 1100.0]).execute("catia_groove", {})
    assert "WARNING: this feature should remove material but added some." in result


def test_unknown_volumes_leave_the_message_alone():
    # the first feature of a part has no solid to measure before it exists
    assert make_tools([None, 4000.0]).execute("catia_pad", {}) == "Pad created: 10 mm (normal). Feature: 'Pad.2'"
    assert make_tools([4000.0, None]).execute("catia_pad", {}) == "Pad created: 10 mm (normal). Feature: 'Pad.2'"


def test_tools_without_a_volume_expectation_are_not_measured():
    tools = PartDesignTools(FakeConnection())
    tools._body_volume_mm3 = lambda part, body: pytest.fail("volume measured")  # type: ignore[method-assign]
    tools._dispatch = lambda name, arguments: "listed"  # type: ignore[method-assign]

    assert tools.execute("catia_list_features", {}) == "listed"


def test_the_checks_do_not_swallow_a_failing_tool():
    tools = PartDesignTools(FakeConnection())
    tools._body_volume_mm3 = lambda part, body: 1000.0  # type: ignore[method-assign]

    def failing(name, arguments):
        raise RuntimeError("CATIA rejected it")

    tools._dispatch = failing  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="CATIA rejected it"):
        tools.execute("catia_pad", {})


def test_pocket_and_hole_keep_their_own_checks():
    assert "catia_pocket" not in _VOLUME_EXPECTATION and "catia_hole" not in _VOLUME_EXPECTATION


def test_patterns_and_booleans_use_the_same_report():
    tools = PartDesignTools(FakeConnection())
    assert tools._with_volume_effect("Circular pattern 'P' created.", 100.0, 100.0, "change").startswith(
        "FEATURE_NO_EFFECT: Circular pattern"
    )
    assert tools._with_volume_effect("Boolean Add created.", 100.0, 160.0, "change").endswith("(+60.0).")
