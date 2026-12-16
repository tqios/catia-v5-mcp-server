"""Generative Shape Design (GSD) tools for CATIA V5.

Wireframe and surface creation via Part.HybridShapeFactory:
points, lines, planes, 3D splines, circles, projections, intersections,
multi-sections surface (loft), sweep, extrude, revolve, fill, blend, offset,
join, split, trim, symmetry — plus ThickSurface/CloseSurface to turn
surfaces back into Part Design solids.

All GSD features live in a Geometrical Set (HybridBody). Elements are
addressed by their tree name; most creation tools accept an optional
'name' to rename the result so later tools can reference it.
All dimensions are in millimeters, angles in degrees.
"""

from __future__ import annotations

import json
from typing import Any

from catia_mcp.connection import CATIAConnection

# Origin plane aliases (same convention as sketcher.py)
PLANE_MAP = {
    "xy": "PlaneXY",
    "yz": "PlaneYZ",
    "zx": "PlaneZX",
    "xz": "PlaneZX",  # alias
}

# Schema fragment: an element addressed by tree name, or [x, y, z] coordinates
# (coordinates create a new 3D point on the fly).
POINT_OR_NAME = {
    "oneOf": [
        {"type": "string", "description": "Name of an existing point element"},
        {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
            "description": "[x, y, z] coordinates in mm (creates a new point)",
        },
    ],
}


class GSDTools:
    """Tools for Generative Shape Design (wireframe & surface) in CATIA V5."""

    DEFAULT_GEOSET = "GSD_Set"

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_geoset_name: str | None = None

    # ────────────────────────────────────────────────────────────
    # Tool definitions
    # ────────────────────────────────────────────────────────────

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_gsd_create_geoset",
                "description": (
                    "Create a new Geometrical Set (HybridBody) in the active Part, at the top "
                    "level or inside 'parent', and make it the active target for subsequent GSD "
                    "elements."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name for the new geometrical set",
                            "default": "GSD_Set",
                        },
                        "parent": {
                            "type": "string",
                            "description": "Path or name of the geometrical set to create it in (see catia_gsd_list_elements)",
                        },
                    },
                },
            },
            {
                "name": "catia_gsd_set_active_geoset",
                "description": (
                    "Select which Geometrical Set receives subsequently created GSD elements. "
                    "Without an active set, a part with several sets refuses to create elements."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Path ('Parent/Child') or name of an existing geometrical set; a name shared by several sets must be given as a path",
                        },
                    },
                    "required": ["name"],
                },
            },
            {
                "name": "catia_gsd_list_elements",
                "description": (
                    "List geometrical sets (each with its 'path', nested sets included) with their "
                    "wireframe/surface elements and sketches, plus sketches in solid bodies. Element "
                    "names repeat in real parts: 'duplicate_names' lists them, and a repeated name is "
                    "written 'path::name' in the other GSD tools. With describe=true each element is "
                    "{name, kind (surface, curve, plane, point), area_mm2 or length_mm, up_to_date}. "
                    "Filters: geoset (part of a path), name (part of an element name), kind (needs "
                    "describe), skip_empty, limit (most elements returned)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "geoset": {"type": "string", "description": "Keep sets whose path contains this text"},
                        "name": {"type": "string", "description": "Keep elements whose name contains this text"},
                        "kind": {"type": "string", "enum": ["surface", "curve", "plane", "point", "other"],
                                 "description": "Keep elements of this kind (implies describe)"},
                        "describe": {"type": "boolean", "description": "Give each element's kind, size and update state (about 7 ms each)"},
                        "skip_empty": {"type": "boolean", "description": "Leave out sets with nothing to show (implied by name and kind)"},
                        "limit": {"type": "integer", "minimum": 1, "description": "Most elements to return"},
                    },
                },
            },
            {
                "name": "catia_gsd_point",
                "description": "Create a 3D point at (x, y, z). Coordinates in mm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number", "description": "X coordinate (mm)"},
                        "y": {"type": "number", "description": "Y coordinate (mm)"},
                        "z": {"type": "number", "description": "Z coordinate (mm)"},
                        "name": {"type": "string", "description": "Optional name for the point"},
                    },
                    "required": ["x", "y", "z"],
                },
            },
            {
                "name": "catia_gsd_line",
                "description": (
                    "Create a 3D line between two points. Each point is an existing "
                    "element name or [x, y, z] coordinates."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "point1": POINT_OR_NAME,
                        "point2": POINT_OR_NAME,
                        "name": {"type": "string", "description": "Optional name for the line"},
                    },
                    "required": ["point1", "point2"],
                },
            },
            {
                "name": "catia_gsd_plane_offset",
                "description": (
                    "Create a plane offset from a reference plane. Reference is 'xy', 'yz', "
                    "'zx', or the name of an existing plane element."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "base_plane": {
                            "type": "string",
                            "description": "Reference plane: 'xy', 'yz', 'zx', or element name",
                        },
                        "offset": {"type": "number", "description": "Offset distance (mm)"},
                        "reverse": {
                            "type": "boolean",
                            "description": "Offset in the opposite direction",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the plane"},
                    },
                    "required": ["base_plane", "offset"],
                },
            },
            {
                "name": "catia_gsd_plane_3points",
                "description": "Create a plane through three points (element names or [x,y,z]).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "point1": POINT_OR_NAME,
                        "point2": POINT_OR_NAME,
                        "point3": POINT_OR_NAME,
                        "name": {"type": "string", "description": "Optional name for the plane"},
                    },
                    "required": ["point1", "point2", "point3"],
                },
            },
            {
                "name": "catia_gsd_spline",
                "description": (
                    "Create a 3D spline through a list of points. Each point is an existing "
                    "element name or [x, y, z] coordinates in mm."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "points": {
                            "type": "array",
                            "items": POINT_OR_NAME,
                            "minItems": 2,
                            "description": "Points the spline passes through, in order",
                        },
                        "closed": {
                            "type": "boolean",
                            "description": "Close the spline into a loop",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the spline"},
                    },
                    "required": ["points"],
                },
            },
            {
                "name": "catia_gsd_circle",
                "description": (
                    "Create a full 3D circle from a center point, a support plane, and a "
                    "radius. Useful as a section for multi-sections surfaces."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "center": POINT_OR_NAME,
                        "support_plane": {
                            "type": "string",
                            "description": "Support plane: 'xy', 'yz', 'zx', or element name",
                        },
                        "radius": {"type": "number", "description": "Radius (mm)"},
                        "name": {"type": "string", "description": "Optional name for the circle"},
                    },
                    "required": ["center", "support_plane", "radius"],
                },
            },
            {
                "name": "catia_gsd_project",
                "description": "Project a curve/point onto a support surface or plane.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {
                            "type": "string",
                            "description": "Name of the element to project",
                        },
                        "support": {
                            "type": "string",
                            "description": "Projection support: 'xy', 'yz', 'zx', or element name",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "support"],
                },
            },
            {
                "name": "catia_gsd_intersection",
                "description": "Create the intersection of two elements (e.g. surface ∩ plane).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element1": {"type": "string", "description": "First element name"},
                        "element2": {
                            "type": "string",
                            "description": "Second element: 'xy', 'yz', 'zx', or element name",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element1", "element2"],
                },
            },
            {
                "name": "catia_gsd_multi_section_surface",
                "description": (
                    "Create a Multi-sections Surface (loft) through 2+ section curves "
                    "(sketches, circles, splines...), optionally following guide curves. "
                    "Sections should be listed in order along the lofting direction."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sections": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": "Section curve element names, in lofting order",
                        },
                        "guides": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional guide curve element names. Each guide MUST "
                                "geometrically intersect every section, or the surface fails."
                            ),
                        },
                        "orientations": {
                            "type": "array",
                            "items": {"type": "integer", "enum": [1, -1]},
                            "description": (
                                "Optional per-section orientation, same length/order as "
                                "sections. Set -1 for a section whose curve direction opposes "
                                "the others (otherwise the loft twists or fails). Default: all 1."
                            ),
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["sections"],
                },
            },
            {
                "name": "catia_gsd_sweep",
                "description": (
                    "Create a swept surface by sweeping a profile curve along a guide curve "
                    "(explicit sweep)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile curve element name"},
                        "guide": {"type": "string", "description": "Guide curve element name"},
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "guide"],
                },
            },
            {
                "name": "catia_gsd_extrude",
                "description": (
                    "Extrude a profile (curve/sketch) into a surface along a direction "
                    "vector. limit1/limit2 are the extents on each side (mm)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile element name"},
                        "direction": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                            "description": "Extrusion direction vector [x, y, z]",
                        },
                        "limit1": {"type": "number", "description": "Length along direction (mm)"},
                        "limit2": {
                            "type": "number",
                            "description": "Length opposite to direction (mm)",
                            "default": 0,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "direction", "limit1"],
                },
            },
            {
                "name": "catia_gsd_revolve",
                "description": (
                    "Revolve a profile curve around an axis line to create a surface of "
                    "revolution. Angles in degrees."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile element name"},
                        "axis": {"type": "string", "description": "Axis line element name"},
                        "angle1": {
                            "type": "number",
                            "description": "First angle limit (degrees)",
                            "default": 360,
                        },
                        "angle2": {
                            "type": "number",
                            "description": "Second angle limit (degrees)",
                            "default": 0,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "axis"],
                },
            },
            {
                "name": "catia_gsd_fill",
                "description": (
                    "Create a Fill surface bounded by a closed contour of curves "
                    "(one closed curve or several connected curves)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "boundaries": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "description": "Boundary curve element names, in contour order",
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["boundaries"],
                },
            },
            {
                "name": "catia_gsd_blend",
                "description": "Create a Blend surface connecting two curves.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curve1": {"type": "string", "description": "First curve element name"},
                        "curve2": {"type": "string", "description": "Second curve element name"},
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["curve1", "curve2"],
                },
            },
            {
                "name": "catia_gsd_offset_surface",
                "description": "Create a surface offset from an existing surface.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                        "offset": {"type": "number", "description": "Offset distance (mm)"},
                        "reverse": {
                            "type": "boolean",
                            "description": "Offset in the opposite direction",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["surface", "offset"],
                },
            },
            {
                "name": "catia_gsd_join",
                "description": "Join (assemble) two or more curves or surfaces into one element.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "elements": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": "Element names to join",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["elements"],
                },
            },
            {
                "name": "catia_gsd_split",
                "description": (
                    "Split an element by a cutting element, keeping one side. "
                    "Use orientation to flip which side is kept."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to split"},
                        "cutter": {
                            "type": "string",
                            "description": "Cutting element: 'xy', 'yz', 'zx', or element name",
                        },
                        "reverse": {
                            "type": "boolean",
                            "description": "Keep the other side",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "cutter"],
                },
            },
            {
                "name": "catia_gsd_trim",
                "description": (
                    "Mutually trim two elements, keeping one side of each. "
                    "Use reverse flags to flip which sides are kept."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element1": {"type": "string", "description": "First element name"},
                        "element2": {"type": "string", "description": "Second element name"},
                        "reverse1": {
                            "type": "boolean",
                            "description": "Keep the other side of element1",
                            "default": False,
                        },
                        "reverse2": {
                            "type": "boolean",
                            "description": "Keep the other side of element2",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element1", "element2"],
                },
            },
            {
                "name": "catia_gsd_symmetry",
                "description": "Mirror an element about a plane ('xy', 'yz', 'zx', or plane name).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to mirror"},
                        "plane": {
                            "type": "string",
                            "description": "Mirror plane: 'xy', 'yz', 'zx', or element name",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "plane"],
                },
            },
            {
                "name": "catia_gsd_thick_surface",
                "description": (
                    "Turn a surface into a SOLID by adding thickness (Part Design "
                    "ThickSurface). The solid is created in the active body."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                        "thickness1": {
                            "type": "number",
                            "description": "Thickness on the primary side (mm)",
                        },
                        "thickness2": {
                            "type": "number",
                            "description": "Thickness on the other side (mm)",
                            "default": 0,
                        },
                    },
                    "required": ["surface", "thickness1"],
                },
            },
            {
                "name": "catia_gsd_close_surface",
                "description": (
                    "Turn a closed (watertight) surface into a SOLID (Part Design "
                    "CloseSurface). The solid is created in the active body."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                    },
                    "required": ["surface"],
                },
            },
        ]

    # ────────────────────────────────────────────────────────────
    # Dispatch
    # ────────────────────────────────────────────────────────────

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_gsd_create_geoset":
                return self._create_geoset(arguments)
            case "catia_gsd_set_active_geoset":
                return self._set_active_geoset(arguments)
            case "catia_gsd_list_elements":
                return self._list_elements(arguments)
            case "catia_gsd_point":
                return self._point(arguments)
            case "catia_gsd_line":
                return self._line(arguments)
            case "catia_gsd_plane_offset":
                return self._plane_offset(arguments)
            case "catia_gsd_plane_3points":
                return self._plane_3points(arguments)
            case "catia_gsd_spline":
                return self._spline(arguments)
            case "catia_gsd_circle":
                return self._circle(arguments)
            case "catia_gsd_project":
                return self._project(arguments)
            case "catia_gsd_intersection":
                return self._intersection(arguments)
            case "catia_gsd_multi_section_surface":
                return self._multi_section_surface(arguments)
            case "catia_gsd_sweep":
                return self._sweep(arguments)
            case "catia_gsd_extrude":
                return self._extrude(arguments)
            case "catia_gsd_revolve":
                return self._revolve(arguments)
            case "catia_gsd_fill":
                return self._fill(arguments)
            case "catia_gsd_blend":
                return self._blend(arguments)
            case "catia_gsd_offset_surface":
                return self._offset_surface(arguments)
            case "catia_gsd_join":
                return self._join(arguments)
            case "catia_gsd_split":
                return self._split(arguments)
            case "catia_gsd_trim":
                return self._trim(arguments)
            case "catia_gsd_symmetry":
                return self._symmetry(arguments)
            case "catia_gsd_thick_surface":
                return self._thick_surface(arguments)
            case "catia_gsd_close_surface":
                return self._close_surface(arguments)
            case _:
                raise ValueError(f"Unknown GSD tool: {tool_name}")

    # ────────────────────────────────────────────────────────────
    # Helpers: geoset management and element resolution
    # ────────────────────────────────────────────────────────────

    def _factory(self) -> Any:
        return self.conn.get_active_part().HybridShapeFactory

    def _iter_geosets(self, hybrid_bodies: Any):
        """Yield all geometrical sets, including nested ones."""
        for _, hb in self._iter_geosets_with_paths(hybrid_bodies):
            yield hb

    def _iter_geosets_with_paths(self, hybrid_bodies: Any, prefix: str = ""):
        """Yield (path, geoset) for every geometrical set, nested ones included.

        A set's name is not an identity: a real part had 145 sets, many with the same name
        ('Split', 'BPR SD End Cut Surface'). The path ('Parent/Child') tells them apart.
        """
        for i in range(1, hybrid_bodies.Count + 1):
            hb = hybrid_bodies.Item(i)
            path = f"{prefix}/{hb.Name}" if prefix else str(hb.Name)
            yield path, hb
            try:
                yield from self._iter_geosets_with_paths(hb.HybridBodies, path)
            except Exception:  # noqa: BLE001 -- a set without children
                pass

    def _find_geoset(self, spec: str) -> tuple[str, Any]:
        """A set by its path or, when the name is unique, by its name."""
        part = self.conn.get_active_part()
        sets = list(self._iter_geosets_with_paths(part.HybridBodies))
        for path, hb in sets:
            if path == spec:
                return path, hb
        named = [(path, hb) for path, hb in sets if str(hb.Name) == spec]
        if len(named) == 1:
            return named[0]
        if len(named) > 1:
            raise RuntimeError(
                f"{len(named)} geometrical sets are named '{spec}': "
                f"{', '.join(path for path, _ in named[:8])}. Use the full path."
            )
        available = [path for path, _ in sets]
        raise RuntimeError(
            f"Geometrical set '{spec}' not found. Available: "
            f"{available[:20] or 'none'}" + (f" (and {len(available) - 20} more)" if len(available) > 20 else "")
        )

    def _get_geoset(self) -> Any:
        """The active geometrical set. Without one, a part with exactly one set uses it and a part
        with none gets a default set; a part with several refuses to guess, because the element
        would land in whichever set happens to come first (on a real part, '#Final Shape')."""
        part = self.conn.get_active_part()
        hbs = part.HybridBodies

        if self._active_geoset_name:
            for path, hb in self._iter_geosets_with_paths(hbs):
                if path == self._active_geoset_name:
                    return hb
            # The remembered geoset is gone (document changed): fall through
            self._active_geoset_name = None

        sets = list(self._iter_geosets_with_paths(hbs))
        if len(sets) == 1:
            self._active_geoset_name = sets[0][0]
            return sets[0][1]
        if len(sets) > 1:
            raise RuntimeError(
                f"The part has {len(sets)} geometrical sets and none is active, so the new element "
                "would go into an arbitrary one. Choose with catia_gsd_set_active_geoset "
                "(a path such as 'Parent/Child' works) or make a new one with catia_gsd_create_geoset."
            )
        hb = hbs.Add()
        hb.Name = self.DEFAULT_GEOSET
        self._active_geoset_name = str(hb.Name)
        return hb

    def _find_element(self, name: str) -> Any:
        """Find a wireframe/surface element or sketch by its tree name.

        Origin planes (xy/yz/zx aliases) first. Then the hybrid shapes and sketches of every
        geometrical set (nested included) and the sketches of the solid bodies. Names repeat in
        real parts (144 element names were used more than once in one flange part), so:
        'path::name' picks the element in that set (path as in catia_gsd_list_elements); a plain
        name that exists in several places resolves to the one in the active set, and otherwise
        is refused with the list of places instead of silently taking the first.
        """
        part = self.conn.get_active_part()

        key = name.lower()
        if key in PLANE_MAP:
            return getattr(part.OriginElements, PLANE_MAP[key])

        if "::" in name:
            where, _, element = name.rpartition("::")
            matches = self._matches_in(part, element, only_path=where.strip())
            if not matches:
                raise RuntimeError(f"No element '{element}' in '{where.strip()}'.")
            return matches[0][1]

        matches = self._matches_in(part, name)
        if len(matches) == 1:
            return matches[0][1]
        if not matches:
            raise RuntimeError(
                f"Element '{name}' not found in geometrical sets or body sketches. "
                "Use catia_gsd_list_elements to see available element names."
            )
        active = self._active_geoset_name
        in_active = [match for match in matches if match[0] == active]
        if len(in_active) == 1:
            return in_active[0][1]
        places = ", ".join(path for path, _ in matches[:8])
        raise RuntimeError(
            f"'{name}' exists in {len(matches)} places: {places}"
            + (" ..." if len(matches) > 8 else "")
            + f". Write it as 'path::{name}' or make its set active with catia_gsd_set_active_geoset."
        )

    def _matches_in(self, part: Any, name: str, only_path: str | None = None) -> list[tuple[str, Any]]:
        """Every element or sketch with this name as (where, object)."""
        found: list[tuple[str, Any]] = []
        for path, hb in self._iter_geosets_with_paths(part.HybridBodies):
            if only_path is not None and path != only_path:
                continue
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    found.append((path, getattr(hb, collection).Item(name)))
                except Exception:  # noqa: BLE001 -- not in this collection
                    pass
        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            if only_path is not None and str(body.Name) != only_path:
                continue
            try:
                found.append((str(body.Name), body.Sketches.Item(name)))
            except Exception:  # noqa: BLE001
                pass
        return found

    def _ref(self, name: str) -> Any:
        """Get a Reference to a named element."""
        part = self.conn.get_active_part()
        return part.CreateReferenceFromObject(self._find_element(name))

    def _point_ref(self, spec: Any) -> Any:
        """Resolve a point spec (element name or [x, y, z]) to a Reference.

        Coordinates create a new point feature in the active geoset.
        """
        if isinstance(spec, str):
            return self._ref(spec)
        if isinstance(spec, (list, tuple)) and len(spec) == 3:
            part = self.conn.get_active_part()
            point = self._factory().AddNewPointCoord(spec[0], spec[1], spec[2])
            self._get_geoset().AppendHybridShape(point)
            part.UpdateObject(point)
            return part.CreateReferenceFromObject(point)
        raise ValueError(f"Invalid point spec: {spec!r}. Use an element name or [x, y, z].")

    def _safe_update(self, feature: Any) -> None:
        """Update a feature; if CATIA rejects it, delete the broken feature so
        failed attempts don't linger in the tree, then re-raise."""
        part = self.conn.get_active_part()
        try:
            part.UpdateObject(feature)
        except Exception as e:
            try:
                selection = self.conn.active_document.Selection
                selection.Clear()
                selection.Add(feature)
                selection.Delete()
            except Exception:
                pass
            raise RuntimeError(
                f"CATIA rejected the feature (update failed) and it was removed "
                f"from the tree: {e}"
            ) from e

    def _finish(self, shape: Any, name: str | None, message: str) -> str:
        """Append a hybrid shape to the active geoset, rename, update, refresh."""
        part = self.conn.get_active_part()
        geoset = self._get_geoset()
        geoset.AppendHybridShape(shape)
        if name:
            shape.Name = name
        part.InWorkObject = shape
        self._safe_update(shape)
        self.conn.refresh_display()
        return f"{message} Element: '{shape.Name}' in geometrical set '{geoset.Name}'"

    # ────────────────────────────────────────────────────────────
    # Geoset management
    # ────────────────────────────────────────────────────────────

    def _create_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        name = args.get("name", self.DEFAULT_GEOSET)

        parent_path = None
        container = part.HybridBodies
        if args.get("parent"):
            parent_path, parent = self._find_geoset(args["parent"])
            container = parent.HybridBodies
        hb = container.Add()
        hb.Name = name
        self._active_geoset_name = f"{parent_path}/{hb.Name}" if parent_path else str(hb.Name)
        try:
            part.Update()
        except Exception:
            pass
        return f"Geometrical set '{self._active_geoset_name}' created and set as active."

    def _set_active_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        path, _ = self._find_geoset(args["name"])
        self._active_geoset_name = path
        return f"Active geometrical set: '{path}'"

    def _describe_element(self, spa: Any, part: Any, element: Any) -> dict[str, Any]:
        """Kind and size of a GSD element, from what CATIA can measure: area means a surface,
        length a curve, a plane has an area of 0 and a plane definition, a point a coordinate."""
        from catia_mcp.tools.measurement import _bound_measurable, read_measurable_array

        info: dict[str, Any] = {"name": str(element.Name)}
        kind = "other"
        try:
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(element))
            bound = _bound_measurable(measurable)
            area = length = None
            try:
                area = float(bound.Area) * 1e6
            except Exception:  # noqa: BLE001
                pass
            try:
                length = float(bound.Length)
            except Exception:  # noqa: BLE001
                pass
            if area is not None and area > 1e-6:
                kind, info["area_mm2"] = "surface", round(area, 2)
            elif length is not None and length > 0:
                kind, info["length_mm"] = "curve", round(length, 3)
            else:
                for candidate, method, count in (("plane", "GetPlane", 9), ("point", "GetPoint", 3)):
                    try:
                        values = read_measurable_array(self.conn.app, measurable, method, count)
                    except Exception:  # noqa: BLE001
                        continue
                    if any(abs(value) > 0 for value in values) or candidate == "point":
                        kind = candidate
                        break
        except Exception:  # noqa: BLE001 -- keep the name, say the kind is unknown
            pass
        info["kind"] = kind
        try:
            info["up_to_date"] = bool(part.IsUpToDate(element))
        except Exception:  # noqa: BLE001
            pass
        return info

    def _list_elements(self, args: dict[str, Any] | None = None) -> str:
        """Geometrical sets with their elements. Every set carries its 'path'; names alone are
        ambiguous on real parts. Filters and a limit keep a big part readable."""
        args = args or {}
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        geoset_filter = (args.get("geoset") or "").lower()
        name_filter = (args.get("name") or "").lower()
        kind_filter = args.get("kind")
        describe = bool(args.get("describe")) or kind_filter is not None
        limit = args.get("limit")
        skip_empty = bool(args.get("skip_empty")) or bool(name_filter) or kind_filter is not None
        if limit is not None and limit < 1:
            raise ValueError("limit must be at least 1")

        spa = None
        if describe:
            from catia_mcp import topology

            spa = topology.spa_workbench(part, self.conn.app)

        sets_out: list[dict[str, Any]] = []
        seen_names: dict[str, list[str]] = {}
        shown = matching = total_elements = 0
        truncated = False
        for path, hb in self._iter_geosets_with_paths(part.HybridBodies):
            shapes: list[Any] = []
            try:
                hs = hb.HybridShapes
                for i in range(1, hs.Count + 1):
                    shapes.append(hs.Item(i))
            except Exception:  # noqa: BLE001
                pass
            for shape in shapes:
                seen_names.setdefault(str(shape.Name), []).append(path)
            total_elements += len(shapes)
            if geoset_filter and geoset_filter not in path.lower():
                continue
            elements: list[Any] = []
            for shape in shapes:
                if name_filter and name_filter not in str(shape.Name).lower():
                    continue
                if limit is not None and shown >= limit:
                    truncated = True
                    matching += 1
                    continue
                item: Any = self._describe_element(spa, part, shape) if describe else str(shape.Name)
                if kind_filter is not None and item["kind"] != kind_filter:
                    continue
                matching += 1
                shown += 1
                elements.append(item)
            sketches: list[str] = []
            try:
                sk = hb.HybridSketches
                for i in range(1, sk.Count + 1):
                    sketches.append(str(sk.Item(i).Name))
            except Exception:  # noqa: BLE001
                pass
            if name_filter:
                sketches = [name for name in sketches if name_filter in name.lower()]
            if kind_filter is not None:
                sketches = []
            if skip_empty and not elements and not sketches:
                continue
            sets_out.append({"name": str(hb.Name), "path": path, "elements": elements, "sketches": sketches})

        body_sketches = []
        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            try:
                for j in range(1, body.Sketches.Count + 1):
                    body_sketches.append({"body": body.Name, "sketch": body.Sketches.Item(j).Name})
            except Exception:  # noqa: BLE001
                pass

        duplicates = {name: paths for name, paths in seen_names.items() if len(paths) > 1}
        result: dict[str, Any] = {
            "active_geoset": self._active_geoset_name,
            "geometrical_sets": sets_out,
            "body_sketches": body_sketches,
            "totals": {
                "elements_in_part": total_elements,
                "elements_matching": matching,
                "elements_shown": shown,
                "sets_shown": len(sets_out),
            },
        }
        if truncated:
            result["truncated"] = f"limit {limit} reached: {matching - shown} more match; narrow with geoset/name/kind"
        if duplicates:
            result["duplicate_names"] = {
                "count": len(duplicates),
                "note": "These element names exist in several sets; write 'path::name' to pick one.",
                "first": {name: paths[:4] for name, paths in list(duplicates.items())[:10]},
            }
        return json.dumps(result, indent=2, ensure_ascii=False)

    # ────────────────────────────────────────────────────────────
    # Wireframe
    # ────────────────────────────────────────────────────────────

    def _point(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        x, y, z = args["x"], args["y"], args["z"]
        point = self._factory().AddNewPointCoord(x, y, z)
        return self._finish(point, args.get("name"), f"3D point created at ({x}, {y}, {z}) mm.")

    def _line(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._point_ref(args["point1"])
        ref2 = self._point_ref(args["point2"])
        line = self._factory().AddNewLinePtPt(ref1, ref2)
        return self._finish(line, args.get("name"), "3D line created between two points.")

    def _plane_offset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        base_ref = self._ref(args["base_plane"])
        offset = args["offset"]
        reverse = args.get("reverse", False)
        plane = self._factory().AddNewPlaneOffset(base_ref, offset, reverse)
        return self._finish(
            plane, args.get("name"),
            f"Offset plane created: {offset} mm from '{args['base_plane']}'"
            f"{' (reversed)' if reverse else ''}.",
        )

    def _plane_3points(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._point_ref(args["point1"])
        ref2 = self._point_ref(args["point2"])
        ref3 = self._point_ref(args["point3"])
        plane = self._factory().AddNewPlane3Points(ref1, ref2, ref3)
        return self._finish(plane, args.get("name"), "Plane created through 3 points.")

    def _spline(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        points = args["points"]
        closed = args.get("closed", False)

        refs = [self._point_ref(p) for p in points]
        spline = self._factory().AddNewSpline()
        for ref in refs:
            spline.AddPoint(ref)
        if closed:
            spline.SetClosing(1)

        return self._finish(
            spline, args.get("name"),
            f"3D spline created through {len(points)} points{' (closed)' if closed else ''}.",
        )

    def _circle(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        center_ref = self._point_ref(args["center"])
        support_ref = self._ref(args["support_plane"])
        radius = args["radius"]

        # AddNewCircleCtrRad(center, support, geodesic, radius); limitation 1 = whole circle
        circle = self._factory().AddNewCircleCtrRad(center_ref, support_ref, False, radius)
        circle.SetLimitation(1)

        return self._finish(
            circle, args.get("name"),
            f"3D circle created: radius {radius} mm on '{args['support_plane']}'.",
        )

    def _project(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        support_ref = self._ref(args["support"])
        projection = self._factory().AddNewProject(elem_ref, support_ref)
        return self._finish(
            projection, args.get("name"),
            f"Projection of '{args['element']}' onto '{args['support']}' created.",
        )

    def _intersection(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._ref(args["element1"])
        ref2 = self._ref(args["element2"])
        inter = self._factory().AddNewIntersection(ref1, ref2)
        return self._finish(
            inter, args.get("name"),
            f"Intersection of '{args['element1']}' and '{args['element2']}' created.",
        )

    # ────────────────────────────────────────────────────────────
    # Surfaces
    # ────────────────────────────────────────────────────────────

    def _multi_section_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        sections = args["sections"]
        guides = args.get("guides", [])
        orientations = args.get("orientations") or [1] * len(sections)
        if len(orientations) != len(sections):
            raise ValueError(
                f"'orientations' has {len(orientations)} entries but there are "
                f"{len(sections)} sections — lengths must match."
            )

        loft = self._factory().AddNewLoft()
        for section_name, orientation in zip(sections, orientations):
            ref = self._ref(section_name)
            # (section, orientation, closing point). Nothing/None = automatic.
            try:
                loft.AddSectionToLoft(ref, orientation, None)
            except Exception:
                loft.AddSectionToLoft(ref, orientation)
        for guide_name in guides:
            loft.AddGuide(self._ref(guide_name))

        guides_msg = f" with {len(guides)} guide(s)" if guides else ""
        try:
            return self._finish(
                loft, args.get("name"),
                f"Multi-sections surface created through {len(sections)} sections{guides_msg}.",
            )
        except RuntimeError as e:
            raise RuntimeError(
                f"{e} Common causes: a guide that does not intersect every section "
                f"(check with measurements), or a section whose curve direction "
                f"opposes the others (flip it with orientations=-1)."
            ) from e

    def _sweep(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        profile_ref = self._ref(args["profile"])
        guide_ref = self._ref(args["guide"])
        sweep = self._factory().AddNewSweepExplicit(profile_ref, guide_ref)
        return self._finish(
            sweep, args.get("name"),
            f"Swept surface created: profile '{args['profile']}' along guide '{args['guide']}'.",
        )

    def _extrude(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        factory = self._factory()
        profile_ref = self._ref(args["profile"])
        dx, dy, dz = args["direction"]
        limit1 = args["limit1"]
        limit2 = args.get("limit2", 0)

        direction = factory.AddNewDirectionByCoord(dx, dy, dz)
        extrude = factory.AddNewExtrude(profile_ref, limit1, limit2, direction)
        return self._finish(
            extrude, args.get("name"),
            f"Extruded surface created: {limit1} mm along [{dx}, {dy}, {dz}].",
        )

    def _revolve(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        profile_ref = self._ref(args["profile"])
        axis_ref = self._ref(args["axis"])
        angle1 = args.get("angle1", 360)
        angle2 = args.get("angle2", 0)
        revol = self._factory().AddNewRevol(profile_ref, angle1, angle2, axis_ref)
        return self._finish(
            revol, args.get("name"),
            f"Revolution surface created: {angle1}° around '{args['axis']}'.",
        )

    def _fill(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        boundaries = args["boundaries"]
        fill = self._factory().AddNewFill()
        for boundary_name in boundaries:
            fill.AddBound(self._ref(boundary_name))
        return self._finish(
            fill, args.get("name"),
            f"Fill surface created from {len(boundaries)} boundary curve(s).",
        )

    def _blend(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        blend = self._factory().AddNewBlend()
        blend.SetCurve(1, self._ref(args["curve1"]))
        blend.SetCurve(2, self._ref(args["curve2"]))
        return self._finish(
            blend, args.get("name"),
            f"Blend surface created between '{args['curve1']}' and '{args['curve2']}'.",
        )

    def _offset_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        surface_ref = self._ref(args["surface"])
        offset = args["offset"]
        reverse = args.get("reverse", False)
        # AddNewOffset(surface, value, orientation, repetition)
        offset_surf = self._factory().AddNewOffset(surface_ref, offset, reverse, 0)
        return self._finish(
            offset_surf, args.get("name"),
            f"Offset surface created: {offset} mm from '{args['surface']}'.",
        )

    # ────────────────────────────────────────────────────────────
    # Operations
    # ────────────────────────────────────────────────────────────

    def _join(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elements = args["elements"]
        refs = [self._ref(name) for name in elements]

        join = self._factory().AddNewJoin(refs[0], refs[1])
        for ref in refs[2:]:
            join.AddElement(ref)

        return self._finish(join, args.get("name"), f"Join created from {len(elements)} elements.")

    def _split(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        cutter_ref = self._ref(args["cutter"])
        orientation = -1 if args.get("reverse", False) else 1
        split = self._factory().AddNewHybridSplit(elem_ref, cutter_ref, orientation)
        return self._finish(
            split, args.get("name"),
            f"Split of '{args['element']}' by '{args['cutter']}' created.",
        )

    def _trim(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._ref(args["element1"])
        ref2 = self._ref(args["element2"])
        orient1 = -1 if args.get("reverse1", False) else 1
        orient2 = -1 if args.get("reverse2", False) else 1
        trim = self._factory().AddNewHybridTrim(ref1, orient1, ref2, orient2)
        return self._finish(
            trim, args.get("name"),
            f"Trim of '{args['element1']}' with '{args['element2']}' created.",
        )

    def _symmetry(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        plane_ref = self._ref(args["plane"])
        symmetry = self._factory().AddNewSymmetry(elem_ref, plane_ref)
        return self._finish(
            symmetry, args.get("name"),
            f"Symmetry of '{args['element']}' about '{args['plane']}' created.",
        )

    # ────────────────────────────────────────────────────────────
    # Surface → solid bridges (Part Design features on GSD surfaces)
    # ────────────────────────────────────────────────────────────

    def _thick_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        surface_ref = self._ref(args["surface"])
        thickness1 = args["thickness1"]
        thickness2 = args.get("thickness2", 0)

        part.InWorkObject = body
        # AddNewThickSurface(surface, isymmetric, top offset, bottom offset)
        thick = part.ShapeFactory.AddNewThickSurface(surface_ref, 0, thickness1, thickness2)
        self._safe_update(thick)
        self.conn.refresh_display()
        return (
            f"ThickSurface solid created from '{args['surface']}' "
            f"({thickness1}/{thickness2} mm). Feature: '{thick.Name}'"
        )

    def _close_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        surface_ref = self._ref(args["surface"])
        part.InWorkObject = body
        close = part.ShapeFactory.AddNewCloseSurface(surface_ref)
        self._safe_update(close)
        self.conn.refresh_display()
        return f"CloseSurface solid created from '{args['surface']}'. Feature: '{close.Name}'"
