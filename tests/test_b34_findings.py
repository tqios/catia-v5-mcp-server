"""Offline tests for three defects found by the live smoke test on V5-6R2024 (B34 SP4).

1. catia_chamfer passed mode 0, which is "two lengths": the angle argument became a second
   length (a 2 mm / 45 deg chamfer on a 40 mm edge removed 1800 mm3 instead of 80 mm3).
2. Component positions were read through a ByRef array that late binding leaves at zero, so
   catia_list_components reported (0, 0, 0) and catia_move_component wrote back a matrix of zeros.
3. catia_sketch_constraint index 1 is the sketch's AbsoluteAxis, which cannot be constrained.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


class FakeCollection:
    def __init__(self, items: list | None = None) -> None:
        self._items = list(items or [])

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, key):
        if isinstance(key, int):
            return self._items[key - 1]
        for item in self._items:
            if getattr(item, "Name", None) == key:
                return item
        raise KeyError(key)


class FakeConnection(CATIAConnection):
    def __init__(self, *, part=None, product=None) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._part, self._product = part, product

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._part.MainBody

    def get_active_product(self):  # type: ignore[override]
        return self._product

    def refresh_display(self) -> None:  # type: ignore[override]
        return None


# ------------------------------------------------------------------ chamfer
def make_chamfer_tools(*, reject_feature_target: bool = False):
    calls: list[tuple] = []

    class Factory:
        def AddNewChamfer(self, target, propagation, mode, orientation, length, angle):
            if reject_feature_target and target[0] == "feature":
                raise RuntimeError("AddNewChamfer failed")
            calls.append((target, propagation, mode, orientation, length, angle))
            return SimpleNamespace(Name="Chamfer.1")

    body = SimpleNamespace(Name="PartBody", Shapes=FakeCollection([SimpleNamespace(Name="Pad.1")]))
    part = SimpleNamespace(
        MainBody=body, ShapeFactory=Factory(), UpdateObject=lambda obj: None,
        CreateReferenceFromObject=lambda obj: ("feature", obj.Name),
    )
    tools = PartDesignTools(FakeConnection(part=part))
    tools._topo_reference = lambda kind, index: (kind, index)  # type: ignore[method-assign]
    return tools, calls


def test_chamfer_uses_the_length_and_angle_mode():
    tools, calls = make_chamfer_tools()

    tools.execute("catia_chamfer", {"length": 2, "angle": 45, "edge_name": "Edge.1"})

    target, propagation, mode, orientation, length, angle = calls[0]
    assert target == ("Edge", 1)
    assert mode == 1  # catLengthAngleChamfer; 0 would read 45 as a second length in mm
    assert (length, angle) == (2, 45)


def test_chamfer_of_the_whole_feature_explains_the_b34_limit():
    tools, _ = make_chamfer_tools(reject_feature_target=True)

    with pytest.raises(RuntimeError, match="edge_name"):
        tools.execute("catia_chamfer", {"length": 2})


# ------------------------------------------------------------------ assembly positions
IDENTITY_AT = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 10.0, 20.0, 30.0]


def make_assembly(monkeypatch, matrix):
    written: list[list[float]] = []
    position = SimpleNamespace(SetComponents=lambda values: written.append(list(values)))
    component = SimpleNamespace(Name="Part1.1", PartNumber="Part1", Position=position)
    product = SimpleNamespace(Name="Product1", Products=FakeCollection([component]))
    monkeypatch.setattr(
        "catia_mcp.tools.assembly.read_measurable_array",
        lambda app, obj, method, count: list(matrix),
    )
    return AssemblyTools(FakeConnection(product=product)), written


def test_listed_positions_come_from_the_array_read_inside_catia(monkeypatch):
    import json

    tools, _ = make_assembly(monkeypatch, IDENTITY_AT)

    entry = json.loads(tools.execute("catia_list_components", {}))[0]

    assert entry["position"] == {"x": 10.0, "y": 20.0, "z": 30.0}


def test_an_unreadable_position_is_reported_not_shown_as_zero(monkeypatch):
    import json

    tools, _ = make_assembly(monkeypatch, [0.0] * 12)

    entry = json.loads(tools.execute("catia_list_components", {}))[0]

    assert entry["position"] is None and "all-zero" in entry["position_error"]


def test_move_adds_the_translation_and_keeps_the_rotation(monkeypatch):
    tools, written = make_assembly(monkeypatch, IDENTITY_AT)

    tools.execute("catia_move_component", {"component_name": "Part1.1", "tx": 100, "tz": -5})

    assert written == [[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 110.0, 20.0, 25.0]]


def test_move_never_writes_a_matrix_it_could_not_read(monkeypatch):
    tools, written = make_assembly(monkeypatch, [0.0] * 12)

    with pytest.raises(RuntimeError, match="all-zero"):
        tools.execute("catia_move_component", {"component_name": "Part1.1", "tx": 100})
    assert written == []  # a zero rotation matrix would destroy the placement


# ------------------------------------------------------------------ sketch constraint index
def test_constraint_on_the_absolute_axis_says_which_index_to_use():
    axis = SimpleNamespace(Name="AbsoluteAxis")
    line = SimpleNamespace(Name="Line.1")
    sketch = SimpleNamespace(
        Constraints=SimpleNamespace(AddMonoEltCst=lambda *args: pytest.fail("must not reach CATIA")),
        GeometricElements=FakeCollection([axis, line]),
    )
    part = SimpleNamespace(CreateReferenceFromObject=lambda obj: ("ref", obj.Name))
    tools = SketcherTools(FakeConnection(part=part))
    tools._active_sketch = sketch
    tools._ensure_sketch_open = lambda: None  # type: ignore[method-assign]

    with pytest.raises(ValueError, match="AbsoluteAxis.*catia_sketch_get_geometry"):
        tools.execute("catia_sketch_constraint", {"type": "horizontal", "geometry_index_1": 1})


# ------------------------------------------------------------------ measured distance units
def test_measure_distance_is_already_in_millimetres():
    """B34: two faces 60 mm apart read 60.0 from GetMinimumDistance (it is not MKS)."""
    from catia_mcp.tools.measurement import MeasurementTools

    measurable = SimpleNamespace(GetMinimumDistance=lambda ref: 60.0)
    spa = SimpleNamespace(GetMeasurable=lambda ref: measurable)
    tools = MeasurementTools(FakeConnection(part=SimpleNamespace()))
    tools._spa_workbench = lambda: spa  # type: ignore[method-assign]
    tools._resolve_reference = lambda part, name: name  # type: ignore[method-assign]

    message = tools.execute("catia_measure_distance", {"element1": "Face.3", "element2": "Face.5"})

    assert message.endswith("60.0000 mm"), message
