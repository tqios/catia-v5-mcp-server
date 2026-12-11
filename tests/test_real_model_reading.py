"""Offline tests for reading a real, multi-body part.

Found by opening a body-panel flange part (V5-6R2024, B34 SP4) in read-only mode: 4403 parameters
came back as one 934 KB answer after 12 s, and the active body was an empty '#Final Part' while the
solids sat in two other bodies, so every topology and measurement tool said only "no solid yet".
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools


class FakeCollection:
    def __init__(self, items: list) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, key):
        if isinstance(key, int):
            return self._items[key - 1]
        return next(item for item in self._items if item.Name == key)


def body(name: str, features: int = 0):
    return SimpleNamespace(Name=name, Shapes=SimpleNamespace(Count=features))


class FakeConnection(CATIAConnection):
    def __init__(self, part, active) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._part, self._active = part, active

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._active


def flange_part():
    bodies = [body("#Final Part", 0), body("#Standard Part", 3), body("BPR SD Flange Shape", 7)]
    return SimpleNamespace(Bodies=FakeCollection(bodies), Parameters=FakeCollection([])), bodies


# ------------------------------------------------------------------ choosing a body
def test_a_body_can_be_chosen_by_name():
    part, bodies = flange_part()
    conn = FakeConnection(part, bodies[0])

    assert conn.get_body("BPR SD Flange Shape") is bodies[2]
    assert conn.get_body() is bodies[0]  # no name: the active body, as before


def test_an_unknown_body_name_lists_the_bodies():
    part, bodies = flange_part()
    with pytest.raises(RuntimeError, match=r"No body named 'Nope'.*#Final Part, #Standard Part, BPR SD Flange Shape"):
        FakeConnection(part, bodies[0]).get_body("Nope")


def test_an_empty_body_message_says_where_the_solids_are():
    part, bodies = flange_part()

    message = FakeConnection(part, bodies[0]).empty_body_message(bodies[0])

    assert message == (
        "Body '#Final Part' has no solid features. Bodies that do: #Standard Part (3 features), "
        "BPR SD Flange Shape (7 features). Pass body_name to use one of them"
    )


def test_an_empty_body_message_without_alternatives_stays_short():
    part = SimpleNamespace(Bodies=FakeCollection([body("PartBody", 0)]))
    conn = FakeConnection(part, part.Bodies.Item(1))
    assert conn.empty_body_message(part.Bodies.Item(1)) == "Body 'PartBody' has no solid features"


def test_topology_of_an_empty_active_body_points_at_the_other_bodies():
    part, bodies = flange_part()
    tools = PartDesignTools(FakeConnection(part, bodies[0]))

    for tool in ("catia_list_faces", "catia_list_edges"):
        assert "Bodies that do: #Standard Part (3 features)" in tools.execute(tool, {})


def test_inertia_and_bounding_box_refuse_an_empty_body_and_name_the_alternatives():
    part, bodies = flange_part()
    tools = MeasurementTools(FakeConnection(part, bodies[0]))
    tools._spa_workbench = lambda: SimpleNamespace()  # type: ignore[method-assign]

    for tool in ("catia_get_inertia", "catia_get_bounding_box"):
        with pytest.raises(RuntimeError, match=r"#Final Part.*no solid features.*BPR SD Flange Shape \(7 features\)"):
            tools.execute(tool, {})


def test_inertia_measures_the_body_that_was_asked_for():
    part, bodies = flange_part()
    part.CreateReferenceFromObject = lambda obj: ("ref", obj.Name)
    measured: list = []
    measurable = SimpleNamespace(Volume=1e-6, Area=1e-4)
    spa = SimpleNamespace(GetMeasurable=lambda ref: (measured.append(ref), measurable)[1])
    tools = MeasurementTools(FakeConnection(part, bodies[0]))
    tools._spa_workbench = lambda: spa  # type: ignore[method-assign]
    tools._read_measurable_array = lambda m, method, count: [0.0] * count  # type: ignore[method-assign]
    tools._evaluate_floats = lambda *a, **k: [0.0] * 10  # type: ignore[method-assign]

    result = json.loads(tools.execute("catia_get_inertia", {"body_name": "#Standard Part"}))

    assert measured == [("ref", "#Standard Part")]
    assert result["volume_mm3"] == 1000.0


# ------------------------------------------------------------------ parameters in windows
def parameter_tools(count: int):
    reads = {"values": 0}

    class Param:
        def __init__(self, index: int) -> None:
            self.Name = f"Part\\Param{index}"
            self.Comment = ""

        @property
        def Value(self):
            reads["values"] += 1
            return float(index_of(self))

    def index_of(param):
        return int(param.Name.removeprefix("Part\\Param"))

    part = SimpleNamespace(Parameters=FakeCollection([Param(i) for i in range(count)]))
    return MeasurementTools(FakeConnection(part, None)), reads


def test_few_parameters_come_back_as_the_plain_list_they_always_were():
    tools, _ = parameter_tools(5)

    result = json.loads(tools.execute("catia_get_parameters", {}))

    assert isinstance(result, list) and len(result) == 5 and result[0]["name"] == "Part\\Param0"


def test_many_parameters_come_back_as_a_window_with_the_total():
    tools, reads = parameter_tools(450)

    page = json.loads(tools.execute("catia_get_parameters", {}))

    assert page["total"] == 450 and page["shown"] == 200 and page["offset"] == 0
    assert page["next_offset"] == 200 and len(page["parameters"]) == 200
    assert reads["values"] == 200  # values are read for the window only, not for all 450


def test_the_next_page_continues_and_the_last_one_has_no_next_offset():
    tools, _ = parameter_tools(450)

    second = json.loads(tools.execute("catia_get_parameters", {"offset": 200}))
    last = json.loads(tools.execute("catia_get_parameters", {"offset": 400}))

    assert second["parameters"][0]["name"] == "Part\\Param200" and second["next_offset"] == 400
    assert last["shown"] == 50 and last["next_offset"] is None


def test_the_filter_applies_before_the_window_and_a_match_set_that_fits_is_a_plain_list():
    tools, _ = parameter_tools(450)

    result = json.loads(tools.execute("catia_get_parameters", {"filter": "param44"}))  # 44, 440..449

    assert isinstance(result, list) and len(result) == 11


def test_the_window_size_can_be_chosen_and_nonsense_is_refused():
    tools, _ = parameter_tools(30)

    assert json.loads(tools.execute("catia_get_parameters", {"limit": 10}))["shown"] == 10
    with pytest.raises(ValueError):
        tools.execute("catia_get_parameters", {"limit": 0})
    assert "past the end" in tools.execute("catia_get_parameters", {"limit": 10, "offset": 99})
