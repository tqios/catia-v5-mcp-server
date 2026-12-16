"""Offline tests for the GSD tools on parts like a real one: many nested sets, repeated names.

A real body-panel flange part (V5-6R2024, B34 SP4) has 145 geometrical sets, 588 elements and 144
element names used more than once. The tools used to list names only, take the first element
with a given name, and put new elements into the first set when none was active.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.gsd import GSDTools


class FakeCollection:
    def __init__(self, items: list | None = None) -> None:
        self.items = list(items or [])

    @property
    def Count(self) -> int:
        return len(self.items)

    def Item(self, key):
        if isinstance(key, int):
            return self.items[key - 1]
        for item in self.items:
            if item.Name == key:
                return item
        raise KeyError(key)

    def Add(self):
        item = make_set("New")
        self.items.append(item)
        return item


def shape(name: str):
    return SimpleNamespace(Name=name)


def make_set(name: str, shapes=(), sketches=(), children=()):
    return SimpleNamespace(
        Name=name,
        HybridShapes=FakeCollection([shape(n) for n in shapes]),
        HybridSketches=FakeCollection([shape(n) for n in sketches]),
        HybridBodies=FakeCollection(list(children)),
    )


class FakeConnection(CATIAConnection):
    def __init__(self, part) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._part = part

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part


def make_part(top_level):
    return SimpleNamespace(
        HybridBodies=FakeCollection(top_level),
        Bodies=FakeCollection([SimpleNamespace(Name="PartBody", Sketches=FakeCollection([]))]),
        OriginElements=SimpleNamespace(PlaneXY="XY", PlaneYZ="YZ", PlaneZX="ZX"),
    )


def flange_like():
    """Two sets named 'Split' (one nested), a name used in two places, one set with nothing."""
    return make_part([
        make_set("#Final Shape"),
        make_set("Surfaces", shapes=["Skin", "Gap"], children=[
            make_set("Split", shapes=["Split.1", "Gap"], sketches=["Sketch.7"]),
        ]),
        make_set("Split", shapes=["Split.2"]),
    ])


def tools_for(part):
    return GSDTools(FakeConnection(part))


# ------------------------------------------------------------------ listing
def test_every_set_carries_its_path_and_nested_sets_are_not_flattened_into_ambiguity():
    result = json.loads(tools_for(flange_like()).execute("catia_gsd_list_elements", {}))

    assert [s["path"] for s in result["geometrical_sets"]] == [
        "#Final Shape", "Surfaces", "Surfaces/Split", "Split"]
    assert result["geometrical_sets"][2]["elements"] == ["Split.1", "Gap"]  # names only, as before
    assert result["totals"] == {"elements_in_part": 5, "elements_matching": 5, "elements_shown": 5, "sets_shown": 4}


def test_names_used_in_several_places_are_reported():
    result = json.loads(tools_for(flange_like()).execute("catia_gsd_list_elements", {}))

    assert result["duplicate_names"]["count"] == 1
    assert result["duplicate_names"]["first"] == {"Gap": ["Surfaces", "Surfaces/Split"]}


def test_filters_by_set_and_by_name_and_empty_sets_drop_out():
    tools = tools_for(flange_like())

    by_set = json.loads(tools.execute("catia_gsd_list_elements", {"geoset": "Surfaces/Split"}))
    assert [s["path"] for s in by_set["geometrical_sets"]] == ["Surfaces/Split"]

    by_name = json.loads(tools.execute("catia_gsd_list_elements", {"name": "split."}))
    assert [(s["path"], s["elements"]) for s in by_name["geometrical_sets"]] == [
        ("Surfaces/Split", ["Split.1"]), ("Split", ["Split.2"])]  # '#Final Shape' is empty: skipped


def test_the_limit_cuts_the_list_and_says_so():
    result = json.loads(tools_for(flange_like()).execute("catia_gsd_list_elements", {"limit": 2}))

    assert result["totals"]["elements_shown"] == 2 and result["totals"]["elements_matching"] == 5
    assert "3 more match" in result["truncated"]


def test_describe_gives_kind_and_size_and_the_kind_filter_uses_it(monkeypatch):
    tools = tools_for(flange_like())
    kinds = {"Skin": "surface", "Gap": "curve", "Split.1": "surface", "Split.2": "plane"}
    monkeypatch.setattr(
        tools, "_describe_element",
        lambda spa, part, element: {"name": element.Name, "kind": kinds[element.Name]})
    from catia_mcp import topology

    monkeypatch.setattr(topology, "spa_workbench", lambda part, app: "spa")

    described = json.loads(tools.execute("catia_gsd_list_elements", {"describe": True, "geoset": "Surfaces"}))
    assert described["geometrical_sets"][0]["elements"][0] == {"name": "Skin", "kind": "surface"}

    surfaces = json.loads(tools.execute("catia_gsd_list_elements", {"kind": "surface"}))
    names = [e["name"] for s in surfaces["geometrical_sets"] for e in s["elements"]]
    assert names == ["Skin", "Split.1"]


def test_limit_must_be_positive():
    with pytest.raises(ValueError):
        tools_for(flange_like()).execute("catia_gsd_list_elements", {"limit": 0})


# ------------------------------------------------------------------ finding an element
def test_a_unique_name_is_found_wherever_it_is():
    tools = tools_for(flange_like())
    assert tools._find_element("Skin").Name == "Skin"
    assert tools._find_element("Sketch.7").Name == "Sketch.7"


def test_a_repeated_name_is_refused_with_the_places():
    tools = tools_for(flange_like())

    with pytest.raises(RuntimeError, match=r"'Gap' exists in 2 places: Surfaces, Surfaces/Split.*path::Gap"):
        tools._find_element("Gap")


def test_a_repeated_name_resolves_to_the_active_set():
    part = flange_like()
    tools = tools_for(part)
    tools._active_geoset_name = "Surfaces/Split"

    assert tools._find_element("Gap") is part.HybridBodies.Item(2).HybridBodies.Item(1).HybridShapes.Item("Gap")


def test_a_qualified_name_picks_the_set():
    part = flange_like()
    tools = tools_for(part)

    assert tools._find_element("Surfaces::Gap") is part.HybridBodies.Item(2).HybridShapes.Item("Gap")
    assert tools._find_element("Surfaces/Split::Gap") is part.HybridBodies.Item(2).HybridBodies.Item(1).HybridShapes.Item("Gap")
    with pytest.raises(RuntimeError, match="No element 'Nope' in 'Surfaces'"):
        tools._find_element("Surfaces::Nope")


def test_plane_aliases_still_win():
    assert tools_for(flange_like())._find_element("xy") == "XY"


# ------------------------------------------------------------------ sets
def test_a_set_is_found_by_path_or_by_a_unique_name_and_a_repeated_name_is_refused():
    tools = tools_for(flange_like())

    assert tools._find_geoset("Surfaces/Split")[0] == "Surfaces/Split"
    assert tools._find_geoset("Surfaces")[0] == "Surfaces"
    assert tools._find_geoset("Split")[0] == "Split"  # an exact path wins over a nested set of that name
    with pytest.raises(RuntimeError, match="not found"):
        tools._find_geoset("Missing")

    twins = tools_for(make_part([
        make_set("A", children=[make_set("Dup")]), make_set("B", children=[make_set("Dup")])]))
    with pytest.raises(RuntimeError, match=r"2 geometrical sets are named 'Dup': A/Dup, B/Dup.*full path"):
        twins._find_geoset("Dup")
    assert twins._find_geoset("B/Dup")[0] == "B/Dup"


def test_set_active_geoset_remembers_the_path():
    tools = tools_for(flange_like())
    message = tools.execute("catia_gsd_set_active_geoset", {"name": "Surfaces/Split"})
    assert "Surfaces/Split" in message and tools._active_geoset_name == "Surfaces/Split"


def test_a_set_can_be_created_inside_another():
    part = flange_like()
    tools = tools_for(part)

    message = tools.execute("catia_gsd_create_geoset", {"name": "Work", "parent": "Surfaces"})

    assert "'Surfaces/Work'" in message and tools._active_geoset_name == "Surfaces/Work"
    assert part.HybridBodies.Item(2).HybridBodies.Count == 2  # created inside, not at the top


def test_without_an_active_set_a_part_with_several_refuses_to_guess():
    tools = tools_for(flange_like())

    with pytest.raises(RuntimeError, match=r"4 geometrical sets and none is active.*arbitrary one"):
        tools._get_geoset()


def test_without_an_active_set_one_set_is_used_and_none_gets_a_default():
    only = make_part([make_set("Only")])
    assert tools_for(only)._get_geoset().Name == "Only"

    empty = make_part([])
    tools = tools_for(empty)
    assert tools._get_geoset().Name == "New" or empty.HybridBodies.Count == 1  # a default set was added
