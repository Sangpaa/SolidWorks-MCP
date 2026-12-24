# Changelog

All notable changes to this project are documented here. This project follows
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added (design checks; described on demand, group `design_checks`)
- `check_assembly_order`: takes an assembly apart along straight lines: an
  order, groups that only leave together, parts locked in and by what, and
  room for screws with their key. Snap rings open.
- `check_fasteners`: thread engagement, room below the tip, holes out of line,
  preload and pressure under the head of every screw.
- `check_machinability`: set-ups for 3-axis milling, faces no tool reaches,
  sharp inner corners, thin and long tools, deep holes, thin walls.
- `tolerance_stack`: worst case and root-sum-square of a chain of dimensions,
  with ISO 286 fits or the tolerances in the model.
- `export_robot_model`: MuJoCo or URDF with joints from the mates, masses and
  inertias from SolidWorks, and closed loops as constraints (MuJoCo).

### Added (58 tools; what came from other servers is in THIRD_PARTY.md)
- Working drawings: `new_drawing` (views at the largest standard scale that
  fits, first or third angle), section, detail and projected views, dimensions,
  tolerances and fits, datums, feature control frames, surface finish, notes,
  centre marks, parts list with balloons, sheets; `read_drawing` lists what is
  wrong with a sheet.
- Sheet metal: `add_base_flange`, `add_edge_flange`, `add_sketched_bend`,
  `flatten_sheet`, `export_flat_pattern`.
- Shapes and checks: `add_draft`, `add_dome`, `cut_revolved_profile`,
  `add_helix`, `sweep_along`, `scale_bodies`, `move_bodies`, `delete_bodies`,
  `save_body`, `delete_faces`, `add_cosmetic_thread`, `add_coordinate_system`,
  `section_properties`, `check_geometry`, `analyze_draft`.
- Assemblies: `set_component_state`, `pattern_components`, `mirror_components`,
  `explode_view`, `pack_and_go`.
- Custom properties, configurations, `rename_feature`, `group_features`,
  `roll_back`.
- `lookup_api`, `import_dxf_sketch`, `set_document_units`, `export_files`,
  `run_macro`.
- These 58 are not on the tool list, where each description costs context in
  every session: `more_tools` names them and describes those asked for, `batch`
  runs them. `SOLIDWORKS_MCP_LIST` (`all`, or groups) lists them as usual.

### Changed (drawings)
- A drawing's window keeps redrawing during a call: with it held still
  SolidWorks took no dimensions or centre marks.

### Added (Simulation: assembled groups, member stress)
- `combine_parts`: copies parts at their assembly transforms into one
  multi-body part, for a study of a bolted group. Sources stay read-only.
- `find_contact_faces`: the faces of the current part that touch given
  neighbours (coplanar planes, coaxial cylinders), i.e. where to fix and load.
- `run_static_study` reports `member_stress`: per body the peak, 99.9 % and
  99 % surface von Mises without nodes on fixed, loaded, bolted or
  body-to-body contact faces. The overall peak sat on a bonded edge in most
  assembled groups and could not be used to compare two designs.
- Bodies with no touching path to a held face are listed as `loose_bodies`, and
  named when the solve fails; error 24 says what to try first.

### Changed (Simulation: speed)
- Stresses are read once, 25 faces a call, for the peak's face, the bodies and
  the members, not once for each.
- `check_reaction="auto"` (new default) skips the reaction above 60,000 nodes;
  a load whose faces carry no stress fails the study.
- `plots`: 'last' (default, finest mesh), 'all' or 'none'.

### Tests
- `-m smoke`: 21 integration tests, one or more per tool family.

### Fixed (mate errors on SOLIDWORKS 2021)
- SW 2021 flags a failing mate with code 51, whether it fights another mate or
  lost its face, where later versions give 46 or 48. `list_components`,
  `rebuild` and `check_motion` now tell the two apart by the mate's references.
- `add_mate` names the mate an over-defining one contradicts there too:
  AddMate5 reported no error, so only the measured angle was given.
- Tests: mate names in any SolidWorks language, server replies read as UTF-8,
  a blank screenshot judged by its pixels instead of the file size.

### Added (Simulation: peak location)
- `stress_peak_face` per study and `peak_face` per body name the faces that
  hold the peak node, so singular peaks (fixture, load, contact edges) can be
  told from real stress raisers. ICWMesh.GetNodeLocation answered "Parameter
  not optional" to every call form on SW 2021 SP4, so faces are found by
  reading nodal stresses face by face.
- Face selection runs with CommandInProgress set: resolving six bolts'
  clamped faces right after a restart took 23 s, now ~2 s.

### Changed (Simulation: speed)
- The analysis document is reused across calls while the same SolidWorks runs
  and the source file is unchanged (sha256): no restart and no add-in load,
  146 s -> 61 s for a 133,000-node study. Earlier studies in it are deleted
  after their results were delivered; `workspace` in the report says
  whether it was reused.
- `check_reaction` ("first" default, "all", "none"): the fixture-reaction
  check took 25-30 s per mesh. Reports carry `timing` per call and per mesh.

### Added (Simulation: solver and local mesh controls)
- `run_static_study(solver=...)` sets SolverType ("auto", "ffeplus",
  "direct_sparse", "intel") and reads it back; each mesh reports its solver.
- `mesh_controls=[{faces, size_mm, ratio}]` applies a local element size on
  faces before meshing, one size or one per mesh size, read back (size,
  ratio, face count) before solving; each mesh reports its controls.

### Added (Simulation: bolts)
- `run_static_study(contact="no_penetration", bolts=[...], bolt_friction=mu)`:
  screw connectors (head on the clearance hole's far edge, thread on the
  coaxial tapped hole; diameters, axial preload, E, nu, distributed or rigid
  coupling, all read back before the solver starts) and a local
  no-penetration contact between the clamped planar faces, optionally with
  friction. Each mesh reports every bolt's connector forces.

### Fixed (Simulation: face indices on multi-body parts)
- `'#k'` and `list_faces` count bodies in name order. SolidWorks listed the
  two bodies of one part in opposite orders in two SaveAs copies, so a study
  fixed and loaded faces of the wrong body (the reaction still balanced).

### Added (Simulation: multi-body parts)
- `run_static_study(body_materials={body: material})` solves a part with several solid bodies (bonded by Simulation's global contact) and reports each body's peak von Mises and safety factor against its own yield; `'#k'` and `list_faces` count faces over all bodies.
- Per-body stresses are read 25 faces per `GetStressForEntities2` call: 262 faces in one call made SolidWorks 2021 SP4 exit (RPC failed) twice.

### Fixed (Simulation: loads lost after the first document)
- Measured on SOLIDWORKS 2021 SP4: once Simulation has run a study in one
  document, a static study in any other document of the same SolidWorks
  session loses its remote loads (STAR.exe "no load applied", RunAnalysis
  24) or throws while meshing. `run_static_study` now restarts SolidWorks
  first when this SolidWorks already ran the solver (the source part is
  reopened as the current part; `restarted_solidworks` in the result), and
  refuses with the reason while another document is unsaved.
- Before solving, low commit memory held by SolidWorks is freed by the same
  restart; low commit held by other programs stops the call before the solver
  starts ("cannot write temporary file" dialogs appeared at 4-6 GB left).
- Studies now solve in `%TEMP%\solidworks_mcp_sim` and the finished folder
  is copied to output_dir (paths in the report and summaries rewritten,
  `solved_in` names the work folder). With results under a project folder on
  the Desktop the result database was unavailable in 2 of 4 runs; 0 of 4
  failed after this change.
- A server that starts after SolidWorks counts an already loaded Simulation
  add-in as "solver already used" and restarts SolidWorks first.

### Added (automatic restart)
- `scripts/set_pagefile.ps1` (run as administrator, then reboot) sets a fixed
  32-64 GB page file: the memory SolidWorks keeps committed is mostly not in
  RAM, so page file backs it at the cost of disk space only and the commit
  limit stops being the ceiling.
- After a tool call, when less than 6 GB or 12 % of the commit limit is left
  and SolidWorks holds at least 40 % of the commit in use, the server restarts
  SolidWorks by itself if no document is unsaved; the result carries
  `auto_restart` (reopened documents, memory before and after). With unsaved
  documents it adds `memory_warning` and the refusal reason instead. At most
  once in 10 minutes; not after restart_solidworks, get_status or the dialog
  tools; `SOLIDWORKS_MCP_AUTO_RESTART=0` turns it off.
- Measured why the commit grows (2026-12-18, SOLIDWORKS 2021): memory freed
  inside SolidWorks goes back to its own heap, not to Windows, so the commit
  stays at its high-water mark; on top of that each open/close of a
  171-document assembly left about 0.09 GB, a small part 0.02 GB, a new part
  0.04 GB. Python COM references held by run_python made no difference.

### Fixed (memory)
- Found what grows SolidWorks' memory: in a fresh SolidWorks (3.1 GB),
  rendering 89 frames of the 200-document WalkON v4 assembly (components
  moved, two screenshots a frame) grew its committed memory to 22.4 GB in
  12 minutes and left 1.6 GB of the system's commit. Moving and redrawing
  grew nothing measurable; each screenshot did, through its four document
  SetUserPreferenceToggle calls for the plane/axis display (also when they set
  the value it already had), never given back. `screenshot` now changes the
  toggles only when they are on: the same render grew 3-4 MB a frame instead
  of 144-174 MB, and ran 15 % faster.
- `get_status` lists `memory.growth_by_tool`: how much each tool grew
  SolidWorks' committed memory over the session, biggest first.
- `restart_solidworks(discard_unsaved=True)` restarts even with unsaved
  changes (they are lost); read-only documents never block a restart.

### Added (memory)
- Measured after a session that showed "Windows resources are very low"
  twice: SolidWorks held 34 GB committed (allocations of 1-4 GB, 3.2 GB in
  RAM) and 2.6 GB of a 49.8 GB commit limit was left, while GDI and USER
  objects stayed near 2,000 of 10,000 and closing documents gave back
  0.1-0.2 GB. The commit limit is the inferred cause; which operation
  committed the memory is not yet known.
- `get_status` reports `memory` (SolidWorks committed and in RAM, system
  commit free and limit, `low`). Every tool result carries `memory_warning`
  when less than 6 GB or 12 % of the commit limit is left; it advises a
  restart only when SolidWorks holds at least 40 % of the commit in use.
- `restart_solidworks` quits SolidWorks, starts it again and reopens the
  documents that were open in windows (read-only ones read-only), the active
  one in front. It is refused while any document has unsaved changes or was
  never saved, and starts SolidWorks outside the server's job so it outlives
  the server.

### Added (document limit)
- At most 8 documents may be open in SolidWorks windows at once
  (`SOLIDWORKS_MCP_MAX_OPEN_DOCUMENTS`; 0 turns it off). `new_part`,
  `new_assembly`, `open_part` and `open_assembly` refuse to open one more and
  list the open ones; nothing is closed for the user. A file already open in
  a window passes. Parts an assembly loaded are hidden documents and do not
  count. `list_documents` reports `windows` and `window_limit`.
- `insert_component` closes the window its silent open made, so inserting
  parts adds no windows. The part stays loaded, hidden, and the component
  stays resolved (checked on SOLIDWORKS 2021).
- Not covered: documents opened from `run_python`.

### Fixed
- `check_interference(components=[...])` reported pairs outside the list.
  `SetComponentsAndTransforms` returned true and SolidWorks still returned
  every pair of the assembly (33 pairs from a list of 4 components in a
  70-component assembly). The report is now filtered to pairs whose components
  all lie in the list; a sub-assembly includes its parts. The check is not
  faster with a list any more, because SolidWorks never narrowed it.
- `check_interference` no longer moves components or checks stale positions.
  SolidWorks' interference manager left every top-level component of a
  21-component assembly (with a sub-assembly) moved after `Done()`. With a
  component list and `SetComponentsAndTransforms(list, None)`, the next call
  checked the parts where the previous one had left them: a hip actuator was
  reported 285 cm3 inside a stair it did not touch, and feet standing on the
  treads were reported clear. The current transforms are now passed explicitly,
  and every top-level component is put back afterwards. The two-block
  regression tests pass on both the old and the new code. The fault was
  reproduced only in the larger assembly.
- 'The interface is unknown' (RPC_S_UNKNOWN_IF, -2147023179) from a stale
  SolidWorks link or current document is now treated like the other
  gone-link errors: the server forgets the document, or reconnects, instead of
  failing every later tool call until the MCP server is reconnected by hand.

### Merged
- Upstream hjbaard/SolidWorks-MCP 0.22.0 – 0.22.2 (below). `restart_solidworks`
  gives the "input dimension value" option back before it quits and switches it
  off again in the new SolidWorks for the rest of the call.
- Upstream hjbaard/SolidWorks-MCP 0.16.2 – 0.21.0 (below), with this fork's
  changes kept: read-only tools neither activate their document (upstream)
  nor take the history snapshot (fork); `list_components` keeps `state`,
  `hidden` and `boxes=False` and gains upstream's `problem`;
  `check_interference(components=...)` stays.

### Added (batch)
- `batch(steps, stop_on_error=True, detail="last")` runs several tools in one
  call, in order. Measured on a two-day modelling session: a single tool call
  took 0.5-1.7 s in SolidWorks (opening a part 3.2 s), while the agent's turn
  between calls averaged 13.6 s. Several calls sent in one message do run in
  one turn, but none of them stops when an earlier one fails (a save after a
  failed edit); batch stops at the first failure and lists the documents still
  open. A step held by a modal dialog reports call_on_hold. Intermediate
  results are compacted to volume and bounding box; a 7-step part (new, box,
  plane, sketch+extrude, dimension, save, close) ran in 3.7 s.

### Fixed (dialogs of helper processes)
- `list_dialogs`, `answer_dialog` and the dialog watch of every call now see the
  dialogs of SolidWorks' helper processes (its descendants and programs from
  its install folder), named by `process`. Seen: the Simulation solver
  `STAR.exe` showed "No load applied to the problem" in a message box of its
  own; SolidWorks' window stayed enabled, so `RunAnalysis` hung for minutes,
  reported "no modal dialog, idle", and `list_dialogs` showed nothing. A
  helper's message box (buttons, no progress bar) counts as blocking; the
  solver's status window does not.
- The text of Edit controls in another process's dialog is read (the solver
  puts its message in one), and `answer_dialog` presses only visible buttons.

### Docs
- Guide section 9: driving SOLIDWORKS Simulation from `run_python` (makepy
  wrapper out of step with the add-in, `AddForce3` making a zero force and the
  pressure-pad workaround, mesh/education notices, reading results).
- Guide: "Windows resources are very low" with ~40 documents open; close all and
  reopen the working document.

### Fixed (runaway scripts and restarts)
- A `run_python` script that never ends no longer holds the server forever.
  Its own lines are watched (library and COM code are not traced): it stops
  with an error naming the line after `time_limit_s` (default 600), when the
  server's memory grows by more than `memory_limit_mb` (default 4096), or on
  the new `stop_python` tool, which answers while the COM thread is busy.
  Seen: a sub-feature walk that looped grew the server to 24 GB and the
  system commit to 70.6 of 72.6 GB while every call reported SolidWorks busy.
- A call that outlives its timeout now says who is working. The COM thread's
  place is sampled at every poll and SolidWorks' CPU time is read: "the server
  is running the run_python script (line N)", "waiting on SolidWorks, which is
  idle: it may be hung", or, as before, "SolidWorks is still working". Before,
  every timeout blamed a large rebuild in SolidWorks.
- After SolidWorks was restarted, `run_python` kept `sw` (and every cached
  object) of the old instance and failed with "The RPC server is unavailable"
  while the other tools had reconnected. `sw`, `mod` and `model` are refreshed
  on every call, and the namespace is cleared, with a note, when the link
  changed.
- A current document that was closed (in SolidWorks or by a script) is
  dropped before the next tool runs. Its object answered every call with
  "disconnected from its clients", which failed even `open_part`.
- Tools that need a document (`rebuild`, `list_features`, ...) adopt
  SolidWorks' active document when none is current, as `run_python` already
  did, instead of failing with "No active document" while an assembly is open.

### Changed (2)
- About 10x faster object access in large assemblies, with identical results.
  Measured on 2033 components, 212 mates, SOLIDWORKS 2021:

  | Operation | Before | After |
  |---|---|---|
  | Walking all components, names and transforms | 7.9 s | 0.8 s |
  | 39,109 faces with their normals | 87.6 s | 8.2 s |
  | `get_assembly_bounding_box` | 14.8 s | 4.5 s |
  | `list_components` with boxes | 15.2 s | 3.3 s |
  | `list_components` without boxes | 2.4 s | 0.8 s |

  - Components, features, bodies, faces, edges, vertices, entities, mates,
    mate entities and math transforms are wrapped without a QueryInterface.
    That is one cross-process round trip (~1.5 ms) per object saved; these
    objects answer every call on the IDispatch they come with (verified,
    identical results). Documents are still QueryInterface'd, because
    IModelDoc2, IPartDoc and IAssemblyDoc give 539 dispids different
    meanings. `SOLIDWORKS_MCP_ALWAYS_QI=1` restores the old behaviour.
  - Properties (`Transform2`) and methods returning arrays (`GetFaces`,
    `GetBodies2`) now wrap their results the fast way too. Before, every
    array element went through two type-info requests that fail.
- `run_python` makes SolidWorks' active document current when there is none
  (after a server restart), so session helpers work.
- The guide has a section on large assemblies: which tools to start with,
  `run_python` recipes for snapshots, moved components and mate error
  messages, and rebuilds.

### Added
- A modal dialog in SolidWorks no longer stalls a call until the 120 s
  timeout. While a call runs, the server watches SolidWorks' windows over
  Win32. A call held by a modal dialog fails within about 2 s, naming the
  dialog's title, text and buttons. Calls made meanwhile are refused at
  once, so they do not queue up behind it.
- `list_dialogs` shows SolidWorks' open dialogs. `answer_dialog(button)`
  presses one and returns the result of the call it held. Neither tool uses
  COM, so both work while the COM thread is blocked.
- `run_python` runs code on the server's own SolidWorks connection, for
  work no tool covers (mate errors, components inside sub-assemblies, custom
  checks). Its variables persist between calls. Its COM calls run with
  CommandInProgress, about 25x faster than in a separate script.

### Changed
- Faster tool calls. Read-only tools went from about 0.45 s to 0.03–0.15 s
  on a small part (`get_bounding_box` 448 → 30 ms, `list_faces` 474 → 59 ms).
  Modelling tools are about 25% faster (`add_box` 2.0 → 1.5 s).
  - The generated wrappers no longer ask SolidWorks for type info on every
    object it returns. SolidWorks fails that call anyway; each attempt cost
    a round trip of about 10 ms.
  - Re-wrapping an object as the interface it already has skips the
    QueryInterface call.
  - Read-only tools skip the history snapshot taken for rolling back a
    failed call.
  - The snapshot itself now runs after CommandInProgress is set.
- Large assemblies (measured on 2000 components, 212 mates):
  - Setting a dimension in an assembly (a joint angle in `set_dimension` or
    `check_motion`) rebuilds with EditRebuild3 instead of ForceRebuild3:
    0.7 s instead of 20 s.
  - `measure_distance` between two sub-assemblies measures their parts
    nearest boxes first. It stops once no pair can come closer, so a few
    IMeasure calls replace one per pair of parts.
  - Tight boxes find each side's extreme among only the bodies whose loose
    box reaches that far. `get_assembly_bounding_box` went from 24 s to 18 s
    with the same box.
  - `check_interference(components=[...])` checks only those components
    among themselves. The whole assembly took 70 s.
  - `list_components(boxes=False)` lists components and mates without
    boxes: 2.9 s.
- `list_components` gives each component's `state` (resolved / lightweight
  / suppressed) and whether it is `hidden`.
- Measuring tools resolve a lightweight component first instead of failing.
  `list_components` gives a lightweight component no box rather than
  failing the whole listing.

## [0.22.2] — 2026-12-23

### Changed
- `close_part` without a current document refuses and closes nothing. It used
  to close SOLIDWORKS' active document when that had no unsaved changes, which
  could be a person's or another session's. To close a document the server did
  not open, make it current with `activate_document` first.

### Fixed
- `open_part` on a STEP or IGES file that holds an assembly could hang on a
  "New SOLIDWORKS Document" dialog (seen on SOLIDWORKS 2027). Such a file is
  now loaded with 3D Interconnect off, and refused as before with the tool
  that does open it. Thanks to @Stef33fr for the report that led here (#40).

## [0.22.1] — 2026-12-22

### Fixed
- A STEP, IGES or Parasolid part could not be imported on SOLIDWORKS 2019
  with 3D Interconnect on, its default ("error 1, no reason given"). A
  refused part import is tried once more with it off; the setting is put
  back afterwards. Thanks to @JnLData for the cause and the patch (#29).
- Threads work after an upgrade that left the Thread Profiles location at
  an older release's folder, now gone, as SOLIDWORKS 2027 does: the library
  is found in the running release's own folder. The setting itself stays
  as it was.

## [0.22.0] — 2026-12-06

Tested on SOLIDWORKS 2027 SP0: the full test suite passes there.

### Changed
- SOLIDWORKS' "input dimension value" option is switched off only while a
  tool call runs, and put back to what it was when the call ends, also when
  it failed. It used to be switched off when the server attached and left off
  for good, so a person working in the same SOLIDWORKS lost their setting. It
  is a SOLIDWORKS-wide option: a call that attaches (or attaches again after a
  restart) switches it off too, so no dimension waits on the popup.
  With several servers on one SOLIDWORKS, one could switch it back on while
  another is in the middle of a call: set `SOLIDWORKS_MCP_KEEP_DIM_INPUT_OFF=1`
  to keep the previous behaviour (off when the server attaches, left off).

### Fixed
- A thread library that is not found names the folder SolidWorks searched,
  and says when it does not exist: after an upgrade to SOLIDWORKS 2027 the
  Thread Profiles location still named the 2026 folder, which was gone.
- `cut_profile_through_plane(..., keep_inside=True)` failed on SOLIDWORKS
  2027, which refuses a flipped cut through all. It now cuts mid-plane,
  deeper than the whole part, which keeps the same shape; the cut has a
  depth a person can see.

## [0.21.0] — 2026-11-18

### Changed
- A tool call that had to make its document SOLIDWORKS' active one (to
  sketch, add a feature, export or take a screenshot while another document
  was in front) brings that other document back to the front when it is done,
  also when the call failed. A person or another session working in the same
  SOLIDWORKS finds the window they were in. A call whose document was in front
  already switches nothing. `activate_document` keeps its document in front,
  as asked; `new_part`, `open_part` and the like leave the new document in front.

## [0.20.0] — 2026-11-13

### Changed
- Tools that only read the current document (list_features, list_dimensions,
  read_sketch, list_equations, list_faces, list_edges, list_bodies,
  get_mass_properties, get_bounding_box, check_printability, list_components,
  check_interference, measure_distance, get_assembly_bounding_box) no longer
  make it SOLIDWORKS' active document first. A person or another session
  working in the same SOLIDWORKS keeps the window they are in. Sketching,
  features, exports and screenshots still activate it.
  `measure_distance` to an axis does too: it draws a temporary sketch line.
  The history snapshot every tool call takes, to undo a failed call, reads
  without activating too: it brought the part to the front on every call.
  A read still keeps its document's view still while it works, the guard
  against SOLIDWORKS 2026 SP4.0's random crash in its user interface.

### Fixed
- `make_drawing` could not place the isometric view on a SOLIDWORKS in
  another language: it asked for the view named `*Isometric`, which a
  French SOLIDWORKS calls `*Isométrique`. It now picks the standard view
  that looks isometric, whatever its name.

## [0.19.0] — 2026-11-04

### Changed
- The guide shows how to make features follow each other: tie a hole to
  its block with an equation, so it stays centred or a fixed distance from
  an edge when the block grows.

### Added
- `add_hole_on_face(..., from_edges=True)` and `add_boss_on_face(...,
  from_edges=True)` dimension the centre from the face's nearest straight
  edges instead of the origin, so the hole or boss keeps its distance to
  them when the part changes, as a person would draw it. `measured_from`
  names the edges.

## [0.18.0] — 2026-11-03

### Changed
- The Z-up template message and the README say how to get Y-up parts:
  choosing Y-up in the New Document dialog is not used for parts made
  through the API, so save a Y-up part as a part template and set that
  file as the default part template.
- The connect-time instructions gain a "Design intent" section: plan the
  feature tree first, change a shape where it is made instead of stacking
  bodies and cuts at the end of the tree, extrude details up to the surface
  they meet, stop and say so when an operation is missing or refused, and
  measure what a hand calculation cannot judge.

### Added
- `loft_sketches(sketches)` lofts through closed sketches on any planes,
  in order (add_plane, then add_sketch on it, or a person's sketches), so a
  loft can run in any direction; add_lofted_solid stacks only along +Z.
- `reorder_feature` moves the reference planes and axes a feature is
  built on along with it (`moved_along`): a plane made at the end of the
  tree would not move earlier, because the axis and plane it stood on came
  after the place.

### Fixed
- `slice_mesh` failed with "No running SolidWorks found" while SolidWorks
  was gone, though it only reads an STL or 3MF. It now runs without
  SolidWorks.

## [0.17.0] — 2026-10-28

### Added
- `check_printability` finds where a print starts in the air, also where
  no face leans past the overhang limit. `islands`: a point, edge or patch
  lower than all around it with nothing beneath (a V's point between
  steep sides). `unsupported_edges`: stretches of an edge the material
  rises from with air right below, such as the ends of a chamfered pad's
  edge that rests on a tube only in the middle. Each comes with its
  height above the bed, where it is and its faces.
- `list_dimensions(contains=...)` keeps the dimensions whose name or
  feature holds the text: on a part of hundreds of features the full list
  was too long to read back.
- `cut_profile_through_plane` and `add_extruded_profile_on_plane` also
  take the points as [u, v] in the plane's own frame, as `add_sketch` does.
- `add_shell` opens several faces at once: a list of directions and
  list_faces indexes (`["+z", "#5"]`). Shell before cutting openings: a
  shell after them puts a wall along every cut edge.
- `replace_component(name, path)` puts another file in a component's
  place, keeping its position and, where they find their faces, its mates.
  `list_components` gives a component that shows no geometry a `problem`:
  a part made anew under the same path vanished from its assembly.
- `set_dimension` names the features that fail since the change in
  `broken_features` (a later cut now off the part, a split whose bodies
  moved), with their error.

### Fixed
- [u, v] points given where [x, y, z] were expected took SolidWorks down.
  The points' shape is now checked before any sketch opens.
- The wall-thickness check of `check_printability` could run past the
  120 s a call may take (24064 rays took 151 s on a small part), and the
  agent got no result. It now stops after a minute with the rays spread
  over all faces, and `rays` says how many it measured.
- A STEP, IGES or Parasolid import over 30 MB is refused unless
  `allow_large=True`: a 77 MB STEP ran past the 2 minutes a call may take
  and kept SolidWorks busy, with popups.

## [0.16.3] — 2026-10-27

### Fixed
- `set_material` refused the English material names ('6061 Alloy', 'AISI
  1020') on a SolidWorks in another language, whose database names its
  materials in that language. An English name is now found there by its
  material id, which is the same in every language; the localized name
  still works too. A name that is not found gets the closest names in
  the error.

## [0.16.2] — 2026-10-27

### Fixed
- `screenshot` saved a blank, all-white image (about 1 kB) while it
  reported success, since 0.16.0: the view kept still against the
  SOLIDWORKS 2026 SP4.0 crash was stilled again just before the picture
  was written. The view now draws for the whole screenshot; every other
  tool stays still. A test now checks that the picture holds the part.

## [0.16.1] — 2026-10-15

### Changed
- A part from a Z-up template (an option since SOLIDWORKS 2025) is refused
  with a message that names the Z-up template and how to make new parts
  Y-up, instead of "The part has no front plane ... Is its template
  unusual?". The tools build in SolidWorks' standard Y-up frame.

### Fixed
- The `add_swept_profile` docs gave the profile's axes wrong: on the Right
  plane u runs along world -Z and v along +Y, not +Y and +Z. An
  off-centre profile landed elsewhere than the docs said; a test now pins
  where it lands.

## [0.16.0] — 2026-10-10

### Fixed
- SOLIDWORKS 2026 SP4.0 crashed at random while a tool sketched, mostly at
  the first sketch (an access violation in its user interface, slduiu.dll).
  Every tool call now keeps SolidWorks' window still while it works: no
  view, feature tree or sketch redraws until it is done, together with
  CommandInProgress. In hundreds of tool calls since, it did not crash. The
  selftest runs its checks the same way.
- With a part template that holds its planes in another order, every part
  came out turned and the tools that look for a face by direction missed
  it. The Front, Top and Right planes are now found by where they lie, not
  by their place in the tree.

## [0.15.0] — 2026-10-09

### Added
- `add_chamfer(angle_deg=60, from_face="-z")` chamfers at another angle than
  45 degrees: the distance runs along the named face and the angle is
  measured from it, round an arc too (a cone). SolidWorks picks one of an
  edge's two faces by itself; the chamfer is checked and turned round when
  it took the other.
- `set_appearance(rgb, transparency, component)` colours the current part,
  or one component in an assembly (the part file keeps its own colour), and
  makes it see-through or solid again.

### Fixed
- An assembly left editing one of its parts (a double click in SolidWorks)
  showed every other component see-through, and `insert_component` failed
  with "AddComponent5 returned None". Every tool now edits the assembly as a
  whole again first.
- A fillet refused on an edge that "fails even alone" said nothing about how
  large a round would fit; the refusal now names the largest radius each
  such edge takes (to 0.01 mm), found by trial.

## [0.14.0] — 2026-10-09

### Added
- `reorder_feature(name, before)` moves a feature, with its sketch, before
  another one: a boss added last fills the holes cut before it, and moved
  before them it is cut through again. It refuses, naming the feature it
  depends on, when that would come after it.
- `delete_feature(dry_run=True)` lists what a delete would take along
  (`would_delete`) and leaves the part as it is.
- `extrude_sketch(up_to="@x,y,z")` ends on the face through that point. Up
  to next fails when a side of the profile lies on a face of the part (a
  strip against a boss); its refusal now says so and names a point on the
  face ahead to end on instead.
- An angle mate's dimension turns its joint below 0 in `set_dimension`,
  `check_motion` and `swept_region`: -30 is 30 the other way from 0. Past
  180 it already turned on; a joint of -35..115 needs no face pair picked
  to keep it inside 0..180 any more.

### Changed
- STL exports keep the part's or assembly's own coordinates, also one file
  per component, where SolidWorks moved them into positive space; the
  result names the `frame`. A mesh measured back now lines up with the
  model, and slicers place the part on the bed anyway.

### Fixed
- `delete_feature` named only the features built directly on the one to
  delete, while `with_children=True` also took what was built on those; the
  refusal now names everything that goes.
- A STEP import that SolidWorks refused ("error 1") could leave the parts it
  had made open, hidden and unsaved; a failed or refused import now closes
  every document it opened.
- SolidWorks now and then ignores a dimension's new value at random (about
  1 in 25 on a fresh part), so `set_dimension` refused a plain value and
  `check_motion` stopped at a step. The value is now written once more when
  the old one reads back; a value SolidWorks refuses is still refused.

## [0.13.0] — 2026-10-06

### Added
- `add_mate` picks a face by a point on it, `"@x,y,z"` in the component's own
  coordinates: a hole by a point on its wall, whatever the face numbers.
- A part inside a sub-assembly by its path, such as `"Leg-1/Thigh-1"`, in
  every assembly tool; a joint inside one steps as `"D1@Angle1@Leg-1"`.
- `add_fillet(tangent_propagation=True)` carries a round on along the edges
  that run on smoothly from the given ones, as SolidWorks does by default.

### Fixed
- An equation replaced in place that used a variable added below it made the
  Equations folder warn, and a new value of the variable took two rebuilds:
  SolidWorks solved the equations as listed. `set_equations` now lets
  SolidWorks order them; `list_equations` reports `automatic_solve_order`.
- `set_dimension` on a point's coordinate from the origin: -5 put the point
  across the origin but read back 5, "not applied", and a later 3 kept it on
  that side, at -3, reported as applied. A coordinate now takes its sign;
  any other length below 0 is refused, the part as it was.
- A component's face numbers could come in another order after a mate, and
  `add_mate` took the wrong faces; they are now ordered by part, type, centre
  and area.
- `check_motion` stepped a joint while a mate was broken, a concentric mate
  on a hole made again, and the part slid off its axis. It and
  `swept_region` now refuse and name the mate; `list_components` also flags a
  mate that lost a face without an error from SolidWorks, and `rebuild` of an
  assembly names such mates in `mate_errors`.
- `set_dimension` answered ok with `applied: false` when SolidWorks ignored
  the value: an equation drives the dimension, or a size of 0, which also left
  its sketch "invalid solution". It now refuses with the reason (naming the
  equation) and puts the old value back.
- The distance to a whole sub-assembly, in `measure_distance` and in
  `check_motion(distances=...)`, failed: it is measured through its parts.
- `check_motion` on a joint inside a sub-assembly said nothing moved.
- A fillet edge that ends where it runs on into another tangentially, such as
  round a fillet, was refused as failing "even alone", with no reason; the
  refusal now says that it rounds with `tangent_propagation=True`. A single
  refused edge is looked into too.

## [0.12.0] — 2026-10-06

### Added
- `delete_feature` names the equations it leaves broken
  (`broken_equations`); `with_equations=True` deletes them along, keeping
  the global variables.
- `set_material(name, density_kg_m3=...)` assigns a material SolidWorks
  does not have, such as TPU, by its density. The part shows it by name and
  keeps it when opened elsewhere; SolidWorks' material settings stay as they
  were.
- `screenshot(from_dir=[x, y, z])` looks from any direction, such as from
  behind and below, which no standard view shows; the model's +y stays up.
- `extrude_sketch(up_to="next")` extrudes up to the next face of the part:
  a post into a curved wall ends on its shape and follows it when the wall
  changes, where no single depth fits.
- `swept_region` outlines what a component covers in a plane while a joint
  moves through its range, with a margin, in the coordinates of the part to
  cut from: an ordered outline per region, ready for a spline.

### Changed
- `screenshot` leaves reference planes and axes out, so they do not cut
  through the shape; `show_planes=True` keeps them.

### Fixed
- `screenshot` no longer offers .bmp, which SolidWorks did not write.
- `make_drawing` left its drawing open in SolidWorks, and with it the part
  after `close_part`: it closed the drawing by the title it had before it
  was saved.
- `add_hole_wizard` picked its face as seen on screen, so in another view
  (a screenshot leaves one behind) the hole failed with "has no position
  sketch to define", or silently went into the face seen first there. It
  now picks the face straight along its normal, whatever the view.
- `add_hole_wizard` at a point off the face, for instance inside an earlier
  hole's countersink, now says so, and by how much.
- `screenshot(zoom_mm=...)` in any view but the front zoomed onto another
  region, or showed only the background: the region is now turned into the
  view first.
- `add_mate` refused a coincident or distance mate on a slanted face that is
  not symmetric ("gives 0.0158 mm instead of 0 mm"): it measured from the
  face's box centre, which lies off such a face's plane.
- `add_sketch` refused concentric arcs whose chords share one bisector, a bent
  slot, as "under- or over-defined": their ends barely held the shared centre,
  and SolidWorks saw it free. A radius holds it now.
- After SolidWorks was restarted, every call failed with "the RPC server is
  unavailable" until the MCP server was restarted too. It now attaches to the
  running SolidWorks by itself.
- `check_printability(min_wall_mm=...)` on a part with curved faces could hang
  SolidWorks: the long slivers of their facets got samples by the square of
  their length, over a million rays in one batch. They now get as many as
  their size needs, at most 100 000 in all.
- `check_printability(min_wall_mm=...)` read the hollow side of a curved wall
  as 0.001 mm thin: it now measures to where a ray leaves the material.

## [0.11.0] — 2026-10-05

### Added
- `set_equation` replaces the equation that sets the same name, a global
  variable (in any case) or a dimension, instead of refusing it.
  `set_equations` takes a list with one rebuild at the end; a refused one
  undoes the list. `list_equations` lists them and marks the ones left
  broken by a deleted feature; `delete_equation` removes one. Their results
  name the features that fail to rebuild (`failing_features`).
- `{"arc": [u, v], "center": [u, v]}` in `add_sketch`: an arc round a given
  centre, the short way.
- `list_documents` and `activate_document`: back to an open document by its
  title, also a new one that was never saved.
- `delete_component` removes a component from an assembly, with its mates.
- `delete_mate` and `suppress_mate`; `add_mate` returns the new mate's name
  (`mate`).
- `check_motion` lists the components that moved (`moving`) and fails when
  nothing moves: the mate it steps holds nothing any more.
- `export(..., per_component=True)` writes an assembly's STL as one file per
  component; every export lists its `files`.
- `list_edges` takes `face`, `feature`, `within_mm` and `min_length_mm`, and
  gives every edge's length.
- `add_fillet(skip_shorter_mm=...)` leaves out short edges. A refused fillet
  names the edges that do not fit and offers the ones that round together.
- Profiles up to 60 points are dimensioned point by point (24 before).
- Feature and mate errors come with their cause in words.

### Changed
- Tool calls run with SolidWorks' CommandInProgress set, which makes its COM
  calls up to a hundred times faster: `list_edges` on 144 edges took 18 s,
  now 0.6 s.
- An assembly exported to STL is one file, whatever SolidWorks' own setting
  says (with one file per component the expected file never appeared).

### Fixed
- Holes and discs placed just off an axis snapped onto it: SolidWorks' sketch
  inference moved a hole 0.75 mm below the x axis onto the axis, and its
  sketch got no y dimension. Circles are now drawn without inference.
- `add_sketch` refused arcs whose centres lie a hair apart, or a hair off the
  origin ("SolidWorks did not draw the points"): SolidWorks merges points
  closer than a tenth of a micrometre. Such points are one point now, and a
  centre that close to the origin goes onto it, as a relation.
- A part's bounding box hugs its curved faces: SolidWorks' own part box ran
  loose round lofts and splines.

## [0.10.0] — 2026-10-04

### Added
- `add_revolved_profile(axis_mm=[[x1, y1], [x2, y2]])` turns a profile on the
  Front plane about any line in it, not only the Y axis: a hub turned about its
  own centre. The axis ends are dimensions.
- `edges="feature:Boss"` for `add_fillet` and `add_chamfer`: every edge of one
  feature, its top and where it meets the part, for a moulded look.
- `insert_component` takes a `.sldasm` as a sub-assembly, such as a servo
  imported from STEP; `list_faces(component=...)` lists its parts' faces in the
  sub-assembly's frame, each with its part, and `add_mate` mates them.
- `add_plane`: a reference plane at an offset from a plane, or turned about a
  model axis by the right-hand rule, its offset or angle a dimension; it gives
  the plane's origin and axes. `add_extruded_profile_on_plane` extrudes a
  polygon drawn on any plane, such as that one.
- `rotate_deg` and `about_mm` on `add_extruded_profile` and `cut_profile` turn
  the profile about a pivot first: a crank at 150 degrees, notches at +/-60.
- `measure_distance(axis_mm=[[x, y, z], [dx, dy, dz]])`: the distance from a
  component to an endless line, such as a bolt's axis.
- `draft_deg` on `add_extruded_profile` and `add_extruded_profile_on_plane`:
  the walls lean inwards as they rise (negative: outwards); the angle is a
  dimension, `draft`.
- `add_lofted_solid` takes round sections, `{"center_mm": [x, y],
  "diameter_mm": d}`, their centres free to wander: a leg thick at the knee
  and thin at the foot.
- `add_swept_pipe(smooth=True)` runs the pipe along a spline through the
  points; the result gives `path_length_mm`.
- Several bodies in one part: `merge=False` on `add_extruded_profile` and
  `add_extruded_profile_on_plane` keeps a body of its own; `list_bodies` lists
  them; `combine_bodies` adds, subtracts or intersects them; `split_body`
  splits the part along a plane.
- `add_fillet(radii_at_mm=[[x, y, z, r], ...])`: a variable fillet. Its radius
  runs straight from one edge end to the other, and each end's radius is a
  dimension, listed in `vertex_radii`.
- `add_full_round`: rounds a rib's top off between its two closest opposite
  sides, as on a moulded part.
- `list_edges` gives each edge's ends (`ends_mm`).
- `add_sketch`: a sketch of lines, arcs (through a point, or flowing on from
  the segment before) and splines on any plane, fully defined. Segments that
  meet smoothly get tangent relations and the rest is dimensioned from the
  origin, so a changed dimension keeps the shape's flow. `extrude_sketch` and
  `cut_sketch` build on it. A radius of half an edge, which polygon corners
  refuse, is a pair of tangent arcs here.

### Fixed
- `add_lofted_solid` starts every profile at its first vertex. SolidWorks
  started each at the corner nearest the origin, which twisted a loft whose
  profiles lie off-centre.

## [0.9.0] — 2026-10-03

### Added
- `screenshot` takes a `view` (`front`, `back`, `left`, `right`, `top`,
  `bottom` or `iso`) and `zoom_mm`, the corners of a region to fill the image,
  to judge a detail.
- `measure_distance`: the smallest distance between two components, or from a
  component to a point, with the nearest point and whether the point lies in
  the material. 0 means they touch or overlap.
- `add_mirror` and `cut_profile_through_plane` take the name of any plane in
  the part (`plane="Plane1"`), such as one a person made; an unknown name lists
  the planes there are.
- `read_sketch` reads a sketch back in model coordinates: its lines, arcs,
  circles and splines, its dimensions and whether it is fully defined.
  `extrude_sketch` and `cut_sketch` build on an existing sketch by name, such as
  one a person drew; it keeps its own dimensions and relations.
- `add_mate` takes `concentric` (two cylindrical faces: a pin in a hole, a
  hinge) and `angle` (`angle_deg`), and a face by its `list_faces(component=...)`
  index, `"#5"`. A distance or angle mate returns its dimension, so a joint
  angle is one number for `set_dimension`. A refused mate is removed again,
  naming the mate it contradicts; `list_components` lists the mates.
- `check_motion` steps a joint through its range and gives per step the
  overlapping pairs and the distances between chosen pairs, with each pair's
  smallest distance and the angle where it occurs.
- `cut_offset_pocket` pockets a face and leaves a rim along its outline, arcs
  and splines included: the recessed web of an I-beam, a tray, or a frame when
  cut through. The rim and the depth are dimensions.
- `cut_profile_through_plane(keep_inside=True)` cuts away everything outside
  the profile: extrude a front view, cut a side view this way, and the part is
  the shape both views agree on.
- `check_printability(up, overhang_deg, min_wall_mm)`: for a print direction,
  the faces that overhang more than the limit (area, worst lean, centre; the
  faces on the bed excluded), the bed contact and the print height; with
  `min_wall_mm` also the walls thinner than that, measured through the
  material from points spread over every face.
- `make_drawing(path)`: a 2D drawing of the part as PDF, or as an editable
  .slddrw: front, top and right views in first angle projection plus an
  isometric view on A4, with the model's own dimensions, each shown once.

### Changed
- Corner radii whose arcs would meet (R10 on a 20 mm edge) are still refused,
  as SolidWorks merges such arcs, but the error now points at `add_disc` for a
  circle and `add_extruded_slot` for round ends.

### Fixed
- The bounding box of a turned component was SolidWorks' turned outer box, too
  big for a round or slanted part (a 20 mm disc turned 45 degrees came out
  28.3 mm wide). `list_components`, `set_component_transform` and
  `get_assembly_bounding_box` now give each part's own extent. Sub-assemblies
  are boxed by their parts; a lightweight component is refused, as its geometry
  is not loaded.
- `set_dimension` wrote an angle as millimetres: 180 degrees landed as 0.18
  radians, about 10 degrees. An angle (a revolve, an angle mate) now takes
  degrees, and the result's keys end in `_deg`.

## [0.8.0] — 2026-10-03

### Added
- `add_disc` takes a centre (`x_mm`, `y_mm`), its position two dimensions;
  until now a disc could only sit on the origin.
- `edges="+z:outline"` for `add_fillet` and `add_chamfer`: the outer edges of a
  face, without the edges of holes and pockets inside it.
- `list_faces` gives a cylindrical face's axis, radius and a point on the axis
  (a hole's centre), and lists a component's faces in its own frame with
  `component`, so a hole circle on an imported part can be read off.
- `close_part` without a current document closes SolidWorks' active one, as
  long as that has no unsaved changes (closing never asks, so they would be
  lost). `get_status` names the server's version.
- `add_extruded_slot`: a stadium (rounded tab, lug or link) from one point to
  another, with the half-round ends centred on the points themselves.

### Fixed
- Every sketch was refused ("SolidWorks refused a horizontal relation") in a
  part that `open_part` returned while it was already open behind another
  document: it became the server's current part without becoming SolidWorks'
  active document. Tools now bring the current document to the front first,
  which also covers a window switched by hand in SolidWorks.
- A failed tool call left its sketch in the tree, where it also counted in the
  bounding box. Every call now runs guarded: when it fails, whatever it added
  to the current part is removed again.

## [0.7.0] — 2026-10-02

### Added
- `corner_radii_mm` on `add_extruded_profile`, `cut_profile`,
  `add_extruded_profile_on_face`, `cut_profile_on_face`,
  `cut_profile_through_plane`, `add_revolved_profile` (not on the axis) and
  `add_swept_profile`: round a polygon's corners with real sketch
  fillets, one radius for all corners or one per vertex (0 = sharp). The
  corners keep their dimensions as virtual sharps and equal radii share one
  dimension (`radius`, else `r<i>`), so the profile stays fully defined and
  editable. Until now a rounded outline meant many points, and over 24 points
  a profile is fixed rather than dimensioned. A radius too big for its edges
  is refused before anything is sketched, naming the edge.
- `add_text_on_face`: engrave text into any planar face, or emboss it, for
  labels and version numbers. The text's position is two dimensions and the
  sketch is fully defined; the result gives `text_area_mm2`, since letters have
  no hand calculation. A font that is not installed is refused: Windows would
  quietly draw another one. Text reads upright on the top (+z) and front (-y)
  faces; SolidWorks turns it on the others.
- The selftest checks text and a STEP export and import too (15 checks).
- `open_part` imports STEP, IGES and Parasolid files as a new part, so a
  supplier's model can get holes, pockets and bosses. The result reports the
  solid bodies and mass properties. `open_assembly` imports such assemblies,
  their parts as components in place, ready to list and mate. Each refuses the
  other kind of file and closes it again, components and all.

### Fixed
- `cut_profile` with a depth of 0 or less sketched the profile before refusing,
  leaving a stray sketch in the tree; the depth is checked first now.

## [0.6.0] — 2026-10-02

### Added
- `list_features`, `delete_feature` and `suppress_feature`: work on a part's
  history, also of a part opened from disk. `list_features` gives the features
  in tree order (without SolidWorks' folders, default planes and origin), flags
  the ones that fail to rebuild, and names sketches that are not fully defined.
  `delete_feature` undoes a step together with its sketch, and refuses while
  other features are built on it, naming them, unless `with_children=True`.
  `suppress_feature` keeps the feature and its dimensions; unsuppressing brings
  back what depends on it too, so the two calls round-trip.
- `add_mirror`: mirror features, or the whole body, about the Front, Top or
  Right plane moved `offset_mm`. The copies follow their seeds, and the plane's
  position is a dimension, so an equation can keep it at half the width. Mirror
  was listed as unsupported since 0.1.0 on a wrong diagnosis: the API works, but
  SolidWorks silently builds an empty mirror when the copy lands outside the
  part (a box spans x 0..w, so mirroring about x = 0 misses it). That now fails
  loud and leaves the part as it was.
- `solidworks-mcp --selftest`: checks your installation before you report an
  issue. It prints the SolidWorks release, language, templates and units, then
  runs thirteen checks on small parts and an assembly (holes, fillet, revolve,
  Hole Wizard, thread, material, mirror, delete, STL export), compares each with a hand
  calculation and closes them unsaved. GitHub issue forms for bug and
  compatibility reports ask for its output.

### Changed
- Sketches that are not fully defined are reported as 'Sketch3 (under
  defined)' instead of 'Sketch3 (status 2)'.

### Fixed
- An edge index out of range (`add_fillet` / `add_chamfer` with `edges="12"`)
  was the last error message still in Dutch.

## [0.5.0] — 2026-09-27

### Added
- `add_hole_wizard`: ISO holes from SolidWorks' Hole Wizard, sized by its standard
  tables: clearance (ISO 273 close/normal/loose), counterbore for socket head
  cap screws, countersink for socket countersunk screws, and tapped holes. The
  Hole Wizard only makes cosmetic threads, so `thread="modeled"` drills the ISO
  basic minor diameter and cuts a real, printable thread with the Thread
  feature. The hole lands exactly on the given point (the Hole Wizard itself
  lands ~0.04 mm off) and its position sketch is fully defined.
- `slice_mesh` and `compare_with_mesh`: slice an STL or 3MF (object or build
  frame, component transforms applied) into polygon loops ready to use as
  profiles, and compare the part's cross-sections with it. The part is
  measured in its own frame, not SolidWorks' STL shift to positive space.
- `add_boss_on_face` and `add_extruded_profile_on_face`: grow a round boss
  (standoff, peg) or a polygon pad out of any planar face. Until now all
  material had to start on the Front plane.
- `add_hole_on_face(..., depth_mm)`: blind round holes on any face (heat-set
  inserts, screw pilots) as real circles, so diameter and depth stay editable
  dimensions. The old workaround, a many-sided polygon, is fixed, not dimensioned.
- `list_dimensions`: every dimension in the part with its name, value and unit.

### Changed
- The `*_on_face` tools use the face through the given point, so a pocket floor
  or a step between the outermost and innermost face can be sketched on;
  `:outer` / `:inner` still force the extremes. A point on no face facing that
  way still fails, and the error now lists the levels there are.

## [0.4.0] — 2026-09-26

### Fixed
- Polygon outlines are drawn exactly. SolidWorks' automatic relations snapped a
  nearly horizontal or vertical segment: a middle one silently moved a point,
  a closing one failed with 'Could not create line segment'. Real outlines
  (e.g. sliced from a mesh) are full of such segments.
- `solidworks_mcp.__version__` said 0.2.0 since 0.2.0; it now matches the
  release, and a test keeps it that way.

### Added
- **Fully defined sketches.** Every tool leaves its sketches fully defined, the
  way a designer would: a relation only where the input is exactly horizontal,
  vertical or on the origin, and one dimension from the origin for the rest, so
  nothing moves. Tools return `dimensions` by role (`width@Sketch1`,
  `diameter@Sketch3`, ...) and `fully_defined`; change them with `set_dimension`
  or drive them from a global variable with `set_equation`. Profiles with more
  than 24 points, sweep paths and splines are fixed instead: SolidWorks slows
  down quadratically with the number of dimensions, and such geometry has no
  useful handles. Every integration test now fails on an under-defined sketch,
  and changing a returned dimension gives the hand-calculated volume.
- Modelling guidelines for agents: short connect-time `instructions` (conventions,
  verify-each-step, pitfalls) and the `solidworks://guide` resource with the full
  guide, including how to reverse-engineer a part from a mesh.
- `cut_profile_through_plane`: cut a polygon sketched on the Front, Top or Right
  plane, through all in both directions or a given depth centred on the plane.

## [0.3.0] — 2026-09-25

### Added
- `add_thread`: real, printable ISO metric threads (external on a rod, internal in
  a hole) via SolidWorks' own Thread feature. The size is checked against the
  thread-profile library, because SolidWorks silently cuts a meaningless groove
  for an unknown size. Verified against a hand calculation of the ISO groove.
- `add_rib`: a straight rib / gusset in a plane parallel to the Front plane,
  grown toward a given point until it meets the part. Verified against a hand
  calculation (an L-bracket gusset adds exactly a*b/2 * thickness).

### Changed
- All error messages and script output are English now (they were Dutch).
- The server now starts and lists its tools on any OS, so MCP directories
  (Glama) can introspect it in a Linux container. Off Windows every tool call
  fails loud: SolidWorks still needs Windows. `pywin32` is a Windows-only
  dependency now.

### Fixed
- `add_lofted_solid` left its helper offset planes visible, cluttering every
  screenshot; they are hidden after the loft now.

## [0.2.1] — 2026-09-25

### Fixed
- **Only SOLIDWORKS 2026 could connect**: the typelib version was hard-coded to
  34 (2026), so on any other release the first call failed with "Library not
  registered". The version is now read from the running SolidWorks.
- **Fresh installs crashed on start-up**: `mcp>=1.0` now resolves to mcp 2.x,
  which renamed `FastMCP`. Pinned to `mcp>=1.26,<2` (1.26–1.30 verified).

### Added
- `server.json` for the MCP Registry (`io.github.hjbaard/solidworks-mcp`) and
  PyPI-ready package metadata.

### Changed
- README rewritten: what it does and why, a gallery built by the tools
  themselves, a one-line install via `uvx`, and an honest compatibility note.

### Removed
- `scripts/m6_demo_kamer.py`: it needed private sample parts, so nobody else
  could run it. Assemblies stay covered by `tests/test_assembly.py`.

## [0.2.0] — 2026-09-05

### Added
- **Assemblies (M6)**: `new_assembly`, `open_assembly`, `save_assembly`,
  `insert_component`, `list_components`, `set_component_transform`, `add_mate`
  (coincident / distance / parallel / perpendicular between planar faces),
  `check_interference` and `get_assembly_bounding_box`. `export`, `screenshot`,
  `rebuild`, `get_mass_properties` and `close_part` now serve assemblies too.
- Every placement is verified against the geometry: a written component
  transform is read back and compared, and a mate is measured back after the
  rebuild (perpendicular distance, or the angle between the faces) and rejected
  if it did not deliver what was asked.
- Face selectors take an optional `:inner` suffix (`+y:inner`) to address the
  cavity side of a hollow part.
- `scripts/m6_demo_kamer.py`: assembles a furnished bedroom from three parts and
  asserts the bounding box, the floor contact, a 50 mm distance mate and a
  clash-free interference check.

### Fixed
- **Face selection on hollow parts**: `_planar_face_by_normal` returned whichever
  face the API listed first when several shared the same normal, so on a shelled
  box it could pick the inner face of the opposite wall instead of the outer
  skin. It now picks the extreme along the direction — outermost by default,
  innermost with `:inner`.
- A sketch left open by a rejected on-face point (`add_hole_on_face`,
  `cut_profile_on_face`) broke the *next* operation; the sketch is now always
  closed, and a missing active sketch fails at its own root cause.
- `get_bounding_box` on an assembly returned `null` instead of failing, and
  `IAssemblyDoc.GetBox` reports stale extents until the assembly is rebuilt —
  both now give a live box or a readable error.

## [0.1.0] — 2026-06-26

**First public release — an early, experimental first draft.** It works
end-to-end against SOLIDWORKS 2026 (3DEXPERIENCE R2026x) on the author's machine,
but the API surface and conventions may still change. Treat it as a starting
point, not a stable product.

### Added
- MCP server (stdio) that drives a locally running SolidWorks instance over the
  COM API, with all calls serialised on one dedicated STA worker thread.
- **Build**: `add_box`, `add_cylinder`, `add_cone`, `add_disc`,
  `add_extruded_profile`, `add_extruded_spline` (free-form), `add_revolved_profile`
  (general revolve), `add_swept_pipe` (round profile along a path),
  `add_swept_profile` (any cross-section along a path), `add_lofted_solid`.
- **Cut**: `add_hole`, `add_hole_on_face` (any planar face), `add_counterbore_hole`,
  `cut_profile`, `cut_profile_on_face`, `cut_slot`.
- **Modify**: `add_fillet`, `add_chamfer`, `add_shell`, `add_linear_pattern`,
  `add_circular_pattern`, `set_dimension`, `set_equation`, `set_material`, `rebuild`.
- **Inspect/measure**: `get_status`, `get_mass_properties`, `get_bounding_box`,
  `list_faces`, `list_edges`.
- **I/O**: `export` (STEP/STL/IGES/Parasolid/3MF, with STL/3MF tessellation
  resolution control), `screenshot`, `save_part`, `open_part`, `new_part`,
  `close_part`.
- Two-layer test suite (pytest): pure unit tests + SolidWorks integration tests
  that verify each feature's volume against a hand calculation.
- `scripts/m5_demo_bracket.py`: an end-to-end demo that builds a functional
  3D-print mounting bracket through the full build → measure → verify loop.

### Known limitations
- **Mirror** is not supported (both SolidWorks API routes fail on this build).
- Swept profiles require the path to start at the origin heading +X.
- 3D (non-planar) sweep paths, countersink holes, and embossed text are not yet
  implemented.
- Verified only against SOLIDWORKS 2026 (3DEXPERIENCE R2026x).
