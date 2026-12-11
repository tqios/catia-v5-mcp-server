"""Measurement and analysis tools for CATIA V5.

Distance, angle, inertia, bounding box, and part property queries.
"""

from __future__ import annotations

import json
import re
from typing import Any

from catia_mcp.connection import CATIAConnection

# CATIA V5's SPAWorkbench Measurable API returns every value in MKS units
# (meters, m2, m3, kg.m2) regardless of the document's display units.
# Feature creation APIs, by contrast, take millimeters. All measurement
# results are therefore converted to mm-based units here, at the server
# boundary, so agents always see consistent mm/mm2/mm3 values.
_M_TO_MM = 1000.0
_M2_TO_MM2 = 1e6
_M3_TO_MM3 = 1e9


def _bound_measurable(measurable: Any) -> Any:
    """Re-dispatch a late-bound SPA Measurable.

    On V5-6R2020 (B30), Measurable scalars obtained through pywin32
    late-bound dynamic dispatch (Volume, Area) read 0; re-wrapping the
    object with ``win32com.client.Dispatch`` binds its type information and
    yields real values (field-verified against exact primitive volumes,
    e.g. a sphere at 4/3*pi*R^3). The re-wrap is a no-op where the dispatch
    already carries type info (e.g. V5R20 environments).
    """
    try:
        import win32com.client

        return win32com.client.Dispatch(measurable)
    except Exception:
        return measurable


def read_measurable_array(app: Any, measurable: Any, method: str, count: int) -> list[float]:
    """Run `measurable.<method> a` inside CATIA via SystemService.Evaluate and
    return the filled array (field-proven on V5R20 for GetCOG/GetPlane).

    Coordinates returned this way (GetCOG, GetPoint, GetPlane) are observed in
    the document's length unit (mm), unlike Area/Volume which are MKS.
    """
    code = (
        "Public Function catia_mcp_out(measurable)\n"
        f"    Dim a({count - 1})\n"
        f"    measurable.{method} a\n"
        "    catia_mcp_out = a\n"
        "End Function\n"
    )
    result = app.SystemService.Evaluate(code, 0, "catia_mcp_out", [measurable])
    values = [float(v) for v in result]
    if len(values) != count:
        raise RuntimeError(
            f"{method} returned {len(values)} values, expected {count}"
        )
    return values


class MeasurementTools:
    """Tools for measurement and analysis in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_measure_distance",
                "description": (
                    "Measure the minimum distance between two geometry elements. "
                    "Returns distance in mm. Elements resolve by tree name "
                    "(features, sketches, e.g. 'Pad.1', 'Sketch.2') or by "
                    "indexed topology ('Face.N' / 'Edge.N' as enumerated by "
                    "catia_list_faces / catia_list_edges on the final solid)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element1": {
                            "type": "string",
                            "description": "Name of first element (feature, face, edge, point)",
                        },
                        "element2": {
                            "type": "string",
                            "description": "Name of second element",
                        },
                    },
                    "required": ["element1", "element2"],
                },
            },
            {
                "name": "catia_get_inertia",
                "description": (
                    "Get inertia properties of a body (the active one unless body_name is given): volume (mm3 and cm3), "
                    "surface area (mm2 and cm2), center of gravity (mm), mass in kg "
                    "(if a density is passed), inertia matrix (kg.m2, from the material "
                    "density defined in CATIA). All values are converted server-side "
                    "from CATIA's internal MKS measurement units."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "density": {
                            "type": "number",
                            "description": "Material density in kg/m3 (optional, for mass calculation)",
                        },
                        "body_name": {
                            "type": "string",
                            "description": "Body to measure (default: the active body). Parts with several bodies often keep the solid outside the main body.",
                        },
                    },
                },
            },
            {
                "name": "catia_get_bounding_box",
                "description": (
                    "Get the bounding box of a body (the active one unless body_name is given) "
                    "from a vertex sweep of the final shape plus the exact extent of its "
                    "circular edges, in mm. Exact for planar faces and circular rims; "
                    "free-form faces may extend beyond the reported bounds (stated in the result)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "body_name": {
                            "type": "string",
                            "description": "Body to measure (default: the active body)",
                        },
                    },
                },
            },
            {
                "name": "catia_get_parameters",
                "description": (
                    "List user-defined and computed parameters of the active part: dimensions, "
                    "formulas, design tables. A real part can have thousands, so at most 'limit' "
                    "(default 200) are returned. When there are more, the answer is an object with "
                    "total, shown, next_offset and a 'parameters' list; narrow it with 'filter' or "
                    "page with 'offset'. With fewer, the answer is a plain list."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "filter": {
                            "type": "string",
                            "description": "Optional name filter (partial match, case-insensitive)",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Most parameters to return (default 200)",
                            "default": 200,
                        },
                        "offset": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Skip this many matching parameters (for paging)",
                            "default": 0,
                        },
                    },
                },
            },
            {
                "name": "catia_set_parameter",
                "description": (
                    "Set the value of a named parameter in the active part. "
                    "Useful for parametric design modifications."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Full parameter name (e.g., 'Part1\\\\Pad.1\\\\FirstLimit\\\\Length')",
                        },
                        "value": {
                            "type": "number",
                            "description": "New value for the parameter",
                        },
                    },
                    "required": ["name", "value"],
                },
            },
            {
                "name": "catia_update_part",
                "description": "Force update/rebuild of the active part. Recalculates all features.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_measure_distance":
                return self._measure_distance(arguments["element1"], arguments["element2"])
            case "catia_get_inertia":
                return self._get_inertia(arguments.get("density"), arguments.get("body_name"))
            case "catia_get_bounding_box":
                return self._get_bounding_box(arguments.get("body_name"))
            case "catia_get_parameters":
                return self._get_parameters(
                    arguments.get("filter"), arguments.get("limit", 200), arguments.get("offset", 0)
                )
            case "catia_set_parameter":
                return self._set_parameter(arguments["name"], arguments["value"])
            case "catia_update_part":
                return self._update_part()
            case _:
                raise ValueError(f"Unknown measurement tool: {tool_name}")

    def _evaluate_floats(self, script: str, func: str, params: list) -> list[float]:
        """Run a VBScript function inside CATIA and return its array as floats.

        In/out CATSafeArrayVariant parameters (GetCOG, GetPoint, GetPlane,
        GetInertiaMatrix) do not marshal through late-bound IDispatch: the
        Python list is passed by value and silently left untouched. The
        R20-documented route (also used by pycatia, field-proven on V5R20)
        is SystemService.Evaluate running a VBScript function that declares
        the array locally and returns it.
        """
        raw = self.conn.app.SystemService.Evaluate(script, 0, func, params)
        return [float(v) for v in raw]

    def _read_measurable_array(self, measurable: Any, method: str, count: int) -> list[float]:
        """Call an array-filling Measurable method inside CATIA and return it."""
        return read_measurable_array(self.conn.app, measurable, method, count)

    _VBS_INERTIA = (
        "Public Function catia_mcp_inertia(oBody)\n"
        "    Dim oSPA, oInertia, i\n"
        "    Dim m(8)\n"
        "    Dim a(9)\n"
        "    Set oSPA = CATIA.ActiveDocument.GetWorkbench(\"SPAWorkbench\")\n"
        "    Set oInertia = oSPA.Inertias.Add(oBody)\n"
        "    oInertia.GetInertiaMatrix m\n"
        "    a(0) = oInertia.Mass\n"
        "    For i = 0 To 8\n"
        "        a(i + 1) = m(i)\n"
        "    Next\n"
        "    catia_mcp_inertia = a\n"
        "End Function\n"
    )

    def _spa_workbench(self) -> Any:
        """Get the SPAWorkbench measurement workbench.

        GetWorkbench is documented on Document, not Application, so try the
        active document first and keep the application call as a fallback
        for environments where it happens to resolve there.
        """
        doc = self.conn.active_document
        try:
            return doc.GetWorkbench("SPAWorkbench")
        except AttributeError:
            return self.conn.app.GetWorkbench("SPAWorkbench")

    def _resolve_reference(self, part: Any, name: str) -> Any:
        """Resolve an element name to a CATIA Reference.

        Tree-named objects (Pad.1, Sketch.2) resolve through a Name= search.
        Topology uses the indexed form Face.N / Edge.N over the body's final
        shape, matching the indices listed by catia_list_faces and
        catia_list_edges. Topology references come from the selection's
        Reference property: CreateReferenceFromObject rejects HSO-resolved
        topology cells (field-verified E_INVALIDARG on V5R20).
        """
        sel = self.conn.hso
        topo = re.match(r"^(Face|Edge)\.(\d+)$", name)
        try:
            if topo:
                from catia_mcp import topology

                kind, idx = topo.group(1), int(topo.group(2))
                body = self.conn.get_active_part_body()
                _, refs = topology.enumerate_refs(sel, body, kind, [idx])
                return refs[0]

            sel.Clear()
            sel.Search(f"Name={name},all")
            if sel.Count == 0:
                raise RuntimeError(
                    f"Element '{name}' not found by tree name. Use feature "
                    "or sketch names (e.g. 'Pad.1'), or the indexed topology "
                    "form Face.N / Edge.N from catia_list_faces / "
                    "catia_list_edges."
                )
            obj = sel.Item(1).Value
            return part.CreateReferenceFromObject(obj)
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

    def _measure_distance(self, elem1_name: str, elem2_name: str) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        spa = self._spa_workbench()

        ref1 = self._resolve_reference(part, elem1_name)
        ref2 = self._resolve_reference(part, elem2_name)

        # Area/Volume are MKS, but GetMinimumDistance is already in the document's
        # length unit: on V5-6R2024 (B34 SP4) two faces 60 mm apart read 60.0, so the
        # old "assume MKS and multiply by 1000" reported 60000 mm.
        measurable = _bound_measurable(spa.GetMeasurable(ref1))
        distance = measurable.GetMinimumDistance(ref2)

        return f"Minimum distance between '{elem1_name}' and '{elem2_name}': {distance:.4f} mm"

    def _get_inertia(self, density: float | None = None, body_name: str | None = None) -> str:
        self.conn.ensure_connected()
        spa = self._spa_workbench()
        part = self.conn.get_active_part()
        body = self.conn.get_body(body_name)
        if body.Shapes.Count == 0:
            raise RuntimeError(self.conn.empty_body_message(body) + ": nothing to measure.")
        ref = part.CreateReferenceFromObject(body)

        measurable = _bound_measurable(spa.GetMeasurable(ref))

        result: dict[str, Any] = {}
        volume_m3: float | None = None

        try:
            volume_m3 = measurable.Volume  # m3
            result["volume_mm3"] = round(volume_m3 * _M3_TO_MM3, 4)
            result["volume_cm3"] = round(volume_m3 * 1e6, 4)
        except Exception:
            pass

        try:
            area_m2 = measurable.Area  # m2
            result["area_mm2"] = round(area_m2 * _M2_TO_MM2, 4)
            result["area_cm2"] = round(area_m2 * 1e4, 4)
        except Exception:
            pass

        try:
            # GetCOG coordinates come back in the document's length unit
            # (mm), not MKS: field-observed on V5R20 for GetPlane/GetCOG.
            cog = self._read_measurable_array(measurable, "GetCOG", 3)
            result["center_of_gravity_mm"] = {
                "x": round(cog[0], 4),
                "y": round(cog[1], 4),
                "z": round(cog[2], 4),
            }
        except Exception as e:
            result["center_of_gravity_mm"] = f"unavailable: {e}"

        if density and volume_m3 is not None:
            mass_kg = density * volume_m3
            result["mass_kg"] = round(mass_kg, 6)
            result["mass_g"] = round(mass_kg * 1000, 3)
            result["density_kg_m3"] = density

        try:
            # Inertia data lives on the SPAWorkbench Inertia object, not on
            # Measurable (Measurable.GetInertia does not exist in V5).
            vals = self._evaluate_floats(self._VBS_INERTIA, "catia_mcp_inertia", [body])
            result["mass_from_material_kg"] = round(vals[0], 6)
            inertia = vals[1:10]
            result["inertia_matrix_kg_m2"] = [
                [round(inertia[0], 4), round(inertia[1], 4), round(inertia[2], 4)],
                [round(inertia[3], 4), round(inertia[4], 4), round(inertia[5], 4)],
                [round(inertia[6], 4), round(inertia[7], 4), round(inertia[8], 4)],
            ]
        except Exception as e:
            result["inertia_matrix_kg_m2"] = f"unavailable: {e}"

        return json.dumps(result, indent=2)

    def _get_bounding_box(self, body_name: str | None = None) -> str:
        # Measurable has no bounding-box method in any V5 release, so the
        # box is computed from the final shape's vertices (exact for
        # planar-faced solids; curved faces can extend past their vertices,
        # which the output states explicitly).
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_body(body_name)
        if body.Shapes.Count == 0:
            raise RuntimeError(self.conn.empty_body_message(body) + ": no bounding box.")
        from catia_mcp import topology

        # The vertices of the whole body, not of its last feature: after a hole or a fillet
        # the last feature alone would give a box around that feature only.
        count, refs = topology.enumerate_refs(self.conn.hso, body, "Vertex", limit=200)
        truncated = count > 200  # the sweep is capped at 200; stated in the output below

        spa = self._spa_workbench()
        xs, ys, zs = [], [], []
        for ref in refs:
            # Vertex coordinates in the document's length unit (mm).
            pt = self._read_measurable_array(spa.GetMeasurable(ref), "GetPoint", 3)
            xs.append(pt[0])
            ys.append(pt[1])
            zs.append(pt[2])

        # Round shapes: the rim of a boss or a hole is a circle, which has no vertex, so a vertex
        # sweep alone misses it (a 5 mm boss on a box left the height at 30). Circles contribute
        # their exact extent; other curved edges their start, middle and end points.
        curved = 0
        edge_count, edge_refs = topology.enumerate_refs(self.conn.hso, body, "Edge", limit=300)
        for edge_ref in edge_refs:
            try:
                points = topology.edge_extent_points(self.conn.app, spa, edge_ref)
            except Exception:  # noqa: BLE001 -- an edge that cannot be read adds nothing
                continue
            curved += bool(points)
            for point in points:
                xs.append(point[0])
                ys.append(point[1])
                zs.append(point[2])
        if not xs:
            raise RuntimeError(
                "UNSUPPORTED_CAPABILITY: the final shape exposes no vertices or circular "
                "edges (fully free-form solid); a bounding box cannot be derived through the "
                "V5 automation API."
            )
        edges_truncated = edge_count > 300

        result = {
            "min": {"x": round(min(xs), 4), "y": round(min(ys), 4), "z": round(min(zs), 4)},
            "max": {"x": round(max(xs), 4), "y": round(max(ys), 4), "z": round(max(zs), 4)},
            "dimensions": {
                "length_x": round(max(xs) - min(xs), 4),
                "length_y": round(max(ys) - min(ys), 4),
                "length_z": round(max(zs) - min(zs), 4),
            },
            "method": (
                f"sweep over {len(refs)} vertices and {curved} curved edge(s) of the final shape "
                "(circles and arcs add their exact extent, other curves 3 points); "
                "exact for planar faces and circular rims, free-form faces and curves may extend "
                "beyond these bounds"
                + (" (vertex count capped at 200)" if truncated else "")
                + (" (edge count capped at 300)" if edges_truncated else "")
            ),
        }
        return json.dumps(result, indent=2)

    def _get_parameters(self, name_filter: str | None = None, limit: int = 200, offset: int = 0) -> str:
        """Parameters matching the filter, one window of at most ``limit`` at a time.

        A real multi-body part has thousands (4403 in a body-panel flange part: a 934 KB answer and
        12 s), far more than an agent can use. The names are matched first (cheap); values and
        comments are read only for the window that is returned.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters
        if limit < 1 or offset < 0:
            raise ValueError("limit must be at least 1 and offset cannot be negative.")

        needle = name_filter.lower() if name_filter else None
        matching: list[tuple[int, str]] = []
        for i in range(1, params.Count + 1):
            name = str(params.Item(i).Name)
            if needle and needle not in name.lower():
                continue
            matching.append((i, name))

        if not matching:
            return "No parameters found" + (f" matching '{name_filter}'" if name_filter else "")

        window = matching[offset:offset + limit]
        result = []
        for i, name in window:
            param = params.Item(i)
            info: dict[str, Any] = {"name": name}
            try:
                info["value"] = param.Value
            except Exception:
                info["value"] = "N/A"
            try:
                info["comment"] = param.Comment
            except Exception:
                pass
            result.append(info)

        if len(matching) <= limit and offset == 0:
            return json.dumps(result, indent=2, ensure_ascii=False)  # the whole answer: a plain list
        if not result:
            return f"offset {offset} is past the end: {len(matching)} parameters match."
        return json.dumps(
            {
                "total": len(matching),
                "shown": len(result),
                "offset": offset,
                "next_offset": offset + len(result) if offset + len(result) < len(matching) else None,
                "note": "Showing a window. Narrow it with 'filter' (part of a name) or page with 'offset'.",
                "parameters": result,
            },
            indent=2, ensure_ascii=False,
        )

    def _set_parameter(self, name: str, value: float) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters

        param = params.Item(name)
        old_value = param.Value
        param.Value = value
        part.Update()

        self.conn.refresh_display()
        return f"Parameter '{name}' changed: {old_value} -> {value}"

    def _update_part(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        part.Update()
        self.conn.refresh_display()
        return "Part updated successfully"
