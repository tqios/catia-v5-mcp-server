"""Offline tests for choosing a sketch's support: origin plane, offset plane, face, named plane.

Live evidence (V5-6R2024, B34 SP4): a sketch on the top face of a 60x40x30 box, and a sketch on a
GSD plane offset 30 mm from XY, both have their origin at (0, 0, 30) with H = X and V = Y, and a
circle drawn at (10, 5) padded 5 mm gives a boss centred on (10, 5, 32.5).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp import topology
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.sketcher import SketcherTools


class FakeCollection:
    def __init__(self, items: list | None = None, *, live: bool = False) -> None:
        # live: share the list, like a CATIA collection that grows as shapes are appended
        self._items = items if live and items is not None else list(items or [])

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

    def Add(self, *args):
        item = SimpleNamespace(Name=f"Item.{len(self._items) + 1}", appended=[], args=args)
        item.AppendHybridShape = item.appended.append
        item.HybridShapes = FakeCollection(item.appended, live=True)
        self._items.append(item)
        return item


class FakeConnection(CATIAConnection):
    def __init__(self, part, body, selection=None) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._part, self._body, self._selection = part, body, selection

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._body

    @property
    def hso(self):  # type: ignore[override]
        return self._selection


def make_tools(monkeypatch, *, named: dict | None = None):
    planes = {n: SimpleNamespace(Name=n) for n in ("PlaneXY", "PlaneYZ", "PlaneZX")}
    sketched_on: list = []
    offset_calls: list = []
    sketches = FakeCollection()
    original_add = sketches.Add

    def add_sketch(ref):
        sketched_on.append(ref)
        sketch = original_add(ref)
        sketch.OpenEdition = lambda: "factory"
        return sketch

    sketches.Add = add_sketch
    body = SimpleNamespace(Name="PartBody", Sketches=sketches, Shapes=SimpleNamespace(Count=1))

    class HybridFactory:
        def AddNewPlaneOffset(self, base, offset, reverse):
            offset_calls.append((base, offset, reverse))
            return SimpleNamespace(Name=f"Plane.{len(offset_calls)}")

    part = SimpleNamespace(
        InWorkObject=None,
        OriginElements=SimpleNamespace(**planes),
        HybridBodies=FakeCollection(),
        HybridShapeFactory=HybridFactory(),
        CreateReferenceFromObject=lambda obj: ("ref", getattr(obj, "Name", obj)),
        Update=lambda: None,
    )
    found = named or {}

    class Selection:
        Count = 0

        def Clear(self):
            self.Count = 0

        def Search(self, query):
            self.Count = 1 if query.split("=")[1].split(",")[0] in found else 0
            self._query = query

        def Item(self, index):
            return SimpleNamespace(Value=SimpleNamespace(Name=self._query.split("=")[1].split(",")[0]))

    tools = SketcherTools(FakeConnection(part, body, Selection()))
    monkeypatch.setattr(
        "catia_mcp.tools.measurement.read_measurable_array",
        lambda app, obj, method, count: [0, 0, 30, 1, 0, 0, 0, 1, 0],
    )
    return tools, part, sketched_on, offset_calls


def test_an_origin_plane_still_works_as_before(monkeypatch):
    tools, part, sketched_on, offset_calls = make_tools(monkeypatch)

    message = tools.execute("catia_create_sketch", {"plane": "yz"})

    assert sketched_on == [("ref", "PlaneYZ")] and offset_calls == []
    assert message.startswith("Sketch created on YZ (right) plane. Ready for geometry.")
    assert "origin [0.0, 0.0, 30.0], H [1.0, 0.0, 0.0], V [0.0, 1.0, 0.0]" in message


def test_the_default_plane_is_xy(monkeypatch):
    tools, _, sketched_on, _ = make_tools(monkeypatch)
    tools.execute("catia_create_sketch", {})
    assert sketched_on == [("ref", "PlaneXY")]


def test_a_face_is_resolved_through_the_whole_body(monkeypatch):
    tools, part, sketched_on, _ = make_tools(monkeypatch)
    seen = {}

    def fake_enumerate(selection, body, kind, indices=None, limit=None):
        seen.update(kind=kind, indices=indices, body=body.Name)
        return 6, ["face_ref"]

    monkeypatch.setattr(topology, "enumerate_refs", fake_enumerate)

    message = tools.execute("catia_create_sketch", {"face": "Face.3"})

    assert seen == {"kind": "Face", "indices": [3], "body": "PartBody"}
    assert sketched_on == ["face_ref"] and "face Face.3" in message


def test_an_offset_plane_is_one_gsd_plane_in_a_dedicated_set_and_is_reused(monkeypatch):
    tools, part, sketched_on, offset_calls = make_tools(monkeypatch)

    message = tools.execute("catia_create_sketch", {"plane": "xy", "offset": 30})

    assert offset_calls == [(("ref", "PlaneXY"), 30.0, False)]
    geoset = part.HybridBodies.Item(1)
    assert geoset.Name == "CATIA_MCP_Sketch_Planes"
    assert [shape.Name for shape in geoset.appended] == ["SketchPlane.xy+30"]
    assert sketched_on == [("ref", "SketchPlane.xy+30")]
    assert "XY plane offset +30 mm" in message
    assert part.InWorkObject.Name == "PartBody"  # adding GSD geometry must not leave the set in work

    tools.execute("catia_create_sketch", {"plane": "xy", "offset": 30})
    assert len(offset_calls) == 1 and part.HybridBodies.Count == 1  # reused, not duplicated
    tools.execute("catia_create_sketch", {"plane": "xy", "offset": -12.5})
    assert [shape.Name for shape in part.HybridBodies.Item(1).appended][-1] == "SketchPlane.xy-12.5"


def test_a_zero_offset_is_just_the_origin_plane(monkeypatch):
    tools, _, sketched_on, offset_calls = make_tools(monkeypatch)
    tools.execute("catia_create_sketch", {"plane": "zx", "offset": 0})
    assert sketched_on == [("ref", "PlaneZX")] and offset_calls == []


def test_an_existing_plane_is_found_by_name(monkeypatch):
    tools, _, sketched_on, _ = make_tools(monkeypatch, named={"TopPlane": True})

    tools.execute("catia_create_sketch", {"plane_name": "TopPlane"})

    assert sketched_on == [("ref", "TopPlane")]
    with pytest.raises(RuntimeError, match="No element named 'Nope'"):
        tools.execute("catia_create_sketch", {"plane_name": "Nope"})


@pytest.mark.parametrize(
    "args",
    [
        {"face": "Face.1", "plane_name": "P"},
        {"face": "Face.1", "plane": "xy"},
        {"face": "Face.1", "offset": 5},
        {"plane_name": "P", "offset": 5},
    ],
)
def test_only_one_support_may_be_given(monkeypatch, args):
    tools, _, sketched_on, _ = make_tools(monkeypatch)
    with pytest.raises(ValueError):
        tools.execute("catia_create_sketch", args)
    assert sketched_on == []


@pytest.mark.parametrize("bad", ["Edge.1", "3", "Face.x"])
def test_a_face_name_must_be_a_face_name(monkeypatch, bad):
    tools, *_ = make_tools(monkeypatch)
    with pytest.raises(ValueError, match="Face"):
        tools.execute("catia_create_sketch", {"face": bad})


def test_the_axes_note_is_left_out_when_catia_cannot_report_it(monkeypatch):
    tools, *_ = make_tools(monkeypatch)

    def broken(app, obj, method, count):
        raise RuntimeError("no")

    monkeypatch.setattr("catia_mcp.tools.measurement.read_measurable_array", broken)

    assert tools.execute("catia_create_sketch", {}).endswith("Ready for geometry.")
