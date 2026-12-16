"""Live smoke test for the CATIA V5 MCP server (any release, written for B34).

Requires Windows with CATIA V5 installed and licensed. Drives a running CATIA
(or launches one) through the same path the MCP server uses for every request
(`CATIAMCPServer._execute_tool`: router lookup, JSON-schema validation,
connection check, tool call), so it exercises what a real client would hit.

Everything runs in documents this script creates. It refuses to start while
other documents are open (use --allow-open-docs to override). It never closes
anything unless you pass --close-created, and then only the documents it
created. Generated files go to --out (default: ./smoke_out), never next to
user data.

Each step ends in PASS, FAIL or SKIP (a step whose prerequisite failed).
Geometry steps compare CATIA's measured volume against a closed-form value, so
"the call returned OK" is never taken as proof that the model changed.

Usage (from the repo root, with the project's Python):
    python scripts/live_smoke_test.py
    python scripts/live_smoke_test.py --with-gsd --with-drawing

Writes <out>/smoke_report.json and exits non-zero if any step failed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import traceback
from typing import Any, Callable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from catia_mcp.server import CATIAMCPServer  # noqa: E402

PASS, FAIL, SKIP, KNOWN = "PASS", "FAIL", "SKIP", "KNOWN"
REL_TOL = 0.005  # 0.5 % on volumes


class ToolError(Exception):
    """A tool call returned isError."""


class Runner:
    def __init__(self, out_dir: str) -> None:
        self.out_dir = out_dir
        self.server = CATIAMCPServer(read_only=False)
        self.records: list[dict[str, Any]] = []
        self.status: dict[str, str] = {}
        self.environment: dict[str, Any] = {}

    # -- tool access -------------------------------------------------------
    def call(self, tool: str, **arguments: Any) -> str:
        """Run one tool exactly as the server would; return its text.

        The first parameter is called `tool` so tool arguments named `name`
        (catia_set_parameter) can be passed through unchanged.
        """
        result = self.server._execute_tool(tool, arguments)
        text = "".join(getattr(part, "text", "") for part in (result.content or []))
        if result.isError:
            data = result.structuredContent or {}
            raise ToolError(f"{tool}: [{data.get('code', 'ERROR')}] {data.get('message', text)}"[:400])
        return text

    # -- step bookkeeping --------------------------------------------------
    def step(
        self, label: str, fn: Callable[[], Any], needs: tuple[str, ...] = (), known: str | None = None
    ) -> bool:
        """Run one step. `known` names an understood-but-unfixed problem: a failure then counts
        as KNOWN (listed, not an error); a pass is reported as a plain PASS so a fix shows up."""
        blocked = [n for n in needs if self.status.get(n) != PASS]
        if blocked:
            self._record(label, SKIP, f"needs {', '.join(blocked)}", 0.0)
            return False
        started = time.perf_counter()
        try:
            detail = fn()
            self._record(label, PASS, "" if detail is None else str(detail), time.perf_counter() - started)
            return True
        except Exception as error:  # noqa: BLE001 -- a smoke test records every failure
            kind = type(error).__name__
            if known:
                self._record(label, KNOWN, f"{kind}: {error} [known issue: {known}]", time.perf_counter() - started)
            else:
                self._record(label, FAIL, f"{kind}: {error}", time.perf_counter() - started)
            return False

    def _record(self, label: str, status: str, detail: str, seconds: float) -> None:
        self.status[label] = status
        self.records.append(
            {"step": label, "status": status, "seconds": round(seconds, 2), "detail": detail[:600]}
        )
        print(f"  {status:<4}  {label}" + (f"  -- {detail[:140]}" if status != PASS and detail else ""))


# -- parsing helpers ---------------------------------------------------------
def _search(obj: Any, needles: tuple[str, ...]) -> float | None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if all(n in str(key).lower() for n in needles) and isinstance(value, (int, float)):
                return float(value)
        for value in obj.values():
            found = _search(value, needles)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _search(value, needles)
            if found is not None:
                return found
    return None


def number(text: str, *needles: str) -> float | None:
    """First number whose JSON key (or text label) contains every needle."""
    needles = tuple(n.lower() for n in needles)
    try:
        found = _search(json.loads(text), needles)
        if found is not None:
            return found
    except ValueError:
        pass
    pattern = r"(?i)" + r".*?".join(re.escape(n) for n in needles)
    match = re.search(pattern + r"[^0-9\-+]*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", text)
    return float(match.group(1)) if match else None


def volume_mm3(run: Runner) -> float:
    text = run.call("catia_get_inertia")
    value = number(text, "volume", "mm3")
    if value is None:
        raise AssertionError(f"volume (mm3) not found in: {text[:300]}")
    return value


def close_to(actual: float, expected: float, label: str, rel: float = REL_TOL) -> str:
    if not math.isclose(actual, expected, rel_tol=rel):
        raise AssertionError(f"{label}: measured {actual:.2f}, expected {expected:.2f} (+-{rel:.1%})")
    return f"{label}: {actual:.2f} mm3 (expected {expected:.2f})"


def refused(run: "Runner", code: str, tool: str, **arguments: Any) -> str:
    """The call must fail with this error code (and not hang on a CATIA dialog)."""
    try:
        run.call(tool, **arguments)
    except ToolError as error:
        if f"[{code}]" not in str(error):
            raise AssertionError(f"expected {code}, got: {error}") from error
        return f"refused with {code}"
    raise AssertionError(f"{tool} should have been refused with {code} but succeeded")


def one_of(actual: float, candidates: list[float], label: str, rel: float = REL_TOL) -> str:
    """Pass if the measured value matches any candidate (outcome depends on which face CATIA names first)."""
    for index, expected in enumerate(candidates):
        if math.isclose(actual, expected, rel_tol=rel):
            return f"{label}: {actual:.2f} mm3 (matches candidate {index + 1}: {expected:.2f})"
    raise AssertionError(f"{label}: measured {actual:.2f}, expected one of {[round(c, 2) for c in candidates]}")


def parameter_value(run: "Runner", name_filter: str, suffix: str) -> float:
    for entry in json.loads(run.call("catia_get_parameters", filter=name_filter)):
        if entry["name"].endswith(suffix):
            return float(entry["value"])
    raise AssertionError(f"no parameter ending in {suffix!r} among those matching {name_filter!r}")


def file_made(path: str) -> str:
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise AssertionError(f"file missing or empty: {path}")
    return f"{os.path.basename(path)} ({os.path.getsize(path)} bytes)"


# -- the test ------------------------------------------------------------------
def run_suite(run: Runner, args: argparse.Namespace) -> None:
    out = run.out_dir
    # A unique tag per run: a file left open in CATIA by an earlier run can
    # never be the target of this run's SaveAs.
    tag = time.strftime("%H%M%S")
    part_a = os.path.join(out, f"Smoke_{tag}_A.CATPart")
    state: dict[str, Any] = {}

    print("\n[environment]")
    run.step("connect", lambda: run.call("catia_connect"))

    def diagnose(tag: str) -> str:
        text = run.call("catia_diagnose")
        try:
            run.environment[tag] = json.loads(text)
        except ValueError:
            run.environment[tag] = {"raw": text[:2000]}
        info = run.environment[tag].get("catia", {})
        return f"release {info.get('release')} SP{info.get('service_pack')}"

    run.step("diagnose (application)", lambda: diagnose("application"), needs=("connect",))

    print("\n[part: sketch + pad + measurement]")
    run.step("new_part", lambda: run.call("catia_new_part"), needs=("connect",))
    run.step("diagnose (factories)", lambda: diagnose("factories"), needs=("new_part",))
    run.step("create_sketch xy", lambda: run.call("catia_create_sketch", plane="xy"), needs=("new_part",))
    run.step(
        "centered_rectangle 100x60",
        lambda: run.call("catia_sketch_centered_rectangle", cx=0, cy=0, width=100, height=60),
        needs=("create_sketch xy",),
    )
    run.step("sketch_get_geometry", lambda: run.call("catia_sketch_get_geometry")[:100], needs=("create_sketch xy",))
    run.step("close_sketch", lambda: run.call("catia_close_sketch"), needs=("create_sketch xy",))
    run.step("pad 40", lambda: run.call("catia_pad", height=40), needs=("close_sketch",))
    run.step(
        "volume after pad (240000)",
        lambda: close_to(state.setdefault("v_pad", volume_mm3(run)), 240000.0, "pad volume"),
        needs=("pad 40",),
    )
    run.step("bounding_box", lambda: run.call("catia_get_bounding_box")[:160], needs=("pad 40",))
    run.step("list_features", lambda: run.call("catia_list_features")[:120], needs=("pad 40",))

    def list_topology() -> str:
        edges = run.call("catia_list_edges")
        faces = run.call("catia_list_faces")
        edge = re.search(r"Edge\.\d+", edges)
        face_ids = re.findall(r"Face\.\d+", faces)
        if not edge or len(face_ids) < 2:
            raise AssertionError(f"edge/face names not found: {edges[:120]} | {faces[:120]}")
        state["edge"], state["faces"] = edge.group(0), face_ids[:2]
        state["n_faces"] = len(face_ids)
        return f"{len(face_ids)} faces, first edge {state['edge']}"

    # Right after the pad: a plain box has 6 faces, so an empty answer here is
    # a topology-enumeration problem, not a modelling one.
    run.step("list_edges + list_faces (box)", list_topology, needs=("pad 40",))
    run.step(
        "box has 6 faces",
        lambda: "6 faces" if state.get("n_faces") == 6 else (_ for _ in ()).throw(
            AssertionError(f"box lists {state.get('n_faces')} faces, expected 6")),
        needs=("list_edges + list_faces (box)",),
    )
    # Topology names are scoped to the LAST FEATURE (observed on B34: after a
    # hole only its 2 faces are listed), so measure while the pad is last.
    run.step(
        "measure_distance (two box faces)",
        lambda: run.call("catia_measure_distance", element1=state["faces"][0], element2=state["faces"][1])[:140],
        needs=("list_edges + list_faces (box)",),
    )

    print("\n[parameters]")

    def find_pad_length() -> str:
        # Parse the JSON: its text form escapes backslashes, so a regex over
        # the raw text would hand set_parameter a doubled-backslash name.
        params = json.loads(run.call("catia_get_parameters", filter="Pad.1"))
        names = [p["name"] for p in params if "FirstLimit" in p["name"] and p["name"].endswith("Length")]
        if not names:
            raise AssertionError(f"no Pad.1 FirstLimit length parameter in: {params}")
        state["pad_param"] = names[0]
        return state["pad_param"]

    run.step("get_parameters (find pad length)", find_pad_length, needs=("pad 40",))

    def edit_pad_length() -> str:
        run.call("catia_set_parameter", name=state["pad_param"], value=50)
        run.call("catia_update_part")
        return close_to(volume_mm3(run), 300000.0, "volume at 50 mm")

    run.step("set_parameter 50 + update", edit_pad_length, needs=("get_parameters (find pad length)",))

    def restore_pad_length() -> str:
        run.call("catia_set_parameter", name=state["pad_param"], value=40)
        run.call("catia_update_part")
        return close_to(volume_mm3(run), 240000.0, "volume back at 40 mm")

    run.step("set_parameter 40 + update", restore_pad_length, needs=("set_parameter 50 + update",))

    print("\n[features: pocket, pattern, hole, fillet]")
    run.step("create_sketch (pocket)", lambda: run.call("catia_create_sketch", plane="xy"), needs=("pad 40",))
    run.step("circle r10 at (20,10)", lambda: run.call("catia_sketch_circle", cx=20, cy=10, radius=10), needs=("create_sketch (pocket)",))
    run.step("close_sketch (pocket)", lambda: run.call("catia_close_sketch"), needs=("create_sketch (pocket)",))
    run.step("pocket 10", lambda: run.call("catia_pocket", depth=10), needs=("close_sketch (pocket)", "pad 40"))
    area = math.pi * 10**2
    run.step(
        "volume after pocket",
        lambda: close_to(state.setdefault("v_pocket", volume_mm3(run)), 240000.0 - area * 10, "pocket volume"),
        needs=("pocket 10",),
    )
    run.step("circ_pattern x4", lambda: run.call("catia_circ_pattern", count=4, axis="z"), needs=("pocket 10",))
    run.step(
        "volume after pattern",
        lambda: close_to(state.setdefault("v_pattern", volume_mm3(run)), 240000.0 - 4 * area * 10, "pattern volume"),
        needs=("circ_pattern x4",),
    )
    # The hole is sketched on the XY plane, which is the box's bottom face
    # (material above it). CATIA drills opposite to the sketch normal, so the
    # default direction points out of the solid and removes nothing; the tool
    # must notice that and flip. Depth is exact because the sketch plane is
    # the entry face.
    run.step("create_sketch (hole, xy)", lambda: run.call("catia_create_sketch", plane="xy"), needs=("pad 40",))
    run.step("sketch_point (-40,0)", lambda: run.call("catia_sketch_point", x=-40, y=0), needs=("create_sketch (hole, xy)",))
    run.step("close_sketch (hole)", lambda: run.call("catia_close_sketch"), needs=("create_sketch (hole, xy)",))

    def hole() -> str:
        before = state.get("v_pattern") or state.get("v_pocket") or volume_mm3(run)
        state["v_before_hole"] = before
        message = run.call("catia_hole", diameter=6, depth=10)
        if "auto-flipped" not in message:
            raise AssertionError(f"expected the direction to be flipped automatically: {message[:200]}")
        return close_to(
            state.setdefault("v_hole", volume_mm3(run)),
            before - math.pi * 3**2 * 10,
            "hole volume (vs. previous measured volume)",
            rel=0.0005,  # 0.05 %: a 6x10 hole is only 0.12 % of the part, so 1 % hides a wrong depth
        )

    run.step("hole d6 depth10 (auto-flip) + volume", hole, needs=("close_sketch (hole)", "pad 40"))
    run.step("list_edges + list_faces (final)", list_topology, needs=("pad 40",))

    def fillet() -> str:
        # Edge.1 of the whole body is not necessarily convex (here it is the pocket's bottom
        # edge, where a fillet ADDS material). Take a 100 mm edge of the TOP face: the pocket
        # circles touch the bottom face's edges, which would shorten the fillet.
        candidates = json.loads(run.call("catia_list_edges", type="line", min_length_mm=99))
        top = [edge for edge in candidates if abs(edge["mid"][2] - 40.0) < 0.01]
        if not top:
            raise AssertionError(f"no 100 mm edge on the top face among {len(candidates)} candidates")
        longest = top[0]
        before = volume_mm3(run)
        run.call("catia_fillet", radius=2, edge_name=longest["name"])
        dropped = before - volume_mm3(run)
        expected = (1 - math.pi / 4) * 2**2 * longest["length_mm"]  # a convex 90 deg edge
        if abs(dropped - expected) > 0.5:
            raise AssertionError(
                f"fillet on {longest['name']} ({longest['length_mm']} mm) removed {dropped:.2f} mm3, "
                f"expected {expected:.2f}"
            )
        return f"{longest['name']}: removed {dropped:.2f} mm3 (expected {expected:.2f})"

    run.step("fillet r2 (volume must drop)", fillet, needs=("list_edges + list_faces (final)",))

    print("\n[view, export, save]")
    run.step("set_view isometric + fit_all", lambda: (run.call("catia_set_view", view="isometric"), run.call("catia_fit_all"))[1], needs=("pad 40",))
    shot = os.path.join(out, f"Smoke_{tag}_A.jpg")
    run.step("screenshot", lambda: (run.call("catia_screenshot", file_path=shot), file_made(shot))[1], needs=("pad 40",))
    step_file = os.path.join(out, f"Smoke_{tag}_A.stp")
    run.step("export STEP", lambda: (run.call("catia_export", file_path=step_file), file_made(step_file))[1], needs=("pad 40",))
    stl_file = os.path.join(out, f"Smoke_{tag}_A.stl")
    run.step("export STL", lambda: (run.call("catia_export", file_path=stl_file), file_made(stl_file))[1], needs=("pad 40",))
    run.step("save_document", lambda: (run.call("catia_save_document", file_path=part_a), file_made(part_a))[1], needs=("pad 40",))

    # Writing onto an existing file used to open CATIA's modal "overwrite?" dialog
    # and freeze the server until someone clicked. It must now fail fast, leave the
    # file alone, and only replace it on request, silently.
    print("\n[no blocking dialogs: overwrite]")

    def untouched_after_refusal(path: str, tool: str, **arguments: Any) -> str:
        before = (os.path.getmtime(path), os.path.getsize(path))
        message = refused(run, "FILE_EXISTS", tool, **arguments)
        if (os.path.getmtime(path), os.path.getsize(path)) != before:
            raise AssertionError("the file changed although the call was refused")
        return message

    def replaced_on_request(path: str, tool: str, **arguments: Any) -> str:
        before = os.path.getmtime(path)
        time.sleep(1.1)  # file systems keep coarse timestamps
        run.call(tool, overwrite=True, **arguments)
        if os.path.getmtime(path) <= before:
            raise AssertionError("overwrite=true did not replace the file")
        return "replaced without a dialog"

    run.step("export STL again: refused", lambda: untouched_after_refusal(
        stl_file, "catia_export", file_path=stl_file), needs=("export STL",))
    run.step("export STL overwrite=true", lambda: replaced_on_request(
        stl_file, "catia_export", file_path=stl_file), needs=("export STL",))
    run.step("screenshot again: refused", lambda: untouched_after_refusal(
        shot, "catia_screenshot", file_path=shot), needs=("screenshot",))
    run.step("screenshot overwrite=true", lambda: replaced_on_request(
        shot, "catia_screenshot", file_path=shot), needs=("screenshot",))
    run.step("save_document onto existing file: refused", lambda: untouched_after_refusal(
        part_a, "catia_save_document", file_path=part_a), needs=("save_document",))
    run.step("save_document overwrite=true", lambda: replaced_on_request(
        part_a, "catia_save_document", file_path=part_a), needs=("save_document",))

    print("\n[circular pattern on a clean boss part]")
    # Isolates the pattern tool from the cut-pattern case above: one boss,
    # four copies around Z. 4 x pi*5^2*10 = 3141.59 mm3.
    run.step("new_part (pattern)", lambda: (
        run.call("catia_new_part"),
        state.__setitem__("pattern_doc", run.server.connection.app.ActiveDocument.Name),
        state["pattern_doc"],
    )[-1], needs=("connect",))
    run.step("create_sketch (boss)", lambda: run.call("catia_create_sketch", plane="xy"), needs=("new_part (pattern)",))
    run.step("circle r5 at (30,0)", lambda: run.call("catia_sketch_circle", cx=30, cy=0, radius=5), needs=("create_sketch (boss)",))
    run.step("close_sketch (boss)", lambda: run.call("catia_close_sketch"), needs=("create_sketch (boss)",))
    run.step("pad 10 (boss)", lambda: run.call("catia_pad", height=10), needs=("close_sketch (boss)",))
    run.step("circ_pattern x4 (boss)", lambda: run.call("catia_circ_pattern", count=4, axis="z"), needs=("pad 10 (boss)",))
    run.step(
        "volume of 4 bosses",
        lambda: close_to(volume_mm3(run), 4 * math.pi * 5**2 * 10, "4-boss volume"),
        needs=("circ_pattern x4 (boss)",),
    )

    def centre_of_gravity() -> str:
        # Four bosses 90 degrees apart around Z through the origin balance out
        # at x = y = 0 (the seed alone sits at x = 30); this proves the
        # rotation axis, which the volume alone cannot.
        cog = json.loads(run.call("catia_get_inertia"))["center_of_gravity_mm"]
        if abs(cog["x"]) > 0.01 or abs(cog["y"]) > 0.01 or abs(cog["z"] - 5.0) > 0.01:
            raise AssertionError(f"centre of gravity {cog}, expected (0, 0, 5)")
        return f"({cog['x']:.3f}, {cog['y']:.3f}, {cog['z']:.3f})"

    run.step("rotation axis check (COG = 0,0,5)", centre_of_gravity, needs=("circ_pattern x4 (boss)",))

    # Closing a modified document used to open CATIA's modal "save changes?" dialog.
    # The boss part was created by this run and never saved, so it is safe to close.
    print("\n[no blocking dialogs: close]")

    def guard_is_boss_part() -> str:
        active = run.server.connection.app.ActiveDocument.Name
        if active != state["pattern_doc"]:
            raise AssertionError(f"active document is {active}, not the boss part {state['pattern_doc']}")
        return active

    run.step("active document is the boss part", guard_is_boss_part, needs=("new_part (pattern)",))
    run.step("close modified part: refused (UNSAVED_CHANGES)",
             lambda: refused(run, "UNSAVED_CHANGES", "catia_close_document"),
             needs=("active document is the boss part",))
    run.step("close with discard_changes=true",
             lambda: run.call("catia_close_document", discard_changes=True),
             needs=("close modified part: refused (UNSAVED_CHANGES)",))

    print("\n[assembly]")
    run.step("new_product", lambda: run.call("catia_new_product"), needs=("save_document",))
    run.step("add_component", lambda: run.call("catia_add_component", file_path=part_a), needs=("new_product",))

    def list_components() -> str:
        text = run.call("catia_list_components")
        match = re.search(r"[\w\-]+\.\d+", text)
        if not match:
            raise AssertionError(f"no component instance name in: {text[:200]}")
        state["component"] = match.group(0)
        return text[:140]

    run.step("list_components", list_components, needs=("add_component",))
    run.step(
        "fix_constraint",
        lambda: run.call("catia_fix_constraint", component_name=state["component"]),
        needs=("list_components",),
    )
    run.step("list_constraints", lambda: run.call("catia_list_constraints")[:140], needs=("fix_constraint",))

    if not args.quick:
        run_extended(run, part_a)

    if args.with_drawing:
        print("\n[drafting (experimental)]")
        def open_part_a_again() -> str:
            # Part A is still open here: CATIA's "already open, reopen?" dialog used to hang the
            # server. The tool must activate the open document instead.
            message = run.call("catia_open_document", file_path=part_a)
            if "already open" not in message:
                raise AssertionError(f"expected the open document to be activated: {message[:160]}")
            return message[:100]

        run.step("open part A (already open: activated, no dialog)", open_part_a_again, needs=("save_document",))
        run.step("new_drawing", lambda: run.call("catia_new_drawing"), needs=("open part A (already open: activated, no dialog)",))
        part_name = os.path.basename(part_a)  # several parts are open, so the view must name its part
        previous = ("new_drawing",)
        for label, fn in (
            ("drawing_add_view xy", lambda: run.call("catia_drawing_add_view", plane="xy", part_name=part_name)),
            ("drawing_projection_view right", lambda: run.call("catia_drawing_projection_view", direction="right")),
            ("drawing_detail_view", lambda: run.call("catia_drawing_detail_view", center_x=0, center_y=0, radius=10)),
            ("drawing_add_text", lambda: run.call("catia_drawing_add_text", text="B34 smoke", x=50, y=50)),
            ("drawing_add_table 2x2", lambda: run.call("catia_drawing_add_table", x=20, y=20, rows=2, columns=2)),
            ("drawing_list_dimensions", lambda: run.call("catia_drawing_list_dimensions")[:100]),
        ):
            run.step(label, fn, needs=previous)
            previous = (label,)

    if args.with_gsd:
        print("\n[GSD (existing scripts/gsd_smoke_test.py)]")

        def gsd() -> str:
            sys.path.insert(0, os.path.join(ROOT, "scripts"))
            import gsd_smoke_test

            code = gsd_smoke_test.main()
            if code != 0:
                failed = [r for r in gsd_smoke_test.results if r[0] == "FAIL"]
                raise AssertionError(f"{len(failed)} GSD step(s) failed: " + "; ".join(f"{r[1]}: {r[2]}" for r in failed)[:300])
            return f"{len(gsd_smoke_test.results)} GSD steps passed"

        run.step("gsd_smoke_test", gsd, needs=("connect",))


def run_extended(run: Runner, part_a: str) -> None:
    """Tools the core run does not touch. Every geometry step checks a measured volume.

    Each group builds its own part, so one failing group never invalidates another. Expected
    values are closed-form; where the outcome depends on which face or edge CATIA lists first,
    all candidate outcomes are accepted and the matching one is reported.
    """
    call = run.call
    S: dict[str, Any] = {}

    def chain(steps: list, needs: tuple[str, ...] = ()) -> None:
        previous = tuple(needs)
        for entry in steps:
            label, fn = entry[0], entry[1]
            run.step(label, fn, needs=previous, known=entry[2] if len(entry) > 2 else None)
            previous = (label,)

    def new_part(p: str):
        return (f"{p}: new_part", lambda: call("catia_new_part"))

    def profile(p: str, plane: str, draw: Callable[[], Any], tag: str = ""):
        def close() -> str:
            text = call("catia_close_sketch")
            S[f"{p}{tag}:closed"] = text
            return text[:80]

        return [
            (f"{p}: sketch {plane}{tag}", lambda: call("catia_create_sketch", plane=plane)),
            (f"{p}: draw{tag}", draw),
            (f"{p}: close_sketch{tag}", close),
        ]

    def volume_is(label: str, expected: float, rel: float = REL_TOL):
        return (label, lambda: close_to(volume_mm3(run), expected, label, rel))

    def faces_of(p: str):
        def listing() -> str:
            edges = re.findall(r"Edge\.\d+", call("catia_list_edges"))
            faces = re.findall(r"Face\.\d+", call("catia_list_faces"))
            if not edges or not faces:
                raise AssertionError("no edges or faces listed")
            S[f"{p}:edge"], S[f"{p}:faces"] = edges[0], faces
            return f"{len(faces)} faces"

        return (f"{p}: list topology", listing)

    def faces_where(**query: Any) -> list[dict]:
        return json.loads(call("catia_list_faces", **query))

    def edges_where(**query: Any) -> list[dict]:
        return json.loads(call("catia_list_edges", **query))

    def top_face(p: str):
        def pick() -> str:
            found = faces_where(normal="+z", sort_by="-z", limit=1)[0]
            if abs(found["center"][2] - 30.0) > 0.01 or abs(found["area_mm2"] - 2400.0) > 0.01:
                raise AssertionError(f"not the 60x40 top face at z=30: {found}")
            S[f"{p}:top"] = found["name"]
            return f"{found['name']} (area {found['area_mm2']}, z {found['center'][2]})"

        return (f"{p}: pick the top face by query", pick)

    def box(p: str):
        return [new_part(p)] + profile(
            p, "xy", lambda: call("catia_sketch_centered_rectangle", cx=0, cy=0, width=60, height=40)
        ) + [
            (f"{p}: pad 30", lambda: call("catia_pad", height=30)),
            volume_is(f"{p}: box volume (72000)", 72000.0),
            faces_of(p),
        ]

    # ---- sketch tools: line + arc profile, spline, constraint ------------------------------
    print("\n[extended: sketch tools]")

    def draw_half_disc() -> str:
        call("catia_sketch_line", x1=-20, y1=0, x2=20, y2=0)
        call("catia_sketch_arc", cx=0, cy=0, radius=20, start_angle=0, end_angle=180)
        # Index 1 of a sketch is its AbsoluteAxis; constrain the line by the index CATIA reports.
        geometry = json.loads(call("catia_sketch_get_geometry"))
        line = next(item["index"] for item in geometry if str(item["name"]).startswith("Line"))
        refused_index = refused(run, "COM_ERROR", "catia_sketch_constraint", type="horizontal", geometry_index_1=1)
        return f"{call('catia_sketch_constraint', type='horizontal', geometry_index_1=line)[:60]} ({refused_index} for the axis)"

    p = "sketch tools"
    chain(
        [new_part(p)]
        + profile(p, "xy", draw_half_disc)
        + [
            (f"{p}: pad 10", lambda: call("catia_pad", height=10)),
            volume_is(f"{p}: half disc volume", math.pi * 20**2 / 2 * 10),
        ]
        + profile(p, "xy", lambda: call(
            "catia_sketch_spline", points=[[30, 0], [0, 30], [-30, 0], [0, -30]], closed=True), tag=" (spline)")
        + [
            (f"{p}: pad 5 (spline)", lambda: call("catia_pad", height=5)),
            (f"{p}: spline pad adds material", lambda: (
                S.__setitem__("v_spline", volume_mm3(run)),
                None if S["v_spline"] > math.pi * 20**2 / 2 * 10 + 100 else (_ for _ in ()).throw(
                    AssertionError(f"volume {S['v_spline']:.1f} did not grow")),
                f"{S['v_spline']:.1f} mm3")[-1]),
        ]
    )

    # ---- single-feature checks on a 60x40x30 box -------------------------------------------
    print("\n[extended: chamfer, shell, thickness, draft, mirror]")
    p = "chamfer"
    chain(box(p) + [
        (f"{p}: chamfer 2 x 45", lambda: call("catia_chamfer", length=2, angle=45, edge_name=S[f"{p}:edge"])),
        (f"{p}: volume drops by 2 x edge length", lambda: one_of(
            volume_mm3(run), [72000 - 2 * length for length in (30, 40, 60)], "chamfer", rel=0.0001)),
    ])
    p = "shell"
    chain(box(p) + [
        top_face(p),
        (f"{p}: shell 2 (open the top face)", lambda: call(
            "catia_shell", thickness=2, faces_to_remove=[S[f"{p}:top"]])),
        # open top: cavity (60-4) x (40-4) x (30-2) = 56448, walls = 72000 - 56448
        volume_is(f"{p}: wall volume (15552)", 15552.0),
    ])
    p = "thickness"
    chain(box(p) + [
        top_face(p),
        (f"{p}: thickness +2 on the top face", lambda: call(
            "catia_thickness", offset=2, face_name=S[f"{p}:top"])),
        volume_is(f"{p}: volume grows by 2400 x 2", 72000.0 + 2 * 2400),
    ])
    p = "draft"
    # A draft of a degrees on a side face of width w and height h, pivoting on the bottom face,
    # changes the volume by w * h^2 / 2 * tan(a): here the 40 x 30 face at +x, 5 degrees.
    draft_change = 40 * 30**2 / 2 * math.tan(math.radians(5))

    def draft_side(direction: str | None = None):
        def run_draft() -> str:
            side = faces_where(normal="+x", sort_by="x", limit=1)[0]
            bottom = faces_where(normal="-z", sort_by="z", limit=1)[0]
            extra = {"pulling_direction": direction} if direction else {}
            return call("catia_draft", angle=5, face_name=side["name"], neutral_face=bottom["name"], **extra)[:120]

        return run_draft

    chain(box(p) + [
        (f"{p}: draft the +x face 5 deg about the bottom face", draft_side()),
        volume_is(f"{p}: part narrows away from the bottom", 72000.0 - draft_change),
    ])
    p = "draft (pull -z)"
    chain(box(p) + [
        (f"{p}: same draft, pulled along -z", draft_side("-z")),
        volume_is(f"{p}: part widens away from the bottom", 72000.0 + draft_change),
    ])
    p = "mirror"
    chain(
        [new_part(p)]
        + profile(p, "xy", lambda: call("catia_sketch_rectangle", x1=0, y1=0, x2=40, y2=20))
        + [
            (f"{p}: pad 10", lambda: call("catia_pad", height=10)),
            volume_is(f"{p}: one side (8000)", 8000.0),
            (f"{p}: mirror about xy", lambda: call("catia_mirror", plane="xy")),
            volume_is(f"{p}: both sides (16000)", 16000.0),
        ]
    )

    # ---- faces and edges of the whole body, chosen by geometry -----------------------------
    print("\n[extended: topology of the whole body]")
    p = "topology"
    hole_volume = math.pi * 3**2 * 10

    def faces_of_whole_body() -> str:
        found = faces_where()
        # 6 faces of the box + the hole's wall + the hole's bottom. Listing only the last
        # feature (the hole) used to return 2.
        if len(found) != 8:
            raise AssertionError(f"{len(found)} faces listed, expected 8: {[f['name'] for f in found]}")
        kinds = sorted(face["type"] for face in found)
        if kinds != ["plane"] * 7 + ["round"]:
            raise AssertionError(f"face types {kinds}")
        return f"8 faces: {kinds.count('plane')} planes, {kinds.count('round')} round"

    def bottom_face_has_the_hole() -> str:
        found = faces_where(normal="-z", sort_by="z", limit=1)[0]
        expected = 2400.0 - math.pi * 3**2
        if abs(found["center"][2]) > 0.01 or abs(found["area_mm2"] - expected) > 0.05:
            raise AssertionError(f"{found}")
        return f"{found['name']}: area {found['area_mm2']} (2400 - hole), outward normal {found['normal']}"

    def distance_between_side_faces() -> str:
        right = faces_where(normal="+x", sort_by="x", limit=1)[0]
        left = faces_where(normal="-x", sort_by="x", limit=1)[0]
        text = call("catia_measure_distance", element1=right["name"], element2=left["name"])
        match = re.search(r"([-\d.]+) mm", text)
        if not match or abs(float(match.group(1)) - 60.0) > 0.01:
            raise AssertionError(f"expected 60 mm between {right['name']} and {left['name']}: {text}")
        return text

    def bounding_box_of_whole_body() -> str:
        box_info = json.loads(call("catia_get_bounding_box"))["dimensions"]
        values = (box_info["length_x"], box_info["length_y"], box_info["length_z"])
        if any(abs(a - b) > 0.01 for a, b in zip(values, (60.0, 40.0, 30.0))):
            raise AssertionError(f"bounding box {values}, expected 60 x 40 x 30")
        return f"{values}"

    def chamfer_the_longest_x_edge() -> str:
        longest = edges_where(type="line", direction="x", sort_by="-length", limit=1)[0]
        if abs(longest["length_mm"] - 60.0) > 0.01:
            raise AssertionError(f"{longest}")
        before = volume_mm3(run)
        call("catia_chamfer", length=2, angle=45, edge_name=longest["name"])
        drop = before - volume_mm3(run)
        if abs(drop - 2 * 60.0) > 0.5:
            raise AssertionError(f"chamfer removed {drop:.2f} mm3, expected 120 on a 60 mm edge")
        return f"{longest['name']} ({longest['length_mm']} mm): removed {drop:.2f} mm3"

    def circle_edges_of_the_hole() -> str:
        circles = edges_where(type="circle")
        if len(circles) != 2 or any(abs(c["radius_mm"] - 3.0) > 0.01 for c in circles):
            raise AssertionError(f"{circles}")
        return "2 circles of radius 3 at z = " + ", ".join(f"{c['center'][2]:g}" for c in circles)

    chain(box(p) + [
        (f"{p}: hole at (-20,0) on the bottom", lambda: call("catia_create_sketch", plane="xy")),
        (f"{p}: hole point", lambda: call("catia_sketch_point", x=-20, y=0)),
        (f"{p}: hole sketch closed", lambda: call("catia_close_sketch")),
        (f"{p}: hole d6 x 10", lambda: call("catia_hole", diameter=6, depth=10)),
        volume_is(f"{p}: box minus hole", 72000.0 - hole_volume),
        (f"{p}: all faces of the whole body", faces_of_whole_body),
        (f"{p}: bottom face by query", bottom_face_has_the_hole),
        (f"{p}: circle edges of the hole", circle_edges_of_the_hole),
        (f"{p}: bounding box after the hole", bounding_box_of_whole_body),
        (f"{p}: distance between the +x and -x faces", distance_between_side_faces),
        (f"{p}: chamfer the longest x edge", chamfer_the_longest_x_edge),
    ])

    # ---- a feature that changes nothing must say so ------------------------------------------
    print("\n[extended: features with no effect]")
    p = "no effect"

    def says(label: str, text: str, *needles: str) -> str:
        missing = [needle for needle in needles if needle not in text]
        if missing:
            raise AssertionError(f"{label}: {text[:240]!r} lacks {missing}")
        return text[:110]

    chain(box(p) + [
        (f"{p}: a pad reports the volume it added", lambda: says(
            "pad", (lambda: (call("catia_create_sketch", plane="xy"),
                             call("catia_sketch_centered_rectangle", cx=0, cy=0, width=20, height=20),
                             call("catia_close_sketch"),
                             call("catia_pad", height=40))[-1])(),
            "Volume 72000.0 ->")),
        (f"{p}: sketch inside the solid", lambda: (
            call("catia_create_sketch", plane="xy"), call("catia_sketch_circle", cx=0, cy=0, radius=5),
            call("catia_close_sketch"))[-1]),
        (f"{p}: a pad that lies inside the solid is flagged", lambda: says(
            "inner pad", call("catia_pad", height=10), "FEATURE_NO_EFFECT")),
        (f"{p}: its volume really is unchanged", lambda: close_to(
            volume_mm3(run), 72000.0 + 20 * 20 * 10, "volume after the useless pad", rel=0.0005)),
        (f"{p}: mirroring a body that is already symmetric is flagged", lambda: says(
            "mirror", call("catia_mirror", plane="yz"), "FEATURE_NO_EFFECT")),
    ])

    # ---- sketches on a face, an offset plane and a named plane -----------------------------
    print("\n[extended: sketch supports]")
    boss = math.pi * 5**2 * 5  # r5 x 5 mm, used by the sketch-on-face group below

    def z_top() -> float:
        # Height of the highest upward-facing face. (The bounding box is a vertex sweep and a
        # round boss has no vertices, so it would still say 30 here.)
        return faces_where(normal="+z", sort_by="-z", limit=1)[0]["center"][2]

    def sketch_on(p: str, label: str, **support: Any):
        def create() -> str:
            message = call("catia_create_sketch", **support)
            if "origin [0.0, 0.0, 30.0]" not in message:
                raise AssertionError(f"expected sketch axes at z=30 in: {message}")
            return message[:90]

        return (f"{p}: {label}", create)

    p = "sketch on face"
    chain(box(p) + [
        top_face(p),
        (f"{p}: sketch on the top face", lambda: call("catia_create_sketch", face=S[f"{p}:top"])[:90]),
        (f"{p}: circle r5 at (10,5)", lambda: call("catia_sketch_circle", cx=10, cy=5, radius=5)),
        (f"{p}: close_sketch", lambda: call("catia_close_sketch")),
        (f"{p}: pad 5", lambda: call("catia_pad", height=5)),
        volume_is(f"{p}: box + boss", 72000.0 + boss),
        (f"{p}: boss stands on top (z = 35)", lambda: _expect(z_top(), 35.0, "top of the part")),
        (f"{p}: bounding box includes the round boss", lambda: _expect(
            json.loads(call("catia_get_bounding_box"))["max"]["z"], 35.0, "bounding box top")),
        (f"{p}: pick the big top face again", lambda: S.__setitem__(
            f"{p}:top2", faces_where(normal="+z", min_area_mm2=1000)[0]["name"]) or S[f"{p}:top2"]),
        (f"{p}: sketch on it", lambda: call("catia_create_sketch", face=S[f"{p}:top2"])[:90]),
        (f"{p}: hole point (-10,0)", lambda: call("catia_sketch_point", x=-10, y=0)),
        (f"{p}: close hole sketch", lambda: call("catia_close_sketch")),
        (f"{p}: hole goes into the solid unaided", lambda: (
            lambda message: message if "auto-flipped" not in message else (_ for _ in ()).throw(
                AssertionError(f"a hole on a top-face sketch should not need flipping: {message[:160]}")))(
            call("catia_hole", diameter=6, depth=10))),
        volume_is(f"{p}: minus the hole", 72000.0 + boss - math.pi * 3**2 * 10),
    ])
    p = "sketch on offset plane"
    chain(box(p) + [
        sketch_on(p, "sketch on xy offset 30", plane="xy", offset=30),
        (f"{p}: circle r5", lambda: call("catia_sketch_circle", cx=0, cy=0, radius=5)),
        (f"{p}: close_sketch", lambda: call("catia_close_sketch")),
        (f"{p}: pocket 5 into the box", lambda: call("catia_pocket", depth=5)),
        volume_is(f"{p}: minus the pocket", 72000.0 - math.pi * 5**2 * 5),
        (f"{p}: the same offset again works (plane reused)", lambda: (
            call("catia_create_sketch", plane="xy", offset=30), call("catia_close_sketch"))[-1]),
    ])
    p = "sketch on named plane"
    chain(box(p) + [
        (f"{p}: geoset", lambda: call("catia_gsd_create_geoset", name="Planes")),
        (f"{p}: plane at z=30", lambda: call("catia_gsd_plane_offset", base_plane="xy", offset=30, name="TopPl")),
        sketch_on(p, "sketch on TopPl", plane_name="TopPl"),
        (f"{p}: circle r4", lambda: call("catia_sketch_circle", cx=0, cy=0, radius=4)),
        (f"{p}: close_sketch", lambda: call("catia_close_sketch")),
        (f"{p}: pad 5 upward", lambda: call("catia_pad", height=5)),
        volume_is(f"{p}: box + boss", 72000.0 + math.pi * 4**2 * 5),
        (f"{p}: boss stands on top (z = 35)", lambda: _expect(z_top(), 35.0, "top of the part")),
    ])

    # ---- a whole profile and its extrusion in one call ---------------------------------------
    print("\n[extended: polyline and extrude_profile]")
    p = "polyline"
    chain(
        [new_part(p)]
        + profile(p, "xy", lambda: call(
            "catia_sketch_polyline", points=[[0, 0], [40, 0], [0, 30]], closed=True))
        + [
            (f"{p}: pad 10", lambda: call("catia_pad", height=10)),
            volume_is(f"{p}: triangle 40 x 30 / 2 x 10", 6000.0),
        ]
    )
    p = "extrude_profile L"
    chain([
        new_part(p),
        (f"{p}: L-shaped pad in one call", lambda: call(
            "catia_extrude_profile", length=10,
            loops=[{"shape": "polyline", "points": [[0, 0], [60, 0], [60, 20], [20, 20], [20, 50], [0, 50]]}])[:120]),
        volume_is(f"{p}: area 60*20 + 20*30 = 1800, times 10", 18000.0),
    ])
    p = "extrude_profile plate"
    chain([
        new_part(p),
        (f"{p}: plate with two holes in one call", lambda: call(
            "catia_extrude_profile", length=10, loops=[
                {"shape": "centered_rectangle", "cx": 0, "cy": 0, "width": 100, "height": 60},
                {"shape": "circle", "cx": 20, "cy": 0, "radius": 5},
                {"shape": "circle", "cx": -20, "cy": 0, "radius": 5}])[:120]),
        volume_is(f"{p}: 100 x 60 x 10 minus two r5 holes", 60000.0 - 2 * math.pi * 5**2 * 10),
    ])
    p = "extrude_profile on face"
    chain(box(p) + [
        top_face(p),
        (f"{p}: pocket a hole from the top face", lambda: call(
            "catia_extrude_profile", face=S[f"{p}:top"], mode="pocket", length=5,
            loops=[{"shape": "circle", "cx": 0, "cy": 0, "radius": 5}])[:120]),
        volume_is(f"{p}: minus the pocket", 72000.0 - math.pi * 5**2 * 5),
    ])
    p = "extrude_profile offset"
    chain(box(p) + [
        (f"{p}: pad on a plane 30 mm up", lambda: call(
            "catia_extrude_profile", plane="xy", offset=30, length=5,
            loops=[{"shape": "centered_rectangle", "width": 20, "height": 20}])[:120]),
        volume_is(f"{p}: box + 20 x 20 x 5", 72000.0 + 20 * 20 * 5),
        (f"{p}: it stands on top (z = 35)", lambda: _expect(z_top(), 35.0, "top of the part")),
        (f"{p}: bad input is refused before CATIA is touched", lambda: refused(
            run, "COM_ERROR", "catia_extrude_profile", length=5,
            loops=[{"shape": "circle", "radius": 0}])),
    ])

    # ---- geometrical sets as a real part has them: nested, with repeated names ---------------
    print("\n[extended: nested sets and repeated names]")
    p = "gsd sets"

    def listing(**query: Any) -> dict:
        return json.loads(call("catia_gsd_list_elements", **query))

    def expect_text(label: str, fn: Callable[[], str], *needles: str) -> str:
        try:
            text = fn()
        except ToolError as error:
            text = str(error)
        missing = [needle for needle in needles if needle not in text]
        if missing:
            raise AssertionError(f"{label}: {text[:240]!r} lacks {missing}")
        return text[:130]

    chain([
        new_part(p),
        (f"{p}: create Outer", lambda: call("catia_gsd_create_geoset", name="Outer")),
        (f"{p}: create Inner inside Outer", lambda: expect_text(
            "nested", lambda: call("catia_gsd_create_geoset", name="Inner", parent="Outer"), "'Outer/Inner'")),
        (f"{p}: point P in Outer/Inner", lambda: call("catia_gsd_point", x=0, y=0, z=0, name="P")),
        (f"{p}: activate Outer", lambda: call("catia_gsd_set_active_geoset", name="Outer")),
        (f"{p}: a second P in Outer", lambda: call("catia_gsd_point", x=10, y=0, z=0, name="P")),
        (f"{p}: the listing gives paths and flags the repeated name", lambda: (
            lambda data: f"{[s['path'] for s in data['geometrical_sets']]}, duplicates {list(data['duplicate_names']['first'])}"
            if [s["path"] for s in data["geometrical_sets"]] == ["Outer", "Outer/Inner"]
            and data["duplicate_names"]["first"] == {"P": ["Outer", "Outer/Inner"]}
            else (_ for _ in ()).throw(AssertionError(str(data)[:300])))(listing())),
        (f"{p}: P resolves to the active set", lambda: call(
            "catia_gsd_line", point1="P", point2=[0, 10, 0], name="LineA")),
        (f"{p}: with another set active P is ambiguous and the places are named", lambda: (
            call("catia_gsd_create_geoset", name="Elsewhere"),
            expect_text("ambiguity", lambda: call("catia_gsd_line", point1="P", point2=[0, 20, 0], name="LineB"),
                        "exists in 2 places", "Outer/Inner", "path::P"))[-1]),
        (f"{p}: path::name picks one", lambda: call(
            "catia_gsd_line", point1="Outer/Inner::P", point2=[0, 20, 0], name="LineC")),
        (f"{p}: describe gives kind and length", lambda: (
            lambda data: f"{[(e['name'], e['kind'], e.get('length_mm')) for st in data['geometrical_sets'] for e in st['elements']]}"
            if any(e["name"] == "LineA" and e["kind"] == "curve" and abs(e["length_mm"] - 14.1421) < 1e-3
                   for st in data["geometrical_sets"] for e in st["elements"])
            and any(e["name"] == "P" and e["kind"] == "point" for st in data["geometrical_sets"] for e in st["elements"])
            else (_ for _ in ()).throw(AssertionError(str(data)[:400])))(listing(describe=True, name="")) ),
        (f"{p}: kind filter keeps curves only", lambda: (
            lambda names: names if names == ["LineA", "LineC"] else (_ for _ in ()).throw(AssertionError(str(names))))(
            sorted(e["name"] for st in listing(kind="curve")["geometrical_sets"] for e in st["elements"]))),
    ])

    # ---- revolution -----------------------------------------------------------------------
    print("\n[extended: shaft, groove]")
    p = "revolve"
    ring = math.pi * (20**2 - 10**2) * 30
    chain(
        [new_part(p)]
        + profile(p, "xy", lambda: call("catia_sketch_rectangle", x1=10, y1=0, x2=20, y2=30))
        + [
            (f"{p}: shaft 360", lambda: call("catia_shaft", angle=360)),
            volume_is(f"{p}: ring volume", ring),
        ]
        + profile(p, "xy", lambda: call("catia_sketch_rectangle", x1=10, y1=10, x2=15, y2=20), tag=" (groove)")
        + [
            (f"{p}: groove 360", lambda: call("catia_groove", angle=360)),
            volume_is(f"{p}: ring minus groove", ring - math.pi * (15**2 - 10**2) * 10),
        ]
    )

    # ---- patterns on a flat plate with a boss ---------------------------------------------
    print("\n[extended: rectangular and user patterns]")
    boss = math.pi * 5**2 * 10  # the part of a 20 mm boss that stands above a 10 mm plate

    def plate_with_boss(p: str):
        return (
            [new_part(p)]
            + profile(p, "xy", lambda: call("catia_sketch_centered_rectangle", cx=0, cy=0, width=200, height=200))
            + [(f"{p}: pad 10 (plate)", lambda: call("catia_pad", height=10))]
            + profile(p, "xy", lambda: call("catia_sketch_circle", cx=0, cy=0, radius=5), tag=" (boss)")
            + [
                (f"{p}: pad 20 (boss)", lambda: call("catia_pad", height=20)),
                volume_is(f"{p}: plate + one boss", 400000.0 + boss),
            ]
        )

    p = "rect pattern"
    chain(plate_with_boss(p) + [
        (f"{p}: 3 x 20 mm", lambda: call("catia_rect_pattern", dir1_count=3, dir1_spacing=20)),
        volume_is(f"{p}: plate + three bosses", 400000.0 + 3 * boss, rel=0.0003),
    ])
    p = "user pattern"

    def bosses_added() -> str:
        extra = (volume_mm3(run) - 400000.0) / boss
        count = round(extra)
        if abs(extra - count) > 0.1 or count not in (3, 4):
            raise AssertionError(f"{extra:.2f} boss volumes in the part, expected 3 or 4")
        return f"{count} bosses in total"

    def points_sketch():
        def close() -> str:
            text = call("catia_close_sketch")
            S[f"{p}:points"] = re.search(r"Sketch\.\d+", text).group(0) if re.search(r"Sketch\.\d+", text) else ""
            return text[:80]

        return [
            (f"{p}: sketch xy (points)", lambda: call("catia_create_sketch", plane="xy")),
            (f"{p}: three points", lambda: (
                call("catia_sketch_point", x=30, y=30), call("catia_sketch_point", x=-30, y=30),
                call("catia_sketch_point", x=-30, y=-30))[-1]),
            (f"{p}: close_sketch (points)", close),
        ]

    chain(plate_with_boss(p) + points_sketch() + [
        (f"{p}: user pattern on 3 points", lambda: call(
            "catia_user_pattern", count=3, sketch_name=S[f"{p}:points"])),
        (f"{p}: boss count", bosses_added),
    ])

    # ---- bodies, booleans, split, delete --------------------------------------------------
    print("\n[extended: bodies, booleans, split, delete]")
    p = "bodies"
    cyl = math.pi * 10**2 * 10
    chain(
        [new_part(p)]
        + profile(p, "xy", lambda: call("catia_sketch_centered_rectangle", cx=0, cy=0, width=40, height=40))
        + [
            (f"{p}: pad 10 (PartBody)", lambda: call("catia_pad", height=10)),
            volume_is(f"{p}: box (16000)", 16000.0),
            (f"{p}: create_body Body2", lambda: call("catia_create_body", name="Body2")),
        ]
        + profile(p, "xy", lambda: call("catia_sketch_circle", cx=60, cy=0, radius=10), tag=" (Body2)")
        + [
            (f"{p}: pad 10 (Body2)", lambda: call("catia_pad", height=10)),
            (f"{p}: list_bodies", lambda: call("catia_list_bodies")[:100]),
            (f"{p}: boolean_add Body2", lambda: call("catia_boolean_add", body_name="Body2", target_body="PartBody")),
            (f"{p}: back to PartBody", lambda: call("catia_set_active_body", body_name="PartBody")),
            volume_is(f"{p}: box + cylinder", 16000.0 + cyl),
            (f"{p}: create_body Body3", lambda: call("catia_create_body", name="Body3")),
        ]
        + profile(p, "xy", lambda: call("catia_sketch_circle", cx=0, cy=0, radius=5), tag=" (Body3)")
        + [
            (f"{p}: pad 10 (Body3)", lambda: call("catia_pad", height=10)),
            (f"{p}: boolean_remove Body3", lambda: call("catia_boolean_remove", body_name="Body3", target_body="PartBody")),
            (f"{p}: back to PartBody (2)", lambda: call("catia_set_active_body", body_name="PartBody")),
            volume_is(f"{p}: minus the hole", 16000.0 + cyl - math.pi * 5**2 * 10),
            (f"{p}: split by zx plane", lambda: S.__setitem__(
                "split", call("catia_split_solid", splitting_element="zx", keep_side="positive")) or S["split"][:80]),
            volume_is(f"{p}: half is left", (16000.0 + cyl - math.pi * 5**2 * 10) / 2),
            (f"{p}: delete the split", lambda: call(
                "catia_delete_feature", feature_name=re.search(r"Split\.\d+", S["split"]).group(0))),
            volume_is(f"{p}: whole again", 16000.0 + cyl - math.pi * 5**2 * 10),
            # A multi-body part often keeps its solid outside the active body (the real flange part
            # has an empty '#Final Part' active and the solids in two other bodies).
            (f"{p}: inertia of a named body", lambda: close_to(
                json.loads(call("catia_get_inertia", body_name="PartBody"))["volume_mm3"],
                16000.0 + cyl - math.pi * 5**2 * 10, "PartBody volume by name")),
            (f"{p}: bounding box of a named body", lambda: _expect(
                json.loads(call("catia_get_bounding_box", body_name="PartBody"))["max"]["x"], 70.0, "max x")),
            (f"{p}: an empty active body", lambda: call("catia_create_body", name="EmptyBody")),
            (f"{p}: ...points at the bodies that have solids", lambda: (
                lambda text: text if "Bodies that do: PartBody" in text else (_ for _ in ()).throw(
                    AssertionError(f"no hint in: {text[:200]}")))(call("catia_list_faces"))[:140]),
            (f"{p}: ...and measuring it is refused with the same hint", lambda: refused(
                run, "COM_ERROR", "catia_get_inertia")),
            (f"{p}: back to PartBody for the next step", lambda: call("catia_set_active_body", body_name="PartBody")),
        ]
    )

    # ---- Knowledgeware --------------------------------------------------------------------
    print("\n[extended: parameters and formulas]")
    p = "knowledge"
    chain([
        new_part(p),
        (f"{p}: create_parameter TestLen 12", lambda: call("catia_create_parameter", name="TestLen", type="length", value=12)),
        (f"{p}: create_parameter BaseLen 5", lambda: call("catia_create_parameter", name="BaseLen", type="length", value=5)),
        (f"{p}: set_formula TestLen = BaseLen + 7mm", lambda: call(
            "catia_set_formula", name="Rel_Test", target_parameter="TestLen", expression="BaseLen + 7mm")),
        (f"{p}: TestLen is 12", lambda: _expect(parameter_value(run, "TestLen", "TestLen"), 12.0, "TestLen")),
        (f"{p}: change BaseLen to 6", lambda: _set_by_suffix(run, "BaseLen", 6)),
        (f"{p}: formula drives TestLen to 13", lambda: _expect(parameter_value(run, "TestLen", "TestLen"), 13.0, "TestLen")),
        (f"{p}: list_relations shows the formula", lambda: (
            call("catia_list_relations") if "Rel_Test" in call("catia_list_relations") else (_ for _ in ()).throw(
                AssertionError("Rel_Test not listed")))[:80]),
        (f"{p}: delete_relation", lambda: call("catia_delete_relation", name="Rel_Test")),
        (f"{p}: parameters come in windows", lambda: (
            lambda page: f"{page['shown']} of {page['total']}" if page.get("shown") == 1 and page.get("total", 0) > 1
            and page.get("next_offset") == 1 else (_ for _ in ()).throw(AssertionError(f"{page}")))(
            json.loads(call("catia_get_parameters", limit=1)))),
    ])

    # ---- assembly: move, offset constraint --------------------------------------------------
    print("\n[extended: assembly move and offset constraint]")
    p = "assembly"

    def components() -> list[dict]:
        return json.loads(call("catia_list_components"))

    def solve_offset() -> str:
        found = components()
        first, second = found[0]["name"], found[1]["name"]
        call("catia_fix_constraint", component_name=first)
        call("catia_offset_constraint", component1=first, component2=second,
             element1="xy plane", element2="xy plane", offset=50)
        position = components()[1]["position"]
        if abs(abs(position["z"]) - 50.0) > 0.01 or abs(position["x"] - 100.0) > 0.01:
            raise AssertionError(f"second component at {position}, expected x=100, |z|=50")
        return f"second component at ({position['x']:.2f}, {position['y']:.2f}, {position['z']:.2f})"

    chain([
        (f"{p}: new_product", lambda: call("catia_new_product")),
        (f"{p}: add the part twice", lambda: (
            call("catia_add_component", file_path=part_a), call("catia_add_component", file_path=part_a))[-1]),
        (f"{p}: two components listed", lambda: (
            f"{len(components())} components" if len(components()) == 2 else (_ for _ in ()).throw(
                AssertionError(f"{len(components())} components")))),
        (f"{p}: move the second one x=100", lambda: call(
            "catia_move_component", component_name=components()[1]["name"], tx=100)),
        (f"{p}: fix first + offset 50 between xy planes", solve_offset),
    ])


def _expect(actual: float, expected: float, label: str) -> str:
    if not math.isclose(actual, expected, abs_tol=1e-6):
        raise AssertionError(f"{label} is {actual}, expected {expected}")
    return f"{label} = {actual}"


def _set_by_suffix(run: Runner, suffix: str, value: float) -> str:
    for entry in json.loads(run.call("catia_get_parameters", filter=suffix)):
        if entry["name"].endswith(suffix):
            run.call("catia_set_parameter", name=entry["name"], value=value)
            run.call("catia_update_part")
            return f"{entry['name']} -> {value}"
    raise AssertionError(f"no parameter ending in {suffix!r}")


def created_documents(run: Runner, names_before: set[str]) -> list[str]:
    app = run.server.connection.app
    if app is None:
        return []
    docs = app.Documents
    names = [docs.Item(index).Name for index in range(1, docs.Count + 1)]
    return [name for name in names if name not in names_before]


def close_created_documents(run: Runner, names_before: set[str]) -> None:
    """Close only documents this script created, discarding unsaved changes.

    Opt-in (--close-created): the default leaves everything open so nothing in
    a user's CATIA session is closed without being asked.
    """
    app = run.server.connection.app
    previous = app.DisplayFileAlerts
    app.DisplayFileAlerts = False  # no save prompt for the throw-away documents
    try:
        docs = app.Documents
        for index in range(docs.Count, 0, -1):
            doc = docs.Item(index)
            if doc.Name not in names_before:
                doc.Close()
    except Exception as error:  # noqa: BLE001
        print(f"  (cleanup warning: {error})")
    finally:
        app.DisplayFileAlerts = previous


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default=os.path.join(ROOT, "smoke_out"), help="output folder")
    parser.add_argument("--allow-open-docs", action="store_true", help="run even if documents are already open")
    parser.add_argument(
        "--close-created", action="store_true",
        help="close the documents this run created (unsaved changes are discarded)",
    )
    parser.add_argument(
        "--quick", action="store_true",
        help="skip the extended coverage (sketch tools, solid features, bodies, Knowledge, assembly)",
    )
    parser.add_argument("--with-gsd", action="store_true", help="also run scripts/gsd_smoke_test.py")
    parser.add_argument("--with-drawing", action="store_true", help="also try the experimental drafting tools")
    args = parser.parse_args()

    # Show each step as it finishes, also when redirected to a file: a hung CATIA
    # dialog then still leaves a record of how far the run got.
    sys.stdout.reconfigure(line_buffering=True)
    os.makedirs(args.out, exist_ok=True)
    run = Runner(args.out)
    run.call("catia_connect")
    names_before: set[str] = set()
    docs = run.server.connection.documents
    for index in range(1, docs.Count + 1):
        names_before.add(docs.Item(index).Name)
    if names_before and not args.allow_open_docs:
        print(f"Refusing to start: documents already open in CATIA: {sorted(names_before)}")
        print("Close them or pass --allow-open-docs (they are never modified or closed).")
        return 3

    try:
        run_suite(run, args)
    finally:
        leftovers = created_documents(run, names_before)
        if args.close_created:
            close_created_documents(run, names_before)
        elif leftovers:
            print(f"\nLeft open in CATIA (created by this run, close them yourself): {leftovers}")

    counts = {s: sum(1 for r in run.records if r["status"] == s) for s in (PASS, FAIL, SKIP, KNOWN)}
    report = {
        "environment": run.environment,
        "counts": counts,
        "steps": run.records,
    }
    report_path = os.path.join(args.out, "smoke_report.json")
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)

    release = run.environment.get("application", {}).get("catia", {})
    print("\n" + "=" * 64)
    print(f"CATIA release {release.get('release')} SP{release.get('service_pack')}: "
          f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[KNOWN]} known issues, "
          f"{counts[SKIP]} skipped")
    for record in run.records:
        if record["status"] in (FAIL, KNOWN):
            print(f"  {record['status']:<5} {record['step']}\n        {record['detail']}")
    print(f"Report: {report_path}")
    print("=" * 64)
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
