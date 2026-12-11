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

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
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
    def step(self, label: str, fn: Callable[[], Any], needs: tuple[str, ...] = ()) -> bool:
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
        before = volume_mm3(run)
        run.call("catia_fillet", radius=2, edge_name=state["edge"])
        after = volume_mm3(run)
        if not after < before:
            raise AssertionError(f"fillet did not remove material: {before:.2f} -> {after:.2f}")
        return f"{before:.2f} -> {after:.2f} mm3"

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

    if args.with_drawing:
        print("\n[drafting (experimental)]")
        run.step("open part A", lambda: run.call("catia_open_document", file_path=part_a), needs=("save_document",))
        run.step("new_drawing", lambda: run.call("catia_new_drawing"), needs=("open part A",))
        run.step("drawing_add_view xy", lambda: run.call("catia_drawing_add_view", plane="xy"), needs=("new_drawing",))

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
    parser.add_argument("--with-gsd", action="store_true", help="also run scripts/gsd_smoke_test.py")
    parser.add_argument("--with-drawing", action="store_true", help="also try the experimental drafting tools")
    args = parser.parse_args()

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

    counts = {s: sum(1 for r in run.records if r["status"] == s) for s in (PASS, FAIL, SKIP)}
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
          f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped")
    for record in run.records:
        if record["status"] == FAIL:
            print(f"  FAIL  {record['step']}\n        {record['detail']}")
    print(f"Report: {report_path}")
    print("=" * 64)
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
