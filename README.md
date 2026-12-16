# CATIA V5 MCP Server

> Connect AI agents to Dassault Systemes CATIA V5 via the Model Context Protocol (MCP) — works with Claude, Cursor, Windsurf, Cline, VS Code, Codex and any MCP-compatible client.

[![Release](https://img.shields.io/github/v/release/daiemon12/catia-v5-mcp-server)](https://github.com/daiemon12/catia-v5-mcp-server/releases)
[![CI](https://github.com/daiemon12/catia-v5-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/daiemon12/catia-v5-mcp-server/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Clones](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/daiemon12/catia-v5-mcp-server/main/traffic/badge-clones.json)](traffic/clones.json)
[![Views](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/daiemon12/catia-v5-mcp-server/main/traffic/badge-views.json)](traffic/views.json)

The first open-source MCP server for CATIA V5. Drive parametric CAD modeling, measurement, drawing export and COM automation in natural language, from any AI agent that speaks MCP.

![Repository traffic](traffic/chart.png)

## What it does

This MCP server exposes **113 tools** that let an AI agent:

- **Create and manage documents** — new Part, Product (assembly), open, save, close
- **2D Sketching** — lines, polylines, rectangles, circles, arcs, splines, points, constraints; on origin planes, offset planes, faces or named planes
- **Profile to solid in one call** — `catia_extrude_profile`: outer outline plus holes, padded or pocketed
- **Part Design** — Pad, Pocket, Shaft, Groove, Fillet, Chamfer, Hole, Shell, Draft, Thickness, Split Solid, Patterns (rectangular/circular/user), Mirror, Body management, Boolean operations (Add, Remove, Intersect, Assemble, Union Trim)
- **Generative Shape Design (GSD)** — 3D wireframe (points, lines, planes, splines, circles), Multi-sections Surface (loft), Sweep, Extrude, Revolve, Fill, Blend, Offset, Join, Split, Trim, Symmetry, ThickSurface/CloseSurface to solids
- **Assembly** — add components, Fix/Coincidence/Offset/Angle constraints, move/rotate
- **Measurement** — distance, inertia, bounding box, parameters
- **Knowledgeware** — user parameters, formulas, design tables, relations
- **Kinematics** — DMU revolute and prismatic joints, mechanism inspection and driving (needs the DMU Kinematics license)
- **Export** — STEP, IGES, STL, 3DXML, VRML, screenshots
- **View control** — set standard views, fit all, capture screenshots
- **Drafting** — Drawing documents, generative views (axis- or face-driven), projection/section/detail views, 3D-driven dimensions, text and tables (experimental, field-contributed)
- **Diagnostics** — report the CATIA release and probe which automation APIs the installation exposes

## Requirements

- **Windows** (COM automation is Windows-only)
- **CATIA V5** installed and licensed (R2016+)
- **Python 3.10+**
- Any **MCP client**: Claude Desktop, Claude Code, Cursor, Windsurf, Cline, VS Code (Copilot/MCP), Codex CLI, ChatGPT via an HTTP bridge, and others

### Compatibility notes (field reports)

- **V5R20 (2010)**: core workflow confirmed working end to end (document
  management, sketcher, Part Design pad creation, GSD geometrical sets,
  views, screenshots). An initial report of `ShapeFactory.AddNewPad` being
  missing turned out to be a **stale pywin32 `gen_py` cache**, not the
  release: clearing the cache restored the methods (see Troubleshooting).
  Measurement notes for R20: volume, area and parameters work directly;
  array-returning measures go through the SystemService.Evaluate detour
  (proven there for GetPlane; GetCOG and GetPoint use the same route and
  the same mm coordinate convention). The inertia matrix (Inertia object)
  and the vertex-sweep bounding box await live confirmation.
- **V5R21 (2011)**: connection, diagnostics, parameters, views, screenshots
  and saving confirmed through the server, with no cache issue (issue #18).
  On this release, sketch point coordinates cannot be read through late
  binding and SPA measurement rejects 2D sketch elements.
- **V5-6 2020**: full tool surface in active use by contributors.
- **V5-6R2024 (B34 SP4)**: the [live smoke test](#live-smoke-test) passes every
  step (343 with `--with-drawing --with-gsd`), with no known issues. Running it on this
  release found problems that are fixed here: circular patterns (the axis minted
  in a donor document is rejected on B34, so the axis is now built inside the
  part), holes that drilled out of the material and still reported success,
  chamfers that read the angle as a second length (mode 0 is "two lengths"),
  component positions that always read zero (ByRef array, so `catia_move_component`
  wrote back a zero matrix), and file dialogs that froze the server ("overwrite?",
  "save changes?", "already open, reopen?"), and `catia_draft`, which CATIA
  rejected for every face because the neutral element was an origin plane (it must
  be a face of the solid, now the `neutral_face` argument). Two more fixes from the
  same runs: `catia_list_faces` / `catia_list_edges` listed only the last feature's
  topology (now the whole body, with geometry and queries, see
  [Choosing faces and edges](#choosing-faces-and-edges)), and
  `catia_measure_distance` reported millimetres multiplied by 1000.
- **Working alongside the agent**: a contributor reports dimensioning and
  testing by hand in the same CATIA session while an agent runs tools in
  the background, for a whole night, without conflicts. The automation
  layer is nearly invisible to the interactive user. The one thing to
  avoid is switching the active document while a tool call is in flight,
  since most tools resolve "the active document" at call time.

`catia_measure_distance` accepts tree names (`Pad.1`, `Sketch.2`) and indexed
topology (`Face.N` / `Edge.N` from `catia_list_faces` / `catia_list_edges`).
The topology path follows a V5R20 field diagnosis (selection Reference
property instead of `CreateReferenceFromObject`, which rejects HSO topology)
and awaits live confirmation on real CATIA; reports welcome.

Reports from other releases are welcome, open an issue with your CATIA version
and the tool results (the `catia_diagnose` tool output is the ideal payload).

## Quick Install (Recommended)

```bash
git clone https://github.com/daiemon12/catia-v5-mcp-server.git
cd catia-v5-mcp-server
bash setup.sh
```

The script handles everything: dependencies, Claude Desktop configuration, and verification. Using another MCP client? See the per-client setup below.

## Manual Installation

### 1. Clone the repository

```bash
git clone https://github.com/daiemon12/catia-v5-mcp-server.git
cd catia-v5-mcp-server
```

### 2. Install dependencies

```bash
pip install -e .
```

Or manually:
```bash
pip install mcp pywin32
```

### 3. Connect your MCP client

The server speaks standard MCP over stdio, so it works with every
MCP-compatible client. The command is always the same:
`python -m catia_mcp` (or an absolute path to `catia_mcp/server.py`).

<details>
<summary><b>Claude Desktop</b></summary>

Edit the config file:
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add catia-v5 python -- -m catia_mcp
```
</details>

<details>
<summary><b>Cursor</b></summary>

Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in your project):

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Windsurf</b></summary>

Add to `~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Cline</b></summary>

In VS Code: Cline icon > MCP Servers > Configure, then add:

```json
{
  "mcpServers": {
    "catia-v5": {
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>VS Code (GitHub Copilot / native MCP)</b></summary>

Add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "catia-v5": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Codex CLI (OpenAI)</b></summary>

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.catia-v5]
command = "python"
args = ["-m", "catia_mcp"]
```
</details>

<details>
<summary><b>ChatGPT (desktop / web)</b></summary>

ChatGPT only connects to remote MCP servers over HTTP, not to local
stdio processes. Expose this server through a stdio-to-HTTP bridge such
as `mcp-proxy` or `supergateway` on the CATIA machine, then add the
resulting URL as a connector in ChatGPT's developer mode. A native HTTP
transport is on the roadmap.
</details>

<details>
<summary><b>Other MCP hosts</b></summary>

Any client that launches stdio MCP servers works: configure a server
named `catia-v5` with command `python` and args `["-m", "catia_mcp"]`,
run from a machine where CATIA V5 is installed.
</details>

### Remote use: agent on a Mac or another machine

CATIA only runs on Windows, but the agent does not have to. Start the server
in HTTP mode next to CATIA (local PC or cloud workstation) and connect from a
Mac with Claude Code, Cursor, VS Code or Claude Desktop:

```bat
catia-mcp --new-token
set CATIA_MCP_TOKEN=<token>
catia-mcp --http --host 0.0.0.0
```

The server refuses to listen beyond localhost without a token, and should be
reached through a private network such as Tailscale or an SSH tunnel, never
the open internet. Full setup and client configurations:
[docs/remote-access.md](docs/remote-access.md).

### Read-only mode

For evaluations, audits or data extraction, start the server with
`--read-only` (or `CATIA_MCP_READ_ONLY=1`). Only inspection and measurement
tools are exposed: documents can be opened and read, nothing can be created,
modified, saved or exported. See [SECURITY.md](SECURITY.md) for the network
behaviour, data flows and the hash-pinned dependency lock file.

### 4. Start CATIA V5

Make sure CATIA V5 is running before asking your agent to interact with it. The server will automatically connect to the running instance.

If CATIA V5 is not running, the server will attempt to launch it (requires CATIA to be registered as COM server: `cnext.exe /regserver`).

## Usage Examples

Once configured, just talk to your AI agent:

### Create a simple part
> "Create a new CATIA part. Draw a 100x60mm rectangle centered at the origin on the XY plane, then extrude it 40mm."

### Design a bracket
> "Design a mounting bracket: start with a 120x80mm base plate, 5mm thick. Add 4 M6 mounting holes at the corners with 10mm edge distance. Then add two vertical ribs 30mm tall."

### Parametric modification
> "Show me all parameters of the active part. Then change the pad height to 60mm."

### Export for manufacturing
> "Export the current part to STEP format at C:/export/bracket.stp and take a screenshot of the isometric view."

### Assembly
> "Create a new assembly. Add the bracket from C:/parts/bracket.CATPart and the base from C:/parts/base.CATPart. Fix the base, then create a coincidence constraint between the two."

## Architecture

```
catia-v5-mcp-server/
├── catia_mcp/
│   ├── __init__.py
│   ├── __main__.py          # python -m catia_mcp entry point
│   ├── server.py            # MCP Server — tool registration & routing
│   ├── connection.py        # COM connection manager (win32com)
│   ├── http_transport.py    # Optional remote access (Streamable HTTP + token)
│   └── tools/
│       ├── __init__.py
│       ├── document.py      # Document management (9 tools)
│       ├── sketcher.py      # 2D Sketch tools (12 tools)
│       ├── profile.py       # Whole profile + extrusion in one call (1 tool)
│       ├── part_design.py   # 3D Part Design features, bodies & Booleans (27 tools)
│       ├── gsd.py           # Generative Shape Design — wireframe & surfaces (24 tools)
│       ├── assembly.py      # Assembly/Product tools (9 tools)
│       ├── measurement.py   # Measurement & analysis (6 tools)
│       ├── drawing.py       # Drafting: drawings, views, dimensions, text & tables (11 tools)
│       ├── knowledge.py     # Knowledgeware: parameters, formulas, design tables (5 tools)
│       ├── kinematics.py    # DMU Kinematics: revolute & prismatic joints, mechanisms (4 tools)
│       ├── diagnostics.py   # Installation diagnostics (1 tool)
│       └── export.py        # Export & view control (4 tools)
├── pyproject.toml
├── requirements.txt
└── README.md
```

### How it works

```
AI agent (Claude, Cursor, Windsurf, Cline, ...)
    │
    │ stdio (MCP JSON-RPC)
    ▼
catia_mcp/server.py (MCP Server)
    │
    │ Tool routing
    ▼
catia_mcp/tools/*.py (Tool modules)
    │
    │ win32com.client (COM Automation)
    ▼
CATIA V5 Application
```

1. The MCP client sends tool calls over stdio
2. The server routes each call to the appropriate tool module
3. Each tool module uses `win32com.client` to drive CATIA V5 via COM
4. Results (JSON, text) are returned to the agent

## Tool Reference

### Document Tools (9)
| Tool | Description |
|------|-------------|
| `catia_connect` | Connect to CATIA V5 |
| `catia_disconnect` | Disconnect from CATIA V5 |
| `catia_new_part` | Create a new Part document |
| `catia_new_product` | Create a new Product (assembly) |
| `catia_open_document` | Open an existing document. A file that is already open is activated, not reloaded (no "reopen?" dialog, unsaved changes are kept); a missing file fails with `FILE_NOT_FOUND` |
| `catia_save_document` | Save / Save As. Save As onto an existing file fails with `FILE_EXISTS` unless `overwrite=true`; a never-saved document needs `file_path` |
| `catia_close_document` | Close active document. A document with unsaved changes fails with `UNSAVED_CHANGES` unless `save=true` (save in place first) or `discard_changes=true` |
| `catia_list_documents` | List all open documents |
| `catia_get_active_document_info` | Get detailed info about active document |

### Sketcher Tools (12)
| Tool | Description |
|------|-------------|
| `catia_create_sketch` | Create a sketch on an origin plane (XY/YZ/ZX), that plane shifted by `offset` mm, a planar `face` (`Face.N`), or an existing planar element (`plane_name`); the answer gives the sketch axes in 3D |
| `catia_close_sketch` | Close sketch, return to Part Design |
| `catia_sketch_line` | Draw a line |
| `catia_sketch_polyline` | Draw connected lines through a list of points, optionally closed |
| `catia_sketch_rectangle` | Draw a rectangle (2 corners) |
| `catia_sketch_centered_rectangle` | Draw a centered rectangle |
| `catia_sketch_circle` | Draw a circle |
| `catia_sketch_arc` | Draw an arc |
| `catia_sketch_spline` | Draw a spline through points |
| `catia_sketch_point` | Create a point |
| `catia_sketch_constraint` | Add dimensional/geometric constraint. Indices are those of `catia_sketch_get_geometry`; index 1 is the sketch's `AbsoluteAxis` and cannot be constrained |
| `catia_sketch_get_geometry` | List sketch geometry elements |

### Part Design Tools (27)
| Tool | Description |
|------|-------------|
| `catia_pad` | Pad (extrusion) |
| `catia_pocket` | Pocket (cut extrusion) |
| `catia_shaft` | Shaft (revolution) |
| `catia_groove` | Groove (revolution cut) |
| `catia_fillet` | Fillet (edge rounding) |
| `catia_chamfer` | Chamfer (edge bevel) by length and angle; on V5-6R2024 it needs an `edge_name` |
| `catia_hole` | Hole (simple, counterbored, countersunk). Flips its direction when the first one removes no material (or set `reverse`), reports the removed volume, and warns when a plain blind hole removes more or less than D x depth |
| `catia_rect_pattern` | Rectangular pattern |
| `catia_circ_pattern` | Circular pattern around a chosen axis and center. The axis is built inside the part (origin plane normal, or a line in a `CATIA_MCP_Pattern_Axes` geometrical set for an off-origin center); the donor-document recipe of older releases is the fallback |
| `catia_user_pattern` | User pattern: copies placed on the points of a sketch |
| `catia_mirror` | Mirror about a plane |
| `catia_shell` | Shell (hollow out) |
| `catia_draft` | Draft angle on a face, pivoting on a `neutral_face` (an origin plane is rejected by CATIA); `pulling_direction` as `'+z'`, `[x,y,z]` or, by default, from the neutral face into the solid |
| `catia_thickness` | Thickness offset |
| `catia_split_solid` | Split the active solid body with a plane or surface |
| `catia_list_features` | List features in body |
| `catia_delete_feature` | Delete a feature by name |
| `catia_list_edges` | List the edges of a body as indexed Edge.N names with type (line, circle, arc, curve), length, points and direction/center; filter and sort by geometry |
| `catia_list_faces` | List the faces of the whole body as indexed Face.N names with type, area, center and outward normal; filter and sort by geometry |
| `catia_create_body` | Create a new Part Design Body and make it active |
| `catia_set_active_body` | Set the active InWorkObject to an existing Body |
| `catia_list_bodies` | List Part Design Bodies, feature counts, and active status |
| `catia_boolean_add` | Boolean Add (union) a reference body into a target body |
| `catia_boolean_remove` | Boolean Remove (cut) a reference body from a target body |
| `catia_boolean_intersect` | Boolean Intersect two bodies |
| `catia_boolean_assemble` | Boolean Assemble a reference body into a target body |
| `catia_boolean_union_trim` | Boolean Union Trim between two bodies |

### Choosing faces and edges

`Face.N` and `Edge.N` are positions in CATIA's enumeration of the whole body, so
they **change whenever the model changes**. Do not remember them: ask for the one
you need by geometry, then use it at once.

```text
catia_list_faces  normal="+z"  sort_by="-z"  limit=1      the top face
catia_list_faces  normal="-x"  sort_by="x"   limit=1      the face on the -x side
catia_list_faces  type="round" max_area_mm2=200           small cylindrical faces
catia_list_edges  type="line"  direction="x" sort_by="-length" limit=1
catia_list_edges  type="circle"                           hole and boss rims
```

Every item keeps its original index, so the name from the answer goes straight into
`catia_fillet`, `catia_chamfer`, `catia_shell`, `catia_thickness` or
`catia_measure_distance`. Faces report `type` (`plane`, `round` for cylinders, cones
and spheres, `other`), `area_mm2`, `center`, and for planes an outward `normal`
(pointing away from the solid's centre of gravity: exact for convex faces, a
heuristic for concave ones). Edges report `type` (`line`, `circle`, `curve`),
`length_mm`, `start`/`mid`/`end`, and `direction` (lines) or `center`, `radius_mm`,
`axis` (circles). Sketch wires inside the body are not counted as edges.
`describe=false` lists names only, which is faster on large parts. Units and
behaviour were measured on V5-6R2024 (B34 SP4).

### Geometrical sets in real parts

A real body-panel flange part has 145 geometrical sets (nested), 588 elements, and 144 element
names used more than once. The GSD tools were built for tidy parts, so they changed:

- `catia_gsd_list_elements` gives every set a `path` (`Parent/Child`) and reports `duplicate_names`.
  Add `describe=true` for each element's kind and size (about 7 ms an element), and narrow a large part
  with `geoset`, `name`, `kind` or `limit`.
- A name that exists in several places resolves to the element in the **active** set; otherwise the call
  fails and lists the places instead of silently taking the first. Write `path::name` to pick one
  (`Outer/Inner::P`).
- With no active set, a part with several sets refuses to create elements (they used to land in the first
  set, on that part `#Final Shape`). Choose with `catia_gsd_set_active_geoset`; `catia_gsd_create_geoset`
  takes a `parent` to build nested sets.

### Large and multi-body parts

Checked by opening a real body-panel flange part read-only (V5-6R2024 B34 SP4: 3 bodies, 5
geometrical sets, 4403 parameters, a solid of 69 faces and 189 edges). What that showed, and what
the tools do about it:

- The active body may be empty while the solids sit in other bodies. Topology and measurement tools
  then say so and list the bodies that have features; pass `body_name` to use one
  (`catia_list_faces`, `catia_list_edges`, `catia_get_inertia`, `catia_get_bounding_box`).
- `catia_get_parameters` answers in windows. The whole list was a 934 KB answer.
- The bounding box treats arcs as arcs. Counting 31 short arcs of large radius as full circles had
  made the box 107 m wide; the true size is 152 x 77 x 189 mm.
- Cost of one look at that part: open 3.6 s; 200 parameters 6 s; face names 0.7 s but their geometry
  12 s for 69 faces (`describe=false` skips it); bounding box 21 s. Face and edge geometry is read cell
  by cell, so narrow a large body with `describe=false` first.

### Profile Tools (1)
| Tool | Description |
|------|-------------|
| `catia_extrude_profile` | Sketch closed loops (polyline, rectangle, centered rectangle, circle) on an origin plane, offset plane, face or named plane, then pad or pocket them: a plate with holes is one call. Input is validated before CATIA is touched |

```text
catia_extrude_profile length=10 loops=[
  {shape: "centered_rectangle", width: 100, height: 60},
  {shape: "circle", cx: 20, cy: 0, radius: 5},
  {shape: "circle", cx: -20, cy: 0, radius: 5}]                     plate with two holes
catia_extrude_profile face="Face.6" mode="pocket" length=5 loops=[{shape: "circle", radius: 5}]
```

### Sketching on a face or an offset plane

```text
catia_list_faces   normal="+z" sort_by="-z" limit=1       -> Face.6 (the top face)
catia_create_sketch face="Face.6"                          sketch on the top face
catia_create_sketch plane="xy" offset=30                   sketch 30 mm above the XY plane
catia_create_sketch plane_name="Plane.1"                   sketch on an existing plane
```

Give one support. The answer states the sketch axes in 3D (`origin`, `H`, `V`); every
`catia_sketch_*` coordinate is in that 2D system, so a point at (10, 5) lies at
`origin + 10*H + 5*V`. On V5-6R2024 a face sketch puts its origin where the model origin
projects onto the face, with H and V along X and Y for a horizontal face; for other faces
read the reported axes instead of assuming them. A sketch on a face of a solid looks along
the outward normal: a pad grows away from the solid, a hole or pocket goes into it (a hole
on a top-face sketch needs no direction flip). An `offset` adds a plane to the geometrical
set `CATIA_MCP_Sketch_Planes`, reused when the same offset is asked for again.

### Generative Shape Design Tools (24)
| Tool | Description |
|------|-------------|
| `catia_gsd_create_geoset` | Create a Geometrical Set (at the top level or inside `parent`) and make it active |
| `catia_gsd_set_active_geoset` | Select the target Geometrical Set by name or path; without an active set a part with several sets refuses to create elements |
| `catia_gsd_list_elements` | List geosets with their `path`, elements and sketches; flags repeated names; `describe` gives each element's kind (surface, curve, plane, point), size and update state; filters `geoset`, `name`, `kind`, `limit`, `skip_empty` |
| `catia_gsd_point` | 3D point at (x, y, z) |
| `catia_gsd_line` | 3D line between two points |
| `catia_gsd_plane_offset` | Plane offset from a reference plane |
| `catia_gsd_plane_3points` | Plane through three points |
| `catia_gsd_spline` | 3D spline through points |
| `catia_gsd_circle` | 3D circle on a support plane |
| `catia_gsd_project` | Project a curve/point onto a support |
| `catia_gsd_intersection` | Intersection of two elements |
| `catia_gsd_multi_section_surface` | Multi-sections Surface (loft) through sections + guides |
| `catia_gsd_sweep` | Swept surface (profile along guide) |
| `catia_gsd_extrude` | Extruded surface along a direction |
| `catia_gsd_revolve` | Surface of revolution around an axis |
| `catia_gsd_fill` | Fill surface from boundary curves |
| `catia_gsd_blend` | Blend surface between two curves |
| `catia_gsd_offset_surface` | Offset surface |
| `catia_gsd_join` | Join curves/surfaces into one element |
| `catia_gsd_split` | Split an element by a cutter |
| `catia_gsd_trim` | Mutual trim of two elements |
| `catia_gsd_symmetry` | Mirror an element about a plane |
| `catia_gsd_thick_surface` | Surface → solid by thickness (Part Design) |
| `catia_gsd_close_surface` | Closed surface → solid (Part Design) |

### Assembly Tools (9)
| Tool | Description |
|------|-------------|
| `catia_add_component` | Add existing part to assembly |
| `catia_add_new_part` | Create new part in assembly |
| `catia_fix_constraint` | Fix a component in place |
| `catia_coincidence_constraint` | Coincidence constraint |
| `catia_offset_constraint` | Offset constraint |
| `catia_angle_constraint` | Angle constraint |
| `catia_move_component` | Move/rotate a component |
| `catia_list_components` | List assembly components |
| `catia_list_constraints` | List assembly constraints |

### Measurement Tools (6)
| Tool | Description |
|------|-------------|
| `catia_measure_distance` | Measure distance between elements |
| `catia_get_inertia` | Volume, area, mass, center of gravity of a body (`body_name`, default the active one) |
| `catia_get_bounding_box` | Bounding box of a body (`body_name`) from its vertices plus the exact extent of its circles and arcs (round bosses, holes, cylinders); free-form faces and curves may still extend past it |
| `catia_get_parameters` | List parameters, 200 at a time (`limit`, `offset`, `filter`); more than that comes back as `{total, shown, next_offset, parameters}` |
| `catia_set_parameter` | Modify a parameter value |
| `catia_update_part` | Force rebuild |

### Export Tools (4)
| Tool | Description |
|------|-------------|
| `catia_export` | Export to STEP/IGES/STL/3DXML/VRML. An existing file fails with `FILE_EXISTS` unless `overwrite=true` |
| `catia_screenshot` | Capture 3D view to image. An existing file fails with `FILE_EXISTS` unless `overwrite=true` |
| `catia_set_view` | Set view orientation |
| `catia_fit_all` | Fit all in view |

### Drafting Tools (11) — experimental
| Tool | Description |
|------|-------------|
| `catia_new_drawing` | Create a Drawing document (CATDrawing) |
| `catia_drawing_add_view` | Add a generative view of a part or a single body: xy/yz/zx projection, or face-driven (projected on a chosen planar face), with in-plane rotation |
| `catia_drawing_projection_view` | Right/left/top/bottom/rear projection of an existing view |
| `catia_drawing_section_view` | Section view or section cut along a polyline profile |
| `catia_drawing_detail_view` | Circular detail view of a region |
| `catia_drawing_add_text` | Text annotation in a view (Background View for title blocks) |
| `catia_drawing_add_table` | Table with optional cell contents (title blocks, revision tables, BOM) |
| `catia_drawing_generate_dimensions` | Generate associative dimensions from the part's 3D sketch constraints (the only route to dimension generated geometry in V5) |
| `catia_drawing_list_dimensions` | List a view's dimensions with values and status |
| `catia_drawing_list_view_geometry` | List a view's manually drawn 2D geometry (generated curves are not exposed by CATIA) |
| `catia_drawing_add_dimension` | Add a dimension between manually drawn 2D elements |

### Knowledgeware Tools (5)
| Tool | Description |
|------|-------------|
| `catia_create_parameter` | Create or set a user parameter (length, angle, real, integer, string, boolean) |
| `catia_set_formula` | Create or update a formula driving a parameter |
| `catia_list_relations` | List formulas, design tables, rules and checks |
| `catia_delete_relation` | Delete a relation by name |
| `catia_create_design_table` | Create a design table from a sheet and associate parameters |

### Kinematics Tools (4)

Requires the **DMU Kinematics license**. Live-verified on V5-6R2020 (B30).

| Tool | Purpose | Preconditions |
|---|---|---|
| `catia_kin_create_revolute_joint` | Create a revolute joint between two components, with an optional angle command | Both parts contain the same standalone wireframe axis line in a geometrical set (for example `KinGeo/Line.1`), normal to the chosen origin plane. Sketch-embedded elements are rejected by CATIA |
| `catia_kin_create_prismatic_joint` | Create a prismatic joint between two components, with an optional length command (`CATKinLengthCmd`) | Both parts contain the same standalone wireframe axis line in a geometrical set (for example `KinGeo/Line.1`), lying in (or parallel to) the chosen origin plane. Sketch-embedded elements are rejected by CATIA |
| `catia_kin_get_mechanism_info` | List mechanisms, joints, commands, degrees of freedom and the fixed part | An assembly with DMU mechanisms. Read-only |
| `catia_kin_drive_mechanism` | Drive the mechanism to a target angle (deg) or length (mm) and return the read-back value | Exactly one command in the mechanism |

![Mechanism driven to 90 degrees](docs/images/kinematics_assembly_90deg.png)

### Diagnostics (1)
| Tool | Description |
|------|-------------|
| `catia_diagnose` | Report CATIA version/release/SP and probe which automation APIs this installation exposes. Run it first when tools fail with UNSUPPORTED_CAPABILITY, and paste its output in compatibility reports |

## Live smoke test

`scripts/live_smoke_test.py` drives a running CATIA through the same path a
client uses (router, schema validation, connection check) and compares what
CATIA measures with closed-form values, so a tool that returns OK without
changing the model counts as a failure. It builds a box, pads, pockets, patterns,
drills, fillets, edits a parameter, exports, saves and assembles, all in
documents it creates itself. Beyond that core run it covers the sketch tools
(line, arc, spline, constraints), chamfer, shell, thickness, mirror, shaft and
groove, rectangular and user patterns, bodies with Boolean add/remove, split
and delete, parameters and formulas, and assembly move and offset constraints.
A step marked `known` names a problem that is understood but not fixed: its
failure is listed as KNOWN and does not fail the run, and it shows as PASS the
day it is fixed. `--quick` skips the extended part.

```bash
python scripts/live_smoke_test.py                  # refuses to start if documents are open
python scripts/live_smoke_test.py --allow-open-docs   # leaves those documents alone
python scripts/live_smoke_test.py --with-gsd --with-drawing
```

- It never closes anything unless you pass `--close-created`, and then only the
  documents it created. Without that flag the documents it made stay open and are
  listed at the end.
- Output files and `smoke_report.json` (steps, timings, `catia_diagnose` output)
  go to `smoke_out/`, which is git-ignored. Attach the report to a compatibility
  issue.
- Do not touch CATIA while it runs: most tools act on the active document.

## Troubleshooting

### Structured tool errors and cancellation

Errors returned by the server boundary for all tools now set MCP
`isError=true` and include `structuredContent` with `ok=false`, `code`,
`message`, `operation_id`, `tool`, `data`, `effects`, `diagnostics`, `warnings`
and `recovery`. The text content contains the same JSON. Clients should inspect
`isError` and the error code rather than matching a plain-text error phrase.
Successful responses stay plain text. Input schemas only gained optional
arguments (`overwrite`, `discard_changes`, `reverse`); nothing that was required
before changed.

An ordinary exception, including `ValueError`, does not block the next call.
Cancelling a request does not cancel its COM operation: the STA worker finishes
that operation before running queued calls. Cancellation does not prove rollback.
A modal dialog can still block the worker; resolve it in CATIA before continuing.
The two dialogs behind most freezes no longer open: "overwrite this file?" and
"save changes before closing?" (see the codes below). See
[runtime behavior and recovery](docs/server-runtime.md).

| `code` | Meaning | `effects.modified` |
|---|---|---|
| `INVALID_ARGUMENT` | The input does not match the tool's schema | `false` |
| `UNKNOWN_TOOL` / `READ_ONLY_MODE` | No such tool, or it is not exposed in read-only mode | `false` |
| `FILE_EXISTS` | An export, screenshot or Save As would replace a file; pass `overwrite=true` to allow it | `false` |
| `FILE_NOT_FOUND` | `catia_open_document` was given a path that does not exist | `false` |
| `UNSAVED_CHANGES` | The document being closed has unsaved changes; pass `save=true` or `discard_changes=true` | `false` |
| `UNSUPPORTED_CAPABILITY` | A CATIA automation method did not resolve (see the `gen_py` cache entry below) | unknown |
| `COM_ERROR` | CATIA rejected the call | `false` if it failed while connecting, otherwise unknown: inspect the model |

A tool can also succeed as a call and still report that it did nothing. Every
modeling tool (pad, pocket, shaft, groove, hole, fillet, chamfer, shell, thickness,
draft, mirror, split, the three patterns and the Booleans) measures the body's volume
before and after and appends it: `Volume 72000.0 -> 72392.7 mm3 (+392.7)`. A result
that starts with `FEATURE_NO_EFFECT` means the feature is in the tree but the volume
did not change (a pad whose profile lies inside the solid, a mirror of a body that is
already symmetric, a hole drilled out of the material). Treat that as a failure and
delete the feature. A pad that removes material, or a groove that adds it, carries a
`WARNING`. When the volume cannot be measured (the first feature of a part) the result
is left as it was.

### "AttributeError" on methods that should exist (AddNewPad, etc.)
A stale pywin32 COM cache is the most common cause, confirmed in the field:
methods that genuinely exist stop resolving. Delete the generated bindings
cache and restart the server:
```
%LOCALAPPDATA%\Temp\gen_py\        (or %TEMP%\gen_py\)
```
Close CATIA and the MCP server first, delete the whole `gen_py` folder, then
restart. Run `catia_diagnose` to verify which APIs resolve afterwards.

### "pywin32 is not installed"
```bash
pip install pywin32
```
This server requires Windows. It will not work on macOS or Linux.

### "Failed to connect to CATIA V5"
1. Make sure CATIA V5 is running
2. Register CATIA as COM server: navigate to `C:\Program Files\Dassault Systemes\B<version>\<os>\code\bin\` and run `cnext.exe /regserver`
3. Check that no modal dialog is blocking CATIA

### "No active document"
Create or open a document first using `catia_new_part` or `catia_open_document`.

### COM ByRef array limitations
Some measurement methods may not work with late binding. If you encounter issues, try using `pycatia` as an alternative backend (contribution welcome).

## Contributing

This project is open-source. See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. Contributions welcome:

- **Drafting** extras: frames and title-block generators, BOM automation
- **pycatia backend** as alternative to raw win32com
- **Tests** with COM mocking
- **3DEXPERIENCE** CATIA support

## Services and support

The server is free and MIT licensed. If your company runs CATIA V5 and
wants to go further, the maintainer is available for paid work:

- **Custom tools**: new MCP tools for your workflows (drawing frames and
  title blocks, BOM automation, Knowledgeware templates, batch exports).
- **Macro modernization**: turning legacy VBA/CATScript macros into
  agent-callable tools, or auditing them before migration.
- **Pilot and training**: a one-day workshop on agent-driven CATIA
  automation, followed by a pilot on one of your real parts.
- **Priority support**: a dedicated channel and response times for teams
  running the server in production.

Contact: open a discussion on GitHub, join the
[Discord](https://discord.gg/S6Yq6kFaa), or reach the maintainer on
[LinkedIn](https://www.linkedin.com/in/adam-m-hamdi/). Sponsorship
through GitHub Sponsors keeps the free version maintained.

## License

MIT

## Credits

Inspired by:
- [SolidWorks-MCP](https://github.com/Sam-Of-The-Arth/SolidWorks-MCP)
- [freecad-mcp](https://github.com/contextform/freecad-mcp)
- [abaqus-mcp-server](https://github.com/jianzhichun/abaqus-mcp-server)
- [pycatia](https://github.com/evereux/pycatia)
