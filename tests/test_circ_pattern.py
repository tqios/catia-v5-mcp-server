"""Offline unit tests for the catia_circ_pattern rotation-axis strategies.

Live evidence (V5-6R2024, B34 SP4): a pattern whose axis reference came from a
throw-away donor document is rejected at update time, while an axis built in
the patterned part itself (origin plane, or a GSD line) works, including in a
part that already has geometrical sets.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools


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

    def Add(self):
        geoset = SimpleNamespace(Name="Geometrical Set.new", appended=[])
        geoset.AppendHybridShape = geoset.appended.append
        self._items.append(geoset)
        return geoset


class FakeConnection(CATIAConnection):
    """Real connection class; only the COM-touching members are replaced."""

    def __init__(self, part, body, selection) -> None:
        super().__init__()
        self._part, self._body, self._selection = part, body, selection

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._body

    def refresh_display(self) -> None:  # type: ignore[override]
        return None

    @property
    def hso(self):  # type: ignore[override]
        return self._selection


def make_tools(*, with_geoset: bool = False, fail_updates: int = 0):
    """Part with a Pad.1 seed. The first ``fail_updates`` pattern updates fail."""
    planes = {n: SimpleNamespace(Name=n) for n in ("PlaneXY", "PlaneYZ", "PlaneZX")}
    body = SimpleNamespace(Name="PartBody", Shapes=FakeCollection([SimpleNamespace(Name="Pad.1")]))
    existing = [SimpleNamespace(Name="Geometrical Set.1", appended=[])] if with_geoset else []
    hybrid_bodies = FakeCollection(existing)

    pattern_calls: list[tuple] = []
    points: list[tuple] = []
    updates = {"failed": 0}
    deleted: list = []

    class Factory:
        def AddNewCircPattern(self, *args):
            pattern_calls.append(args)
            return SimpleNamespace(Name=f"CircPattern.{len(pattern_calls)}")

    class HybridFactory:
        def AddNewPointCoord(self, x, y, z):
            points.append((x, y, z))
            return SimpleNamespace(Name=f"Point.{len(points)}", xyz=(x, y, z))

        def AddNewLinePtPt(self, ref1, ref2):
            return SimpleNamespace(Name="Line.1", refs=(ref1, ref2))

    def update_object(obj):
        if obj.Name.startswith("CircPattern") and updates["failed"] < fail_updates:
            updates["failed"] += 1
            raise RuntimeError("UpdateObject failed")

    part = SimpleNamespace(
        MainBody=body,
        InWorkObject=None,
        HybridBodies=hybrid_bodies,
        HybridShapeFactory=HybridFactory(),
        ShapeFactory=Factory(),
        OriginElements=SimpleNamespace(**planes),
        CreateReferenceFromObject=lambda obj: ("obj", obj),
        CreateReferenceFromName=lambda name: ("name", name),
        UpdateObject=update_object,
        Update=lambda: None,
    )
    selection = SimpleNamespace(
        Clear=lambda: None,
        Add=lambda obj: deleted.append(("added", obj.Name)),
        Delete=lambda: deleted.append("deleted"),
    )
    tools = PartDesignTools(FakeConnection(part, body, selection))
    donor_calls: list[tuple] = []

    def fake_donor(axis, center):
        donor_calls.append((axis, center))
        return ("donor_axis_ref", "donor_center_ref")

    tools._mint_axis_reference = fake_donor  # type: ignore[method-assign]
    return tools, part, planes, pattern_calls, points, donor_calls, deleted


@pytest.mark.parametrize(
    ("axis", "plane"), [("x", "PlaneYZ"), ("y", "PlaneZX"), ("z", "PlaneXY")]
)
def test_axis_through_origin_uses_the_origin_plane_and_adds_nothing(axis, plane):
    # A geometrical set is present on purpose: it is fine on B34.
    tools, part, planes, pattern_calls, points, donor_calls, _ = make_tools(with_geoset=True)

    message = tools.execute("catia_circ_pattern", {"count": 4, "axis": axis})

    args = pattern_calls[0]
    assert args[1:3] == (1, 4)  # one radial copy, four angular copies
    assert args[3:5] == (0.0, 90.0)  # radial step, angular step
    assert args[7] == ("name", "")  # empty center reference
    assert args[8] == ("obj", planes[plane])  # axis = normal of the origin plane
    assert points == [] and part.HybridBodies.Count == 1  # nothing added to the part
    assert donor_calls == []
    assert "in-document axis" in message


def test_custom_center_builds_one_axis_line_in_a_reusable_geoset():
    tools, part, _, pattern_calls, points, donor_calls, _ = make_tools()

    tools.execute("catia_circ_pattern", {"count": 3, "axis": "z", "center": [10, 0, 0]})

    assert points == [(10.0, 0.0, -50.0), (10.0, 0.0, 50.0)]  # axis parallel to Z through x=10
    geoset = part.HybridBodies.Item(1)
    assert geoset.Name == "CATIA_MCP_Pattern_Axes"
    assert [shape.Name for shape in geoset.appended] == ["Point.1", "Point.2", "Line.1"]
    assert pattern_calls[0][7] == ("name", "")
    assert pattern_calls[0][8][1].Name == "Line.1"
    assert donor_calls == []

    tools.execute("catia_circ_pattern", {"count": 3, "axis": "z", "center": [10, 0, 0]})
    assert part.HybridBodies.Count == 1  # the geoset is reused, not duplicated


def test_donor_axis_is_the_fallback_when_the_part_has_no_geometrical_set():
    tools, _, _, pattern_calls, _, donor_calls, deleted = make_tools(fail_updates=1)

    message = tools.execute("catia_circ_pattern", {"count": 4, "axis": "z"})

    assert donor_calls == [("z", [0.0, 0.0, 0.0])]
    assert len(pattern_calls) == 2
    assert pattern_calls[1][7:9] == ("donor_center_ref", "donor_axis_ref")
    assert deleted == [("added", "CircPattern.1"), "deleted"]  # the rejected feature is removed
    assert "donor-document axis" in message


def test_every_strategy_failing_reports_each_reason():
    tools, _, _, _, _, donor_calls, _ = make_tools(with_geoset=True, fail_updates=1)

    with pytest.raises(RuntimeError) as error:
        tools.execute("catia_circ_pattern", {"count": 4, "axis": "z"})

    text = str(error.value)
    assert "in-document axis" in text and "donor-document axis" in text
    assert "geometrical sets" in text  # the donor strategy refuses such parts
    assert donor_calls == []


def test_invalid_arguments_are_still_rejected():
    tools, *_ = make_tools()
    with pytest.raises(ValueError, match="axis"):
        tools.execute("catia_circ_pattern", {"count": 4, "axis": "w"})
    with pytest.raises(ValueError, match="count"):
        tools.execute("catia_circ_pattern", {"count": 0})
