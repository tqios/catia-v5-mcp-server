"""Offline tests for catia_draft.

Live evidence (V5-6R2024, B34 SP4): AddNewDraft was rejected for every face when the neutral
element was an origin plane, and accepted when it was a FACE of the solid. A 5 degree draft of the
40 x 30 side face of a 60 x 40 x 30 box about the bottom face changes the volume by exactly
40 * 30^2 / 2 * tan(5 deg) = 1574.80 mm3 (removed when the part is pulled along +z, added along -z).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp import topology
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.part_design import PartDesignTools


class FakeConnection(CATIAConnection):
    def __init__(self, part) -> None:
        super().__init__()
        self.app = SimpleNamespace()
        self._part = part

    def ensure_connected(self) -> None:  # type: ignore[override]
        return None

    def get_active_part(self):  # type: ignore[override]
        return self._part

    def get_active_part_body(self):  # type: ignore[override]
        return self._part.MainBody

    def refresh_display(self) -> None:  # type: ignore[override]
        return None


def make_tools(monkeypatch, neutral_normal=(0.0, 0.0, -1.0)):
    calls: list[tuple] = []

    class Factory:
        def AddNewDraft(self, *args):
            calls.append(args)
            return SimpleNamespace(Name="Draft.1")

    part = SimpleNamespace(
        MainBody=SimpleNamespace(Name="PartBody"),
        ShapeFactory=Factory(),
        UpdateObject=lambda obj: None,
        CreateReferenceFromName=lambda name: ("ref-by-name", name),
    )
    tools = PartDesignTools(FakeConnection(part))
    tools._topo_reference = lambda kind, index: (kind, index)  # type: ignore[method-assign]
    tools._body_volume_mm3 = lambda part, body: None  # type: ignore[method-assign]
    monkeypatch.setattr(topology, "spa_workbench", lambda part, app: "spa")
    monkeypatch.setattr(topology, "body_center_of_gravity", lambda app, part, body, spa: [0, 0, 15])
    info = {"normal": list(neutral_normal)} if neutral_normal else {"type": "round"}
    monkeypatch.setattr(topology, "describe_face", lambda app, spa, ref, center: dict(info))
    return tools, calls


def test_a_neutral_face_is_required_and_the_error_says_why(monkeypatch):
    tools, calls = make_tools(monkeypatch)
    with pytest.raises(ValueError, match="neutral_face.*origin plane"):
        tools.execute("catia_draft", {"angle": 5, "face_name": "Face.5"})
    assert calls == []


def test_the_face_to_draft_is_required(monkeypatch):
    tools, _ = make_tools(monkeypatch)
    with pytest.raises(ValueError, match="face_name"):
        tools.execute("catia_draft", {"angle": 5, "neutral_face": "Face.2"})


def test_the_draft_is_built_from_two_faces_and_pulls_into_the_solid_by_default(monkeypatch):
    tools, calls = make_tools(monkeypatch)  # the neutral (bottom) face looks down: normal -z

    message = tools.execute("catia_draft", {"angle": 5, "face_name": "Face.5", "neutral_face": "Face.2"})

    (face, neutral, neutral_mode, parting, dx, dy, dz, mode, angle, multi) = calls[0]
    assert face == ("Face", 5) and neutral == ("Face", 2)  # a face, not an origin plane
    assert (neutral_mode, mode, multi) == (0, 0, 0)
    assert parting == ("ref-by-name", "")
    assert (dx, dy, dz) == (0.0, 0.0, 1.0)  # from the bottom face up into the part
    assert angle == 5
    assert "Draft created: 5 deg on Face.5, neutral face Face.2" in message


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("-z", (0.0, 0.0, -1.0)), ("+x", (1.0, 0.0, 0.0)), ("yz", (1.0, 0.0, 0.0)),
     ("zx", (0.0, 1.0, 0.0)), ([0, 0, 2], (0.0, 0.0, 1.0))],
)
def test_the_pulling_direction_can_be_given(monkeypatch, spec, expected):
    tools, calls = make_tools(monkeypatch)

    tools.execute("catia_draft", {"angle": 5, "face_name": "Face.5", "neutral_face": "Face.2",
                                  "pulling_direction": spec})

    assert tuple(calls[0][4:7]) == expected


def test_a_round_neutral_face_needs_an_explicit_direction(monkeypatch):
    tools, calls = make_tools(monkeypatch, neutral_normal=None)

    with pytest.raises(ValueError, match="not planar.*pulling_direction"):
        tools.execute("catia_draft", {"angle": 5, "face_name": "Face.5", "neutral_face": "Face.7"})
    tools.execute("catia_draft", {"angle": 5, "face_name": "Face.5", "neutral_face": "Face.7",
                                  "pulling_direction": "+z"})
    assert tuple(calls[0][4:7]) == (0.0, 0.0, 1.0)


def test_face_names_must_be_face_names(monkeypatch):
    tools, _ = make_tools(monkeypatch)
    tools._topo_reference = PartDesignTools._topo_reference.__get__(tools)  # real name parsing
    with pytest.raises(ValueError, match="Face"):
        tools.execute("catia_draft", {"angle": 5, "face_name": "Edge.1", "neutral_face": "Face.2",
                                      "pulling_direction": "+z"})
