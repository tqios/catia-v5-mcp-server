"""Offline tests for whole-body face/edge enumeration, geometry and queries.

Live evidence (V5-6R2024, B34 SP4): searching ``Topology.Face`` inside the *last feature*
lists only the cells that feature touches (after a hole and a fillet, 1 face); searching
inside the *body* lists every face of the solid (9 for a 60x40x30 box with a hole and a
fillet). Area is read in m2, Length and Radius in mm.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp import topology
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools


# ------------------------------------------------------------------ pure logic
@pytest.mark.parametrize(
    ("spec", "vector", "expected"),
    [
        ("+z", [0, 0, 1], True),
        ("+z", [0, 0, -1], False),
        ("z", [0, 0, -1], True),  # no sign: either sense counts
        ("-x", [-1, 0, 0], True),
        ("x", [0, 1, 0], False),
        ([1, 1, 0], [0.7071, 0.7071, 0], True),
        ("+z", [0.02, 0, 1], True),  # about 1.1 degrees off
        ("+z", [0.2, 0, 1], False),  # about 11 degrees off
    ],
)
def test_direction_matching(spec, vector, expected):
    assert topology.matches_direction(vector, spec) is expected


def test_direction_matching_ignores_items_without_a_direction():
    assert topology.matches_direction(None, "+z") is False


@pytest.mark.parametrize("bad", ["w", "+zz", [1, 2], [0, 0, 0], 5])
def test_bad_direction_specs_are_rejected(bad):
    with pytest.raises(ValueError):
        topology.parse_direction(bad)


def test_normal_is_turned_to_point_away_from_the_solid():
    # bottom face of a box whose centre of gravity is above it: CATIA reports +z, the face looks down
    assert topology.orient_outward([0, 0, 1], [0, 0, 0], [0, 0, 15]) == [0, 0, -1]
    assert topology.orient_outward([0, 0, 1], [0, 0, 30], [0, 0, 15]) == [0, 0, 1]
    assert topology.orient_outward([0, 0, 1], [0, 0, 0], None) == [0, 0, 1]  # unknown centre: as reported


FACES = [
    {"index": 1, "name": "Face.1", "type": "plane", "normal": [0, 0, -1], "area_mm2": 2400.0, "center": [0, 0, 0]},
    {"index": 2, "name": "Face.2", "type": "plane", "normal": [0, 0, 1], "area_mm2": 2400.0, "center": [0, 0, 30]},
    {"index": 3, "name": "Face.3", "type": "plane", "normal": [1, 0, 0], "area_mm2": 1200.0, "center": [30, 0, 15]},
    {"index": 4, "name": "Face.4", "type": "round", "radius_mm": 3.0, "area_mm2": 150.8, "center": [-20, 0, 6]},
    {"index": 5, "name": "Face.5", "type": "other", "area_mm2": 73.5, "center": [-20, 0, 0.6]},
]


def test_the_top_face_is_a_normal_plus_z_sorted_by_height():
    top = topology.select_items(FACES, normal="+z", sort_by="-z", limit=1)
    assert [item["name"] for item in top] == ["Face.2"]  # indices are kept


def test_filters_by_type_and_area_and_sorts():
    assert [f["index"] for f in topology.select_items(FACES, type="round")] == [4]
    assert [f["index"] for f in topology.select_items(FACES, max_area_mm2=200)] == [4, 5]
    assert [f["index"] for f in topology.select_items(FACES, sort_by="area", limit=2)] == [5, 4]
    assert [f["index"] for f in topology.select_items(FACES, sort_by="-area", limit=1)] == [1]


def test_faces_without_the_sorted_value_go_last():
    items = FACES + [{"index": 6, "name": "Face.6", "type": "other"}]
    assert topology.select_items(items, sort_by="z")[-1]["index"] == 6


def test_edges_are_filtered_by_direction_and_length():
    edges = [
        {"index": 1, "type": "line", "direction": [1, 0, 0], "length_mm": 60.0, "mid": [0, 20, 30]},
        {"index": 2, "type": "line", "direction": [0, 1, 0], "length_mm": 40.0, "mid": [30, 0, 30]},
        {"index": 3, "type": "circle", "radius_mm": 3.0, "length_mm": 18.85, "center": [-20, 0, 2]},
    ]
    assert [e["index"] for e in topology.select_items(edges, type="line", direction="x")] == [1]
    assert [e["index"] for e in topology.select_items(edges, direction=[0, 1, 0])] == [2]
    assert [e["index"] for e in topology.select_items(edges, max_length_mm=40)] == [2, 3]
    assert [e["index"] for e in topology.select_items(edges, sort_by="-length", limit=1)] == [1]


def test_unknown_sort_key_is_rejected():
    with pytest.raises(ValueError, match="sort_by"):
        topology.select_items(FACES, sort_by="weight")


# ------------------------------------------------------------------ selection
class FakeSelection:
    def __init__(self, cells: dict[str, int]) -> None:
        self._cells = cells
        self.added: list = []
        self.queries: list[str] = []
        self.Count = 0

    def Clear(self) -> None:
        self.Count = 0

    def Add(self, target) -> None:
        self.added.append(target.Name)

    def Search(self, query: str) -> None:
        self.queries.append(query)
        self.Count = self._cells[query.split(",")[0]]

    def Item(self, index: int):
        return SimpleNamespace(Reference=f"ref{index}")


def make_body(shapes=("Pad.1", "Hole.1", "EdgeFillet.1")):
    return SimpleNamespace(
        Name="PartBody", Shapes=SimpleNamespace(Count=len(shapes), Item=lambda i: SimpleNamespace(Name=shapes[i - 1]))
    )


def test_whole_body_is_searched_not_its_last_feature():
    selection = FakeSelection({"Topology.Face": 9})

    count, refs = topology.enumerate_refs(selection, make_body(), "Face")

    assert selection.added == ["PartBody"]  # the body, not 'EdgeFillet.1'
    assert selection.queries == ["Topology.Face,sel"]
    assert count == 9 and refs == [f"ref{i}" for i in range(1, 10)]
    assert selection.Count == 0  # cleared afterwards


def test_single_index_and_limit_fetch_only_what_is_needed():
    selection = FakeSelection({"Topology.Edge": 19, "Topology.Vertex": 300})
    assert topology.enumerate_refs(selection, make_body(), "Edge", [7]) == (19, ["ref7"])
    count, refs = topology.enumerate_refs(selection, make_body(), "Vertex", limit=200)
    assert count == 300 and len(refs) == 200


def test_out_of_range_index_says_how_many_exist():
    selection = FakeSelection({"Topology.Face": 9})
    with pytest.raises(RuntimeError, match=r"Face\.12 is out of range: the body exposes 9 face"):
        topology.enumerate_refs(selection, make_body(), "Face", [12])
    assert selection.Count == 0


def test_a_body_without_shapes_is_reported():
    empty = SimpleNamespace(Shapes=SimpleNamespace(Count=0))
    with pytest.raises(RuntimeError, match="no solid shape"):
        topology.enumerate_refs(FakeSelection({}), empty, "Face")


# ------------------------------------------------------------------ geometry from CATIA
def patch_measurement(monkeypatch, arrays: dict[str, list[float] | Exception]):
    def read(app, measurable, method, count):
        value = arrays.get(method, RuntimeError(f"{method} not available"))
        if isinstance(value, Exception):
            raise value
        return list(value)

    monkeypatch.setattr("catia_mcp.tools.measurement.read_measurable_array", read)
    monkeypatch.setattr("catia_mcp.tools.measurement._bound_measurable", lambda m: m)


def fake_spa(**scalars):
    return SimpleNamespace(GetMeasurable=lambda ref: SimpleNamespace(**scalars))


def test_a_planar_face_gets_area_center_and_an_outward_normal(monkeypatch):
    # GetPlane: origin, two in-plane directions; their cross product points +z, but the face is the bottom
    patch_measurement(monkeypatch, {"GetCOG": [0.0, 0.0, 0.0], "GetPlane": [0, 0, 0, 1, 0, 0, 0, 1, 0]})

    info = topology.describe_face(None, fake_spa(Area=0.0024), "ref", body_center=[0.0, 0.0, 15.0])

    assert info == {"area_mm2": 2400.0, "center": [0.0, 0.0, 0.0], "type": "plane", "normal": [0.0, 0.0, -1.0]}


def test_a_round_face_reports_its_radius_in_mm(monkeypatch):
    patch_measurement(monkeypatch, {"GetCOG": [-20.0, 0.0, 6.0]})  # GetPlane raises: not planar

    info = topology.describe_face(None, fake_spa(Area=0.000150796, Radius=3.0), "ref")

    assert info["type"] == "round" and info["radius_mm"] == 3.0 and info["area_mm2"] == 150.796
    assert "normal" not in info


def test_a_free_form_face_is_other(monkeypatch):
    patch_measurement(monkeypatch, {"GetCOG": [1.0, 2.0, 3.0]})
    assert topology.describe_face(None, fake_spa(Area=0.00001), "ref")["type"] == "other"


def test_a_straight_edge_is_a_line_with_its_direction(monkeypatch):
    patch_measurement(monkeypatch, {
        "GetPointsOnCurve": [30, 20, 30, 0, 20, 30, -30, 20, 30], "GetDirection": [-1, 0, 0]})

    info = topology.describe_edge(None, fake_spa(Length=60.0), "ref")

    assert info["type"] == "line" and info["length_mm"] == 60.0
    assert info["direction"] == [-1.0, 0.0, 0.0] and info["mid"] == [0.0, 20.0, 30.0]


def test_a_circular_edge_reports_center_radius_and_axis(monkeypatch):
    patch_measurement(monkeypatch, {
        "GetPointsOnCurve": [-23, 0, 2, -20, 3, 2, -23, 0, 2], "GetCenter": [-20, 0, 2], "GetDirection": [0, 0, 1]})

    info = topology.describe_edge(None, fake_spa(Length=18.85, Radius=3.0), "ref")

    assert info["type"] == "circle" and info["center"] == [-20.0, 0.0, 2.0]
    assert info["radius_mm"] == 3.0 and info["axis"] == [0.0, 0.0, 1.0]


def test_a_bent_edge_with_a_direction_is_a_curve_not_a_line(monkeypatch):
    # chord of 10 on an edge 14 long
    patch_measurement(monkeypatch, {"GetPointsOnCurve": [0, 0, 0, 5, 5, 0, 10, 0, 0], "GetDirection": [1, 0, 0]})
    assert topology.describe_edge(None, fake_spa(Length=14.0), "ref")["type"] == "curve"


# ------------------------------------------------------------------ the tools
class FakeConnection(CATIAConnection):
    def __init__(self, part, body, selection) -> None:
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


def make_tools(monkeypatch, faces=FACES):
    selection = FakeSelection({"Topology.Face": len(faces), "Topology.Edge": 2})
    body = make_body()
    part = SimpleNamespace(Bodies=SimpleNamespace(Count=1, Item=lambda key: body))
    described = {f"ref{i}": dict(face) for i, face in enumerate(faces, 1)}
    for info in described.values():
        for key in ("index", "name"):
            info.pop(key)
    monkeypatch.setattr(topology, "spa_workbench", lambda part, app: "spa")
    monkeypatch.setattr(topology, "body_center_of_gravity", lambda app, part, body, spa: [0, 0, 15])
    monkeypatch.setattr(topology, "describe_face", lambda app, spa, ref, center: dict(described[ref]))
    return PartDesignTools(FakeConnection(part, body, selection)), selection


def test_list_faces_describes_every_face_of_the_body(monkeypatch):
    tools, selection = make_tools(monkeypatch)

    result = json.loads(tools.execute("catia_list_faces", {}))

    assert [f["name"] for f in result] == [f"Face.{i}" for i in range(1, 6)]
    assert result[1]["normal"] == [0, 0, 1] and result[3]["radius_mm"] == 3.0
    assert selection.added == ["PartBody"]


def test_the_top_face_query_returns_one_face_with_its_original_index(monkeypatch):
    tools, _ = make_tools(monkeypatch)

    result = json.loads(tools.execute("catia_list_faces", {"normal": "+z", "sort_by": "-z", "limit": 1}))

    assert [f["name"] for f in result] == ["Face.2"]


def test_a_query_that_matches_nothing_says_so(monkeypatch):
    tools, _ = make_tools(monkeypatch)
    assert "matches the query" in tools.execute("catia_list_faces", {"normal": "+y"})


def test_names_only_listing_skips_the_geometry(monkeypatch):
    tools, _ = make_tools(monkeypatch)
    monkeypatch.setattr(topology, "describe_face", lambda *a: pytest.fail("geometry was read"))

    result = json.loads(tools.execute("catia_list_faces", {"describe": False}))

    assert result[0] == {"index": 1, "name": "Face.1"}


def test_filters_need_the_geometry(monkeypatch):
    tools, _ = make_tools(monkeypatch)
    with pytest.raises(ValueError, match="describe=true"):
        tools.execute("catia_list_faces", {"describe": False, "normal": "+z"})


def test_a_bad_query_is_rejected_before_catia_is_touched(monkeypatch):
    tools, selection = make_tools(monkeypatch)
    with pytest.raises(ValueError):
        tools.execute("catia_list_faces", {"sort_by": "weight"})
    with pytest.raises(ValueError):
        tools.execute("catia_list_faces", {"normal": "up"})
    assert selection.queries == []


def test_fillet_and_friends_resolve_names_against_the_whole_body(monkeypatch):
    tools, selection = make_tools(monkeypatch)

    assert tools._topo_reference("Edge", 2) == "ref2"
    assert selection.added == ["PartBody"] and selection.queries == ["Topology.Edge,sel"]


# ------------------------------------------------------------------ sketch wires are not solid edges
class NamedReference:
    def __init__(self, name: str) -> None:
        self.DisplayName = name


class WireSelection(FakeSelection):
    """A box: 4 sketch wire edges come first, then the 12 edges of the solid."""

    def __init__(self) -> None:
        super().__init__({"Topology.Edge": 16})
        self.Count = 0

    def Item(self, index: int):
        name = "Selection_WireREdge:(Wire:(Brp:(Sketch.1;4)))" if index <= 4 else f"Selection_REdge:(Edge:{index})"
        return SimpleNamespace(Reference=NamedReference(name))


def test_sketch_wire_edges_are_left_out_and_numbering_counts_solid_edges_only():
    count, refs = topology.enumerate_refs(WireSelection(), make_body(), "Edge")

    assert count == 12 and len(refs) == 12
    assert refs[0].DisplayName == "Selection_REdge:(Edge:5)"  # Edge.1 is the first SOLID edge


def test_a_single_edge_is_found_past_the_wires_and_out_of_range_counts_solid_edges():
    _, refs = topology.enumerate_refs(WireSelection(), make_body(), "Edge", [1])
    assert refs[0].DisplayName.endswith("Edge:5)")

    with pytest.raises(RuntimeError, match=r"Edge\.13 is out of range: the body exposes 12 edge"):
        topology.enumerate_refs(WireSelection(), make_body(), "Edge", [13])


# ------------------------------------------------------------------ bounding box with round shapes
def test_circle_extent_follows_the_axis():
    # horizontal circle (axis z): x and y extents are the radius, z has none
    assert topology.circle_extent([10, 5, 35], 5.0, [0, 0, 1]) == ([5, 0, 35], [15, 10, 35])
    # circle in a vertical plane (axis x)
    low, high = topology.circle_extent([0, 0, 0], 4.0, [1, 0, 0])
    assert low == [0, -4, -4] and high == [0, 4, 4]
    # tilted 45 degrees about y: the x extent shrinks by cos 45
    low, high = topology.circle_extent([0, 0, 0], 2.0, [0.7071, 0, 0.7071])
    assert high[1] == pytest.approx(2.0) and high[0] == pytest.approx(1.4142, abs=1e-3)


def make_box_tools(monkeypatch, *, vertices, edges):
    from catia_mcp.tools.measurement import MeasurementTools

    points = {f"v{i}": p for i, p in enumerate(vertices)}

    def fake_enumerate(selection, body, kind, indices=None, limit=None):
        if kind == "Vertex":
            return len(vertices), list(points)[:limit]
        return len(edges), [f"e{i}" for i in range(len(edges))][:limit]

    monkeypatch.setattr(topology, "enumerate_refs", fake_enumerate)
    def extent_points(app, spa, ref):
        edge = edges[int(ref[1:])]
        if edge["type"] == "circle":
            return list(topology.circle_extent(edge["center"], edge["radius_mm"], edge["axis"]))
        return []  # a line: its ends are vertices

    monkeypatch.setattr(topology, "edge_extent_points", extent_points)
    body = SimpleNamespace(Shapes=SimpleNamespace(Count=1))
    conn = FakeConnection(SimpleNamespace(), body, None)
    tools = MeasurementTools(conn)
    tools._spa_workbench = lambda: SimpleNamespace(GetMeasurable=lambda ref: ref)  # type: ignore[method-assign]
    tools._read_measurable_array = lambda m, method, count: points[m]  # type: ignore[method-assign]
    return tools


def test_a_round_boss_raises_the_bounding_box(monkeypatch):
    box = [[x, y, z] for x in (-30, 30) for y in (-20, 20) for z in (0, 30)]
    rim = {"type": "circle", "center": [10, 5, 35], "radius_mm": 5.0, "axis": [0, 0, 1]}
    tools = make_box_tools(monkeypatch, vertices=box, edges=[{"type": "line"}, rim])

    result = json.loads(tools.execute("catia_get_bounding_box", {}))

    assert result["max"]["z"] == 35.0 and result["dimensions"]["length_z"] == 35.0
    assert result["dimensions"]["length_x"] == 60.0  # the boss is inside the box footprint
    assert "1 curved edge" in result["method"]


def test_a_cylinder_has_no_vertices_but_still_gets_a_box(monkeypatch):
    rims = [
        {"type": "circle", "center": [0, 0, 0], "radius_mm": 10.0, "axis": [0, 0, 1]},
        {"type": "circle", "center": [0, 0, 40], "radius_mm": 10.0, "axis": [0, 0, 1]},
    ]
    tools = make_box_tools(monkeypatch, vertices=[], edges=rims)

    result = json.loads(tools.execute("catia_get_bounding_box", {}))

    assert result["min"] == {"x": -10.0, "y": -10.0, "z": 0.0}
    assert result["max"] == {"x": 10.0, "y": 10.0, "z": 40.0}


def test_nothing_to_measure_is_reported(monkeypatch):
    tools = make_box_tools(monkeypatch, vertices=[], edges=[])
    with pytest.raises(RuntimeError, match="UNSUPPORTED_CAPABILITY"):
        tools.execute("catia_get_bounding_box", {})


# ------------------------------------------------------------------ arcs are not full circles
def test_a_quarter_arc_only_reaches_where_it_goes():
    # centre (0,0,0), radius 10, from (10,0,0) through (7.07,7.07,0) to (0,10,0): the +x/+y quarter
    low, high = topology.arc_extent([0, 0, 0], 10.0, [0, 0, 1], [10, 0, 0], [7.0711, 7.0711, 0], [0, 10, 0])

    assert low == pytest.approx([0, 0, 0], abs=1e-6) and high == pytest.approx([10, 10, 0], abs=1e-6)


def test_the_arc_goes_the_way_the_middle_point_says():
    # same end points, but the middle point is on the far side: the three-quarter arc the other way round
    low, high = topology.arc_extent([0, 0, 0], 10.0, [0, 0, 1], [10, 0, 0], [-7.0711, -7.0711, 0], [0, 10, 0])

    assert low == pytest.approx([-10, -10, 0], abs=1e-6) and high == pytest.approx([10, 10, 0], abs=1e-6)


def test_an_arc_past_a_quadrant_point_includes_that_extreme():
    # 90 to 270 degrees, counter-clockwise, passing through (-10, 0): reaches x = -10 but never x > 0
    low, high = topology.arc_extent([0, 0, 0], 10.0, [0, 0, 1], [0, 10, 0], [-10, 0, 0], [0, -10, 0])

    assert low == pytest.approx([-10, -10, 0], abs=1e-6) and high[0] == pytest.approx(0, abs=1e-6)


def test_the_arc_direction_does_not_depend_on_the_sign_of_the_axis():
    forward = topology.arc_extent([0, 0, 0], 10.0, [0, 0, 1], [10, 0, 0], [7.0711, 7.0711, 0], [0, 10, 0])
    backward = topology.arc_extent([0, 0, 0], 10.0, [0, 0, -1], [10, 0, 0], [7.0711, 7.0711, 0], [0, 10, 0])
    assert forward[0] == pytest.approx(backward[0]) and forward[1] == pytest.approx(backward[1])


def test_a_short_arc_of_a_huge_radius_stays_small():
    """The flange body measured 107 m wide: 31 arcs counted as full circles, the worst of radius 56.6 m
    and length 8 mm. The arc itself is a few millimetres."""
    radius = 56641.792
    half = 4.0 / radius  # an 8 mm arc
    import math as m

    start = [radius * m.cos(-half), radius * m.sin(-half), 0.0]
    mid = [radius, 0.0, 0.0]
    end = [radius * m.cos(half), radius * m.sin(half), 0.0]

    low, high = topology.arc_extent([0, 0, 0], radius, [0, 0, 1], start, mid, end)

    assert high[0] - low[0] < 0.01 and high[1] - low[1] == pytest.approx(8.0, abs=0.01)


def test_a_closed_circle_is_still_the_whole_circle():
    low, high = topology.arc_extent([5, 5, 0], 3.0, [0, 0, 1], [8, 5, 0], [5, 8, 0], [8, 5, 0])
    assert low == [2, 2, 0] and high == [8, 8, 0]


def test_an_open_arc_is_an_arc_and_a_closed_one_a_circle(monkeypatch):
    patch_measurement(monkeypatch, {
        "GetPointsOnCurve": [10, 0, 0, 7.07, 7.07, 0, 0, 10, 0], "GetCenter": [0, 0, 0], "GetDirection": [0, 0, 1]})
    assert topology.describe_edge(None, fake_spa(Length=15.7, Radius=10.0), "ref")["type"] == "arc"
    patch_measurement(monkeypatch, {
        "GetPointsOnCurve": [10, 0, 0, -10, 0, 0, 10, 0, 0], "GetCenter": [0, 0, 0], "GetDirection": [0, 0, 1]})
    assert topology.describe_edge(None, fake_spa(Length=62.8, Radius=10.0), "ref")["type"] == "circle"


def test_edge_extent_points_skip_lines_and_bound_arcs_and_keep_free_curves(monkeypatch):
    # a straight edge: the length equals the chord, nothing to add (and nothing else is read)
    patch_measurement(monkeypatch, {"GetPointsOnCurve": [0, 0, 0, 5, 0, 0, 10, 0, 0]})
    assert topology.edge_extent_points(None, fake_spa(Length=10.0), "ref") == []

    # a quarter arc of radius 10
    patch_measurement(monkeypatch, {
        "GetPointsOnCurve": [10, 0, 0, 7.0711, 7.0711, 0, 0, 10, 0], "GetCenter": [0, 0, 0], "GetDirection": [0, 0, 1]})
    low, high = topology.edge_extent_points(None, fake_spa(Length=15.708, Radius=10.0), "ref")
    assert high == pytest.approx([10, 10, 0], abs=1e-6) and low == pytest.approx([0, 0, 0], abs=1e-6)

    # a free-form curve: no centre, so its three points
    patch_measurement(monkeypatch, {"GetPointsOnCurve": [0, 0, 0, 5, 4, 0, 10, 0, 0]})
    assert topology.edge_extent_points(None, fake_spa(Length=12.9), "ref") == [[0, 0, 0], [5, 4, 0], [10, 0, 0]]
