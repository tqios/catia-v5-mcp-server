"""Composite tools: a whole profile and its extrusion in one call.

Building a plate with holes through the single-purpose tools takes a sketch, one call per
line or circle, a close and a pad: eight or more round trips, each a chance to leave a half
finished sketch behind. ``catia_extrude_profile`` takes the loops (outer outline, holes) and
the length and does all of it, validating the input before CATIA is touched.
"""

from __future__ import annotations

import math
import re
from typing import Any

from catia_mcp.connection import CATIAConnection

_SHAPES = ("polyline", "rectangle", "centered_rectangle", "circle")


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    return float(value)


def normalize_loop(index: int, loop: Any) -> tuple[str, dict[str, Any]]:
    """Check one loop and return (shape, parameters); raise ValueError naming loops[index]."""
    where = f"loops[{index}]"
    if not isinstance(loop, dict) or loop.get("shape") not in _SHAPES:
        raise ValueError(f"{where}: 'shape' must be one of {', '.join(_SHAPES)}")
    shape = loop["shape"]
    if shape == "polyline":
        points = loop.get("points")
        if not isinstance(points, list) or len(points) < 3:
            raise ValueError(f"{where}: a polyline needs at least 3 points [[x, y], ...]; it is closed automatically")
        checked = []
        for position, point in enumerate(points):
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError(f"{where}: point {position} must be [x, y], got {point!r}")
            checked.append([_number(point[0], f"{where} point {position} x"), _number(point[1], f"{where} point {position} y")])
        area = 0.5 * abs(sum(
            checked[i][0] * checked[(i + 1) % len(checked)][1] - checked[(i + 1) % len(checked)][0] * checked[i][1]
            for i in range(len(checked))
        ))
        if area < 1e-9:
            raise ValueError(f"{where}: the points enclose no area (collinear or repeated)")
        return shape, {"points": checked}
    if shape == "rectangle":
        x1, y1, x2, y2 = (_number(loop.get(key), f"{where} {key}") for key in ("x1", "y1", "x2", "y2"))
        if x1 == x2 or y1 == y2:
            raise ValueError(f"{where}: the rectangle has no area")
        return shape, {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
    if shape == "centered_rectangle":
        width, height = _number(loop.get("width"), f"{where} width"), _number(loop.get("height"), f"{where} height")
        if width <= 0 or height <= 0:
            raise ValueError(f"{where}: width and height must be positive")
        return shape, {"cx": _number(loop.get("cx", 0), f"{where} cx"), "cy": _number(loop.get("cy", 0), f"{where} cy"),
                       "width": width, "height": height}
    radius = _number(loop.get("radius"), f"{where} radius")
    if radius <= 0:
        raise ValueError(f"{where}: the radius must be positive")
    return shape, {"cx": _number(loop.get("cx", 0), f"{where} cx"), "cy": _number(loop.get("cy", 0), f"{where} cy"),
                   "radius": radius}


class ProfileTools:
    """One call from outline to solid, built on the sketcher and Part Design tools."""

    def __init__(self, connection: CATIAConnection, sketcher: Any, part_design: Any) -> None:
        self.conn = connection
        self.sketcher = sketcher
        self.part_design = part_design

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_extrude_profile",
                "description": (
                    "Sketch one or more closed loops and pad (grow) or pocket (cut) them in a single call: "
                    "create the sketch, draw the loops, close it, and extrude. Loops can be an outer "
                    "outline plus holes: a plate with two holes is a rectangle and two circles. The "
                    "support is chosen like catia_create_sketch ('plane' with optional 'offset', a "
                    "'face' = 'Face.N', or a 'plane_name'); all coordinates are in the sketch's 2D "
                    "system, which the answer reports in 3D. The input is validated before CATIA is "
                    "touched; if the extrusion fails the sketch is left closed and named in the error. "
                    "The result carries the measured volume change like pad and pocket do."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "loops": {
                            "type": "array",
                            "minItems": 1,
                            "description": (
                                "Closed loops, in mm. Each is {shape: 'polyline', points: [[x, y], ...]} "
                                "(closed automatically), {shape: 'rectangle', x1, y1, x2, y2}, "
                                "{shape: 'centered_rectangle', cx, cy, width, height} or "
                                "{shape: 'circle', cx, cy, radius}. Put holes inside the outline."
                            ),
                            "items": {
                                "type": "object",
                                "properties": {
                                    "shape": {"type": "string", "enum": list(_SHAPES)},
                                    "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                                    "x1": {"type": "number"}, "y1": {"type": "number"},
                                    "x2": {"type": "number"}, "y2": {"type": "number"},
                                    "cx": {"type": "number"}, "cy": {"type": "number"},
                                    "width": {"type": "number"}, "height": {"type": "number"},
                                    "radius": {"type": "number"},
                                },
                                "required": ["shape"],
                            },
                        },
                        "length": {"type": "number", "description": "Pad height or pocket depth in mm (positive)"},
                        "mode": {"type": "string", "enum": ["pad", "pocket"], "default": "pad"},
                        "plane": {"type": "string", "enum": ["xy", "yz", "zx"], "description": "Origin plane (default xy)"},
                        "offset": {"type": "number", "description": "Shift 'plane' by this many mm along its normal"},
                        "face": {"type": "string", "description": "Sketch on this planar face, 'Face.N'"},
                        "plane_name": {"type": "string", "description": "Sketch on this existing planar element"},
                        "direction": {"type": "string", "enum": ["normal", "reverse", "both"],
                                      "description": "Pad: normal, reverse or both; pocket: normal or reverse (omit to let a pocket pick the side that cuts)"},
                        "symmetric": {"type": "boolean", "description": "Extrude equally on both sides (total = length)"},
                    },
                    "required": ["loops", "length"],
                },
            }
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        if tool_name == "catia_extrude_profile":
            return self._extrude_profile(arguments)
        raise ValueError(f"Unknown profile tool: {tool_name}")

    def _extrude_profile(self, args: dict[str, Any]) -> str:
        loops = [normalize_loop(index, loop) for index, loop in enumerate(args["loops"])]
        length = _number(args["length"], "length")
        if length <= 0:
            raise ValueError("length must be positive")
        mode = args.get("mode", "pad")
        if mode not in ("pad", "pocket"):
            raise ValueError("mode must be 'pad' or 'pocket'")
        direction = args.get("direction")
        if direction is not None and (direction not in ("normal", "reverse", "both") or (mode == "pocket" and direction == "both")):
            raise ValueError("direction must be 'normal' or 'reverse' for a pocket, 'normal', 'reverse' or 'both' for a pad")

        support = {key: args[key] for key in ("plane", "offset", "face", "plane_name") if args.get(key) is not None}
        created = self.sketcher.execute("catia_create_sketch", support)
        try:
            for shape, params in loops:
                self._draw(shape, params)
            closed = self.sketcher.execute("catia_close_sketch", {})
        except Exception as error:
            self._abandon_sketch()
            raise RuntimeError(f"Drawing the profile failed ({error}). The sketch was left closed and unused.") from error
        match = re.search(r"Sketch '([^']+)'", closed)
        sketch_name = match.group(1) if match else None

        if mode == "pad":
            extrusion = {"height": length, "symmetric": bool(args.get("symmetric", False))}
            tool = "catia_pad"
        else:
            extrusion = {"depth": length, "symmetric": bool(args.get("symmetric", False))}
            tool = "catia_pocket"
        if direction is not None:
            extrusion["direction"] = direction
        if sketch_name:
            extrusion["sketch_name"] = sketch_name
        try:
            result = self.part_design.execute(tool, extrusion)
        except Exception as error:
            raise RuntimeError(
                f"The profile sketch '{sketch_name}' was drawn and closed, but the {mode} failed: {error}"
            ) from error
        support_text = created.split(". Ready")[0].replace("Sketch created on ", "")
        kinds = ", ".join(shape for shape, _ in loops)
        return f"Profile '{sketch_name}' on {support_text}: {len(loops)} loop(s) ({kinds}). {result}"

    def _draw(self, shape: str, params: dict[str, Any]) -> None:
        if shape == "polyline":
            self.sketcher.execute("catia_sketch_polyline", {"points": params["points"], "closed": True})
        elif shape == "rectangle":
            self.sketcher.execute("catia_sketch_rectangle", params)
        elif shape == "centered_rectangle":
            self.sketcher.execute("catia_sketch_centered_rectangle", params)
        else:
            self.sketcher.execute("catia_sketch_circle", params)

    def _abandon_sketch(self) -> None:
        try:
            self.sketcher.execute("catia_close_sketch", {})
        except Exception:  # noqa: BLE001 -- the original error is the one that matters
            pass
