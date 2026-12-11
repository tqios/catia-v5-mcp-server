"""Faces and edges of a Part Design body: enumeration, geometry, and queries.

Indexed names (``Face.N`` / ``Edge.N``) are positions in CATIA's enumeration of the
**whole body**: the body is selected and searched for ``Topology.Face`` /
``Topology.Edge``. Selecting only the last feature, as earlier versions did, lists just
the cells that feature touches (after a hole, only the hole's two faces), which made it
impossible to name a face of the finished solid.

Names are positions, not stable ids: they change when the model changes. To pick a face
or edge, ask for it by geometry (normal, area, type, position) right before using it.

Units, as measured on V5-6R2024 (B34 SP4): Measurable.Area is in m2, Length and Radius are
in mm, coordinates (GetCOG, GetPointsOnCurve, GetCenter) are in mm.
"""

from __future__ import annotations

import math
import re
from typing import Any

_AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
_M2_TO_MM2 = 1e6
NORMAL_TOLERANCE_DEG = 2.0


# ----------------------------------------------------------------------------- selection
def _is_solid_cell(reference: Any) -> bool:
    """Searching a whole body also returns the wire edges of its sketches (4 extra
    'edges' on a box built from a rectangle). Their references are named
    ``Selection_WireREdge...`` and fillet/chamfer reject them, so they are left out.
    A reference without a readable name is kept."""
    try:
        return not str(reference.DisplayName).startswith("Selection_Wire")
    except Exception:  # noqa: BLE001
        return True


def enumerate_refs(
    selection: Any, body: Any, kind: str, indices: list[int] | None = None, limit: int | None = None
) -> tuple[int, list[Any]]:
    """Search the whole body for ``kind`` cells (Face, Edge, Vertex) of its solid.

    Returns (number of cells, References), numbered 1.. among the solid's cells only (sketch
    wires excluded). ``indices`` (1-based) fetches only those cells; ``limit`` the first n.
    References come from the selection's Reference property because
    CreateReferenceFromObject rejects topology cells (E_INVALIDARG). When the scan stops early
    the count is an upper bound.
    """
    if body.Shapes.Count == 0:
        raise RuntimeError("The active body has no solid shape yet.")
    try:
        selection.Clear()
        selection.Add(body)
        selection.Search(f"Topology.{kind},sel")
        raw = selection.Count
        need = max(indices) if indices else limit
        solid: list[Any] = []
        count = raw
        for position in range(1, raw + 1):
            reference = selection.Item(position).Reference
            if _is_solid_cell(reference):
                solid.append(reference)
                if need is not None and len(solid) >= need:
                    count = len(solid) + (raw - position)  # unscanned rest: an upper bound
                    break
        else:
            count = len(solid)
        if indices is None:
            return count, (solid if limit is None else solid[:limit])
        refs = []
        for index in indices:
            if index < 1 or index > len(solid):
                raise RuntimeError(
                    f"{kind}.{index} is out of range: the body exposes {count} "
                    f"{kind.lower()}(s). Use catia_list_faces / catia_list_edges to "
                    "enumerate valid indices (they change whenever the model changes)."
                )
            refs.append(solid[index - 1])
        return count, refs
    finally:
        try:
            selection.Clear()
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------------- vectors
def _norm(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(value * value for value in vector))
    return [value / length for value in vector] if length > 1e-12 else list(vector)


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _round(vector: list[float], digits: int = 4) -> list[float]:
    return [round(value + 0.0, digits) for value in vector]  # + 0.0 turns -0.0 into 0.0


def parse_direction(spec: Any) -> tuple[list[float], bool]:
    """'+z' -> ((0,0,1), signed); 'z' -> ((0,0,1), unsigned); [x, y, z] -> unit vector, signed."""
    if isinstance(spec, str):
        match = re.fullmatch(r"\s*([+-]?)\s*([xyzXYZ])\s*", spec)
        if not match:
            raise ValueError(f"direction/normal must look like '+z', '-x', 'y' or [x, y, z], got {spec!r}")
        sign, axis = match.group(1), match.group(2).lower()
        vector = list(_AXES[axis])
        if sign == "-":
            vector = [-value for value in vector]
        return vector, sign != ""
    if isinstance(spec, (list, tuple)) and len(spec) == 3:
        vector = _norm([float(value) for value in spec])
        if not any(vector):
            raise ValueError("a direction vector must not be zero")
        return vector, True
    raise ValueError(f"direction/normal must be an axis string or [x, y, z], got {spec!r}")


def matches_direction(vector: list[float] | None, spec: Any, tolerance_deg: float = NORMAL_TOLERANCE_DEG) -> bool:
    """Is ``vector`` within the tolerance of ``spec`` (sign counts only if the spec has one)?"""
    if vector is None:
        return False
    wanted, signed = parse_direction(spec)
    cosine = _dot(_norm(vector), wanted)
    limit = math.cos(math.radians(tolerance_deg))
    return cosine >= limit if signed else abs(cosine) >= limit


def orient_outward(normal: list[float], face_center: list[float], body_center: list[float] | None) -> list[float]:
    """CATIA's GetPlane gives an arbitrary side. Point the normal away from the solid's
    centre of gravity. Exact for convex faces; a heuristic for concave ones."""
    if body_center is None:
        return normal
    away = [f - b for f, b in zip(face_center, body_center)]
    return normal if _dot(normal, away) >= 0 else [-value for value in normal]


# ----------------------------------------------------------------------------- measuring
def spa_workbench(part: Any, app: Any) -> Any:
    try:
        return part.Parent.GetWorkbench("SPAWorkbench")
    except AttributeError:
        return app.GetWorkbench("SPAWorkbench")


def body_center_of_gravity(app: Any, part: Any, body: Any, spa: Any) -> list[float] | None:
    from catia_mcp.tools.measurement import read_measurable_array

    try:
        measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
        return read_measurable_array(app, measurable, "GetCOG", 3)
    except Exception:  # noqa: BLE001 -- the orientation then stays as CATIA reports it
        return None


def describe_face(app: Any, spa: Any, ref: Any, body_center: list[float] | None = None) -> dict[str, Any]:
    from catia_mcp.tools.measurement import _bound_measurable, read_measurable_array

    measurable = spa.GetMeasurable(ref)
    bound = _bound_measurable(measurable)
    info: dict[str, Any] = {}
    try:
        info["area_mm2"] = round(float(bound.Area) * _M2_TO_MM2, 3)
    except Exception:  # noqa: BLE001
        pass
    try:
        info["center"] = _round(read_measurable_array(app, measurable, "GetCOG", 3), 3)
    except Exception:  # noqa: BLE001
        pass
    normal = None
    try:
        plane = read_measurable_array(app, measurable, "GetPlane", 9)
        normal = _norm(_cross(plane[3:6], plane[6:9]))
        if not any(normal):
            normal = None
    except Exception:  # noqa: BLE001 -- not a plane
        pass
    if normal is not None:
        if "center" in info:
            normal = orient_outward(normal, info["center"], body_center)
        info["type"] = "plane"
        info["normal"] = _round(normal)
        return info
    try:
        info["radius_mm"] = round(float(bound.Radius), 3)
        info["type"] = "round"  # cylinder, cone, sphere, torus
    except Exception:  # noqa: BLE001
        info["type"] = "other"
    return info


def describe_edge(app: Any, spa: Any, ref: Any) -> dict[str, Any]:
    from catia_mcp.tools.measurement import _bound_measurable, read_measurable_array

    measurable = spa.GetMeasurable(ref)
    bound = _bound_measurable(measurable)
    info: dict[str, Any] = {}
    length = None
    try:
        length = float(bound.Length)
        info["length_mm"] = round(length, 3)
    except Exception:  # noqa: BLE001
        pass
    points = None
    try:
        raw = read_measurable_array(app, measurable, "GetPointsOnCurve", 9)
        if any(abs(value) > 0 for value in raw):
            points = (raw[0:3], raw[3:6], raw[6:9])
            info["start"], info["mid"], info["end"] = (_round(point, 3) for point in points)
    except Exception:  # noqa: BLE001
        pass
    center = radius = direction = None
    try:
        center = read_measurable_array(app, measurable, "GetCenter", 3)
        radius = float(bound.Radius)
    except Exception:  # noqa: BLE001
        center = radius = None
    try:
        direction = _norm(read_measurable_array(app, measurable, "GetDirection", 3))
        if not any(direction):
            direction = None
    except Exception:  # noqa: BLE001
        direction = None
    if center is not None and radius is not None:
        closed = points is None or math.dist(points[0], points[2]) <= 1e-6 * max(radius, 1.0)
        info["type"] = "circle" if closed else "arc"  # an arc is part of a circle: start != end
        info["center"] = _round(center, 3)
        info["radius_mm"] = round(radius, 3)
        if direction is not None:
            info["axis"] = _round(direction)
    elif direction is not None and points is not None and length:
        chord = math.dist(points[0], points[2])
        if abs(chord - length) <= 1e-3 * max(length, 1.0):
            info["type"] = "line"
            info["direction"] = _round(direction)
        else:
            info["type"] = "curve"
    else:
        info["type"] = "curve"
    return info


def circle_extent(center: list[float], radius: float, axis: list[float]) -> tuple[list[float], list[float]]:
    """Axis-aligned extent of a circle: along each axis the half-width is r * sqrt(1 - n_i^2)."""
    unit = _norm(axis)
    half = [radius * math.sqrt(max(0.0, 1.0 - n * n)) for n in unit]
    return [c - h for c, h in zip(center, half)], [c + h for c, h in zip(center, half)]


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [x - y for x, y in zip(a, b)]


def arc_extent(
    center: list[float], radius: float, axis: list[float],
    start: list[float], mid: list[float], end: list[float],
) -> tuple[list[float], list[float]]:
    """Axis-aligned extent of a circular ARC given by its start, middle and end points.

    A closed circle is the special case start == end (the whole circle). The middle point
    decides which way round the arc goes, which the three points alone leave open. Treating a
    short arc of a huge radius as a full circle, as an earlier version did, put the box of a
    100 mm flange at 107 m: one arc of radius 56 m and length 8 mm was enough.
    """
    n = _norm(axis)
    closed = math.dist(start, end) <= 1e-6 * max(radius, 1.0)
    if closed:
        return circle_extent(center, radius, axis)
    u = _norm(_sub(start, center))
    v = _cross(n, u)

    def angle(point: list[float]) -> float:
        d = _sub(point, center)
        return math.atan2(_dot(d, v), _dot(d, u)) % (2 * math.pi)

    a_mid, a_end = angle(mid), angle(end)
    span = a_end if a_mid < a_end else a_end - 2 * math.pi  # counter-clockwise or clockwise
    low, high = min(0.0, span), max(0.0, span)

    def point_at(phi: float) -> list[float]:
        return [c + radius * (ui * math.cos(phi) + vi * math.sin(phi)) for c, ui, vi in zip(center, u, v)]

    candidates = [0.0, span]
    for ui, vi in zip(u, v):  # where each coordinate is largest and smallest along the circle
        peak = math.atan2(vi, ui)
        for phi in (peak, peak + math.pi):
            for turn in (-2 * math.pi, 0.0, 2 * math.pi):
                if low - 1e-12 <= phi + turn <= high + 1e-12:
                    candidates.append(phi + turn)
    points = [point_at(phi) for phi in candidates]
    return (
        [min(p[i] for p in points) for i in range(3)],
        [max(p[i] for p in points) for i in range(3)],
    )


def edge_extent_points(app: Any, spa: Any, ref: Any) -> list[list[float]]:
    """Points to add to a bounding box for one edge, beyond the vertices.

    Straight edges add nothing (their ends are vertices, and a length that equals the chord
    identifies them with one cheap read). Circles and arcs add their exact extent; other curves
    their start, middle and end points.
    """
    from catia_mcp.tools.measurement import _bound_measurable, read_measurable_array

    measurable = spa.GetMeasurable(ref)
    bound = _bound_measurable(measurable)
    try:
        raw = read_measurable_array(app, measurable, "GetPointsOnCurve", 9)
    except Exception:  # noqa: BLE001
        return []
    if not any(abs(value) > 0 for value in raw):
        return []
    start, mid, end = raw[0:3], raw[3:6], raw[6:9]
    try:
        length = float(bound.Length)
    except Exception:  # noqa: BLE001
        length = None
    if length and abs(math.dist(start, end) - length) <= 1e-3 * max(length, 1.0):
        return []  # straight
    try:
        center = read_measurable_array(app, measurable, "GetCenter", 3)
        radius = float(bound.Radius)
        axis = read_measurable_array(app, measurable, "GetDirection", 3)
        if any(axis) and radius > 0:
            low, high = arc_extent(center, radius, axis, start, mid, end)
            return [low, high]
    except Exception:  # noqa: BLE001 -- not a circle or an arc
        pass
    return [start, mid, end]


# ----------------------------------------------------------------------------- queries
def _position(item: dict[str, Any]) -> list[float] | None:
    return item.get("center") or item.get("mid")


_SORT_KEYS = {
    "area": lambda item: item.get("area_mm2"),
    "length": lambda item: item.get("length_mm"),
    "x": lambda item: (_position(item) or [None, None, None])[0],
    "y": lambda item: (_position(item) or [None, None, None])[1],
    "z": lambda item: (_position(item) or [None, None, None])[2],
}


def select_items(
    items: list[dict[str, Any]],
    *,
    normal: Any = None,
    direction: Any = None,
    type: str | None = None,  # noqa: A002 -- mirrors the tool argument
    min_area_mm2: float | None = None,
    max_area_mm2: float | None = None,
    min_length_mm: float | None = None,
    max_length_mm: float | None = None,
    sort_by: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Filter, sort and cut a list of described faces or edges. Indices are kept."""
    chosen = []
    for item in items:
        if type is not None and item.get("type") != type:
            continue
        if normal is not None and not matches_direction(item.get("normal"), normal):
            continue
        if direction is not None and not matches_direction(item.get("direction"), direction):
            continue
        if min_area_mm2 is not None and not (item.get("area_mm2") is not None and item["area_mm2"] >= min_area_mm2):
            continue
        if max_area_mm2 is not None and not (item.get("area_mm2") is not None and item["area_mm2"] <= max_area_mm2):
            continue
        if min_length_mm is not None and not (item.get("length_mm") is not None and item["length_mm"] >= min_length_mm):
            continue
        if max_length_mm is not None and not (item.get("length_mm") is not None and item["length_mm"] <= max_length_mm):
            continue
        chosen.append(item)
    if sort_by:
        descending = sort_by.startswith("-")
        key = _SORT_KEYS.get(sort_by.lstrip("-+"))
        if key is None:
            raise ValueError(
                f"sort_by must be one of area, length, x, y, z, optionally prefixed with '-' for "
                f"descending order; got {sort_by!r}"
            )
        known = [item for item in chosen if key(item) is not None]
        unknown = [item for item in chosen if key(item) is None]
        chosen = sorted(known, key=key, reverse=descending) + unknown
    if limit is not None:
        chosen = chosen[: max(int(limit), 0)]
    return chosen
