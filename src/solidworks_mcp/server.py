"""MCP server exposing SolidWorks part-modelling tools over stdio.

All tools delegate to a single SolidWorksSession that runs on one dedicated COM
thread (ComWorker). Failures are returned as {"ok": false, "error": "..."} so
the agent can read and react to them in the build -> measure -> correct loop,
rather than getting an opaque stack trace.
"""

import argparse
import asyncio
import inspect
import os
import sys
import time
from importlib import resources

from mcp.server.fastmcp import FastMCP

from . import memory
from .errors import SolidWorksError
from .selftest import main as run_selftest

# Shown to the model by every MCP client at connect time, so keep it short; the
# long version is the solidworks://guide resource.
INSTRUCTIONS = """\
Builds, measures and verifies parametric parts and assemblies in the user's running SolidWorks.

Conventions
- Millimetres and degrees. New geometry starts on the Front plane (XY) and extrudes along +Z from z = 0. add_box spans x 0..w, y 0..h; add_disc is centred on the origin; revolves turn about Y.
- Faces are picked by direction: '+z', '-x', ... *_on_face tools take 3D points on the face and use the face facing that way through them (the top, a pocket floor, a step); '+z:outer' / '+z:inner' force the outermost / innermost one. Other tools use the outermost face.
- Every sketch is fully defined. Tools return `dimensions` ({role: 'width@Sketch1', ...}): change one with set_dimension, or drive several from a global variable via set_equation.
- Other orientations: add_plane (an offset, or turned about x/y/z) and build on it with add_extruded_profile_on_plane or cut_profile_through_plane.
- In a part a person drew, their sketches and planes work by name: read_sketch, extrude_sketch, cut_sketch; plane='Plane1' in add_mirror and cut_profile_through_plane.
- Flowing outlines (an S-bend, a hub running into a beam): add_sketch with lines, tangent arcs and splines, then extrude_sketch / cut_sketch.
- Not every tool is listed: more_tools describes those for drawings, sheet metal, configurations and properties, more shapes and checks, component patterns, Pack and Go, DXF import, API lookup, and design checks (assembly order, screws, milling, tolerance stacks, MuJoCo/URDF export); run them with batch.
- Drawings: new_drawing, then point at a view's edges with MODEL coordinates (list_edges of the part) and place text on the SHEET in mm; read_drawing lists problems, save_drawing to .png shows the result.
- A joint: concentric mate (cylinders by list_faces index, '#5') + coincident + angle mate; the angle mate's dimension turns it (set_dimension, check_motion).

Design intent
- Plan the feature tree before the first call and show it to the user: base sketch, main shape (extrude, revolve or loft), shell, openings, bosses and details, fillets last (fillets that shape the body before the shell).
- To change a shape, change what makes it: set_dimension, set_equation, or the sketch (read_sketch). Do not stack bodies and cuts at the end of the tree to imitate a new shape: every call succeeds, and the part ends up with slivers, slots and fins. Rebuild the part when its source cannot change safely.
- Details that must meet a surface (bosses, ribs, walls) extrude up to it (extrude_sketch up_to='next'), not a fixed depth, so they follow later changes.
- When an operation is missing or refused (a reorder that will not move), stop and tell the user; do not approximate it with other tools.

Work in small verified steps
- Every modelling call returns volume, mass and bounding box: check them against your own hand calculation after each step, and fix the first mismatch before adding more. Where a hand calculation cannot judge the shape, measure it: slice_mesh on an export, check_printability, check_interference, a screenshot.
- Steps whose arguments you already know go in one `batch` call (open, edit, save, close; plane + sketch + extrude; the L and R copy): each round trip costs more than the SolidWorks work.
- Look before selecting by index: list_faces / list_edges; screenshot to see the shape.
- Undo a wrong step with delete_feature; list_features shows the history, also of a part opened from disk.
- {ok: false, error} means the tool refused or SolidWorks failed; the error names the cause, and the part is left as it was.

Pitfalls
- Walls shared by successive polygon cuts must use identical points: sections a few micrometres apart leave sliver faces and the next cut fails.
- Round polygon corners with corner_radii_mm (real sketch fillets; equal radii share one dimension). Other curves: revolves, splines, slots and holes.
- add_mirror needs its plane where the copies land in material: add_box spans x 0..w, so mirror about offset_mm = w / 2, not x = 0.
- SolidWorks' committed memory grows in long sessions. When the commit runs low and nothing is unsaved, the server restarts SolidWorks by itself after a tool call (the result carries auto_restart; the current document is then the reopened active one). Otherwise a result carries memory_warning: save and call restart_solidworks (never quit SolidWorks another way during a run). Keep unsaved work short and save often so the automatic restart is not blocked.
- A modal dialog in SolidWorks, or a message box of one of its helper processes (the Simulation solver STAR.exe), holds every API call: the call fails within seconds naming the dialog and its buttons. Answer it with answer_dialog (list_dialogs shows what is open); the held call then finishes.
- Work no tool covers (a large assembly's mates and errors, components inside sub-assemblies, custom checks): use run_python on this server's connection rather than a separate script. Its COM calls run ~25x faster and its variables persist between calls.

Read solidworks://guide for modelling recipes, 3D printing, reverse-engineering a part from a mesh, and native Simulation static studies with run_static_study.
"""

mcp = FastMCP("solidworks-mcp", instructions=INSTRUCTIONS)


@mcp.resource("solidworks://guide", name="guide", mime_type="text/markdown",
              description="Modelling guide: conventions, verification, recipes, 3D printing, "
                          "reverse-engineering from a mesh, limits.")
def guide() -> str:
    return resources.files("solidworks_mcp").joinpath("guide.md").read_text(encoding="utf-8")


class _NoSolidWorks:
    """Stand-in session off Windows: every method fails with a readable error.

    The server still starts and lists its tools there, because MCP directories
    introspect servers in a Linux container before listing them.
    """

    def __getattr__(self, name):
        def unavailable(*args, **kwargs):
            raise SolidWorksError(
                f"SolidWorks MCP only works on Windows with SolidWorks installed (this is {sys.platform})."
            )
        return unavailable


if sys.platform == "win32":
    import pythoncom

    from .com_worker import ComWorker
    from .session import SolidWorksSession

    _session = SolidWorksSession()
    _worker = ComWorker(pid=lambda: _session.pid)
    _COM_ERROR = pythoncom.com_error
else:
    _worker = None
    _session = _NoSolidWorks()
    _COM_ERROR = ()  # an empty tuple matches no exception


def _operation_stage():
    # A string written by the worker. Never query COM from the server thread.
    name = getattr(_session, "_operation_stage", None)
    return {"stage": name} if isinstance(name, str) and name else {}


def _pending_result():
    return {"ok": None, "pending": True, "call_on_hold": True, **_operation_stage(),
            "next": "Still running. Call answer_dialog(wait_s=60) without a button until held_call_result "
                    "or an error is returned. Do not repeat the original tool."}


async def _call(fn, *args, _allow_pending=False, **kwargs) -> dict:
    """Run a session method on the COM thread and normalise errors to a result dict.

    It runs guarded: a call that fails leaves the current part as it was.
    """
    try:
        if _worker is None:
            return fn(*args, **kwargs)
        result = await _worker.call(lambda: _session.run_guarded(fn, *args, **kwargs),
                                    allow_pending=_allow_pending)
        if result is ComWorker.PENDING:
            return _pending_result()
    except Exception as exc:  # noqa: BLE001 - never leak a stack trace to the agent
        return await _after_call(_failure(exc), fn)
    return await _after_call(result, fn)


# tools after which SolidWorks is never restarted by itself: the restart
# itself, the status read, and the dialog tools (a dialog blocks quitting)
_NO_AUTO_RESTART = {"restart_solidworks", "get_status", "list_dialogs", "answer_dialog"}
_last_auto_restart = [-float("inf")]


async def _after_call(result, fn):
    """When the system's commit is nearly used up (SolidWorks then stops with
    'Windows resources are very low'), restart SolidWorks by itself if it
    holds that memory and nothing is unsaved, else add memory_warning.

    SolidWorks keeps its heap at its high-water mark and leaks a little on
    every document opened or created (memory.py); only a restart gives the
    commit back, so doing it here keeps a long run from reaching the limit.
    """
    if _worker is None or not isinstance(result, dict):
        return result
    note, helps = _session.memory_reading()
    if not note:
        return result
    name = getattr(fn, "__name__", "")
    now = time.monotonic()
    if (helps and memory.auto_restart_enabled() and name not in _NO_AUTO_RESTART
            and now - _last_auto_restart[0] >= memory.AUTO_RESTART_COOLDOWN_S):
        _last_auto_restart[0] = now
        try:
            done = await _worker.call(lambda: _session.restart_solidworks(False))
        except Exception as exc:  # noqa: BLE001 - unsaved documents refuse it: warn instead
            return {**result, "memory_warning": note,
                    "auto_restart": {"restarted": False, "reason": _failure(exc).get("error", str(exc))}}
        return {**result, "auto_restart": {"restarted": True, "reopened": done.get("reopened"),
                                           "failed": done.get("failed"), "memory_before": done.get("memory_before"),
                                           "memory_after": done.get("memory_after"),
                                           "note": "SolidWorks was restarted to give back its memory; the "
                                                   "current document is the reopened active one."}}
    return {**result, "memory_warning": note}


async def _call_without_solidworks(fn, *args) -> dict:
    """Run a session method that only reads files, off the COM thread and
    without attaching to SolidWorks: it works while SolidWorks is gone."""
    try:
        return await asyncio.to_thread(fn, *args)
    except Exception as exc:  # noqa: BLE001 - never leak a stack trace to the agent
        return _failure(exc)


def _failure(exc) -> dict:
    """A failed call as the result dict the agent reads."""
    if isinstance(exc, SolidWorksError):
        return {"ok": False, "error": str(exc)}
    if isinstance(exc, _COM_ERROR):
        # Extract the human-readable description if SolidWorks supplied one;
        # raw HRESULT tuples are useless as a correction-loop signal.
        info = getattr(exc, "excepinfo", None)
        desc = info[2] if info and len(info) > 2 and info[2] else getattr(exc, "strerror", None)
        return {"ok": False, "error": f"SolidWorks COM error: {desc or exc}"}
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _dialog_rows(found) -> list:
    return [{k: d[k] for k in ("hwnd", "title", "text", "buttons", "blocking", "process") if k in d} for d in found]


@mcp.tool()
async def run_python(code: str, time_limit_s: float = 600, memory_limit_mb: float = 4096) -> dict:
    """Run Python on the server's own SolidWorks connection, for work no tool covers.

    Predefined: sw (ISldWorks), model (current/active document, IModelDoc2),
    mod (interfaces: wrap(obj, mod.IAssemblyDoc), mod.IComponent2, mod.IFeature,
    mod.IMate2, ...), wrap, session, math, np. Variables persist between calls:
    build a component map or face cache once and reuse it (cleared when
    SolidWorks was restarted). COM runs with CommandInProgress set, ~25x faster
    than a separate script. Returns the final expression's value (or `result`)
    and printed output; a failure returns the traceback. Nothing is rolled
    back. A modal dialog fails the call within seconds naming it: see
    answer_dialog.

    The script stops with an error naming its line when it runs longer than
    time_limit_s, grows the server's memory by more than memory_limit_mb, or
    on stop_python. Bound every loop over the feature tree or sub-features:
    a loop that never ends holds every other tool.
    """
    return await _call(_session.run_python, code, time_limit_s, memory_limit_mb)


@mcp.tool()
async def stop_python() -> dict:
    """Stop the run_python script that is running now, at its next line.

    For a script that outlived its call (the call's error says the server,
    not SolidWorks, is working). It does not wait on the busy COM thread. A
    COM call that hangs inside SolidWorks is not interrupted.
    """
    try:
        return _session.stop_python()
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


@mcp.tool()
async def list_dialogs() -> dict:
    """The dialogs SolidWorks shows now: title, text, buttons, and `blocking`
    (a modal one that holds every API call). Works while a call is on hold.

    A call that meets a modal dialog fails within seconds naming it; answer it
    with answer_dialog. `call_on_hold` tells whether such a call still waits.
    """
    if _worker is None:
        return {"ok": False, "error": "SolidWorks MCP only works on Windows."}
    from . import dialogs
    held = _worker.pending is not None and not _worker.pending.done()
    return {"ok": True, "dialogs": _dialog_rows(dialogs.find(_session.pid)), "call_on_hold": held,
            **(_operation_stage() if held else {})}


@mcp.tool()
async def answer_dialog(button: str | None = None, hwnd: int | None = None, wait_s: float = 60.0) -> dict:
    """Press `button` (its caption, e.g. 'OK', 'Close', "Don't Rebuild", '재생성 안 함')
    on a SolidWorks dialog, then wait up to wait_s for the call that was on hold
    and return its result. hwnd (from list_dialogs) picks one of several
    dialogs. Without button it only waits for the call on hold. A long wait
    can return pending=true, ok=null. Keep waiting without a button for
    held_call_result or an error. Each wait lasts at most 120 seconds.
    """
    if _worker is None:
        return {"ok": False, "error": "SolidWorks MCP only works on Windows."}
    import asyncio
    from . import dialogs
    pressed = None
    if button:
        try:
            pressed = await asyncio.to_thread(dialogs.click, _session.pid, button, hwnd)
        except LookupError as exc:
            return {"ok": False, "error": str(exc)}
        pressed = {"title": pressed["title"], "text": pressed["text"], "button": button,
                   "closed": pressed.get("closed")}
    fut = _worker.pending
    if fut is None:
        return {"ok": True, "pressed": pressed, "call_on_hold": False}
    try:
        result = await _worker.wait(fut, wait_s)
        if result is ComWorker.PENDING:
            return {**_pending_result(), "pressed": pressed}
    except Exception as exc:  # noqa: BLE001
        return {**_failure(exc), "pressed": pressed}
    return await _after_call({"ok": True, "pressed": pressed, "held_call_result": result}, answer_dialog)


@mcp.tool()
async def get_status() -> dict:
    """Report whether SolidWorks is reachable, its revision, this server's version, and the active/current part.

    `memory` gives what SolidWorks has committed (and how much of it is in RAM)
    and the system's commit left; `low` is true when SolidWorks is about to stop
    with 'Windows resources are very low'. Any tool result then carries
    `memory_warning`: save and call restart_solidworks.
    """
    return await _call(_session.get_status)


@mcp.tool()
async def restart_solidworks(discard_unsaved: bool = False) -> dict:
    """Quit SolidWorks, start it again and reopen the documents that were open in windows.

    The cure for `memory_warning` / 'Windows resources are very low': SolidWorks'
    heap grows over a long session and only a restart gives it back. Refused
    while any document has unsaved changes or was never saved, unless
    discard_unsaved=True (those changes are lost). Takes about a
    minute (more for large assemblies); past the 2-minute call limit,
    answer_dialog(wait_s=...) waits for it. Returns memory before and after.
    """
    return await _call(_session.restart_solidworks, discard_unsaved)


@mcp.tool()
async def new_part() -> dict:
    """Create a new empty part document; it becomes the current part."""
    return await _call(_session.new_part)


@mcp.tool()
async def add_box(width_mm: float, height_mm: float, depth_mm: float,
                  name: str = "BlockExtrude") -> dict:
    """Add a rectangular block: sketch width x height on the first plane, extrude by depth.

    Dimensions are in millimetres. Returns the created feature name, the
    addressable depth dimension ('D1@<name>'), `dimensions` (width, height,
    depth; for set_dimension) and the resulting mass properties.
    """
    return await _call(_session.add_box, width_mm, height_mm, depth_mm, name)


@mcp.tool()
async def add_extruded_profile(points_mm: list, depth_mm: float, name: str = "Extrude",
                               corner_radii_mm: float | list | None = None, rotate_deg: float = 0.0,
                               about_mm: list | None = None, draft_deg: float = 0.0, merge: bool = True) -> dict:
    """Extrude a closed polygon into a solid: points_mm = [[x,y], ...] in mm.

    The polygon (first-plane coordinates, same as add_box) is auto-closed and
    extruded by depth_mm. Unlocks arbitrary prismatic shapes (brackets, profiles,
    polygons). corner_radii_mm rounds the corners with real sketch fillets: one
    radius for all, or one per vertex (0 = sharp); equal radii share one
    dimension ('radius', else 'r<i>'). rotate_deg turns the profile
    counterclockwise about about_mm ([x, y], the origin by default) first: draw
    a crank or a lug straight, then set it at its angle. draft_deg tapers the
    walls inwards as they rise (negative: outwards), a dimension 'draft' (a
    moulded boss, a printable taper). merge=False keeps the result a separate
    body: list_bodies, combine_bodies. Returns mass properties (volume = polygon
    area * depth; a right-angled corner of radius r loses r^2 (1 - pi/4), a
    concave one gains it).
    """
    return await _call(_session.add_extruded_profile, points_mm, depth_mm, name, corner_radii_mm, rotate_deg,
                       about_mm, draft_deg, merge)


@mcp.tool()
async def add_extruded_spline(points_mm: list, depth_mm: float, name: str = "Spline") -> dict:
    """Extrude a smooth CLOSED spline through points: points_mm = [[x,y], ...] in mm.

    Like add_extruded_profile but the outline is a smooth curve through the points
    (free-form/organic shapes: cams, rounded outlines, aesthetic bosses), auto-closed
    and extruded by depth_mm. A spline's area is not analytic, so the returned volume
    is the measured value. Returns mass properties. Use new_part first.
    """
    return await _call(_session.add_extruded_spline, points_mm, depth_mm, name)


@mcp.tool()
async def add_disc(diameter_mm: float, thickness_mm: float, name: str = "Disc",
                   x_mm: float = 0.0, y_mm: float = 0.0) -> dict:
    """Create a disc/puck/flange: a circle extruded along +Z, centred at (x_mm, y_mm).

    Flat faces are +Z/-Z, so add_hole and add_circular_pattern compose with it
    (round-flange bolt circles). The centre defaults to the origin; off it, its
    x and y are dimensions. Returns mass properties. Use new_part first.
    """
    return await _call(_session.add_disc, diameter_mm, thickness_mm, name, x_mm, y_mm)


@mcp.tool()
async def add_cylinder(diameter_mm: float, height_mm: float, name: str = "Revolve") -> dict:
    """Create a cylinder by revolving a profile 360° about an axis.

    The first revolve-based primitive. Returns the resulting mass properties
    (volume = π · r² · h). Use new_part first.
    """
    return await _call(_session.add_cylinder, diameter_mm, height_mm, name)


@mcp.tool()
async def add_cone(bottom_diameter_mm: float, top_diameter_mm: float,
                   height_mm: float, name: str = "Revolve") -> dict:
    """Create a cone/frustum by revolving a trapezoidal profile 360°.

    top_diameter_mm = 0 gives a full cone. Returns mass properties
    (volume = π·h/3 · (rb² + rb·rt + rt²)). Use new_part first.
    """
    return await _call(_session.add_cone, bottom_diameter_mm, top_diameter_mm, height_mm, name)


@mcp.tool()
async def add_revolved_profile(profile_mm: list, angle_deg: float = 360.0,
                               name: str = "Revolve", corner_radii_mm: float | list | None = None,
                               axis_mm: list | None = None) -> dict:
    """Revolve a closed profile on the Front plane about an axis in it.

    Without axis_mm: profile_mm = [[r, z], …] in mm, r = distance from the Y axis,
    z = position along it. With axis_mm = [[x1, y1], [x2, y2]]: profile_mm gives
    [x, y] points and the axis is the line through those two points, anywhere and
    at any angle (a hub turned about its own centre). Auto-closed and spun
    angle_deg (default 360°). Points on the axis give a solid (shafts, vases); a
    profile away from it gives a ring. The profile may not cross the axis.
    corner_radii_mm rounds corners as for add_extruded_profile (not those on the
    axis). Returns mass properties. Use new_part first.
    """
    return await _call(_session.add_revolved_profile, profile_mm, angle_deg, name, corner_radii_mm, axis_mm)


@mcp.tool()
async def add_swept_pipe(path_mm: list, diameter_mm: float,
                         bend_radius_mm: float = 0.0, name: str = "Pipe", smooth: bool = False) -> dict:
    """Sweep a circular profile (pipe/tube/rod) along a 2D path on the Front plane.

    path_mm = [[x, y], …] in mm is the centreline. Interior corners are rounded
    with bend_radius_mm (required when the path turns; a 2-point straight path
    needs none); smooth=True runs a spline through the points instead, a
    flowing curve. diameter_mm = outer Ø; the round profile is auto-generated
    perpendicular to the path. Returns mass properties (pi r^2 x
    path_length_mm). Use new_part first.
    """
    return await _call(_session.add_swept_pipe, path_mm, diameter_mm, bend_radius_mm, name, smooth)


@mcp.tool()
async def add_swept_profile(profile_mm: list, path_mm: list,
                            bend_radius_mm: float = 0.0, name: str = "Sweep",
                            corner_radii_mm: float | list | None = None) -> dict:
    """Sweep an arbitrary closed PROFILE (cross-section) along a 2D PATH.

    profile_mm = [[u,v],…] in mm: the closed cross-section on the Right plane (u →
    world -Z, v → world +Y), centred near the origin. path_mm = [[x,y],…] in mm on
    the Front plane — MUST start at the origin heading +X (the profile is
    perpendicular to the path there). Path corners are rounded with bend_radius_mm;
    corner_radii_mm rounds the profile's corners as for add_extruded_profile.
    Volume = profile_area · path_length. For non-round extrusions along a path
    (rails, gaskets, trim, channels). Returns mass properties. Use new_part first.
    """
    return await _call(_session.add_swept_profile, profile_mm, path_mm, bend_radius_mm, name, corner_radii_mm)


@mcp.tool()
async def add_lofted_solid(profiles_mm: list, heights_mm: list, name: str = "Loft") -> dict:
    """Loft (blend) 2+ closed profiles on parallel planes stacked along +Z.

    profiles_mm: per profile a polygon [[x,y],…] (mm) in Front-plane coords, or a
    round section {"center_mm": [x, y], "diameter_mm": d} (thick at the knee,
    thin at the foot, centres free to wander). heights_mm = the +Z offset (mm)
    of each profile, same length, strictly increasing, starting at 0. A
    2-profile loft is a ruled transition; 3+ blend smoothly. Each profile
    starts at its first vertex (a round one on +x): give polygons in a
    consistent vertex order to avoid twist. Returns mass properties. Use
    new_part first.
    """
    return await _call(_session.add_lofted_solid, profiles_mm, heights_mm, name)


@mcp.tool()
async def loft_sketches(sketches: list, name: str = "Loft") -> dict:
    """Loft through 2+ closed sketches of the current part, by name, in order.

    The sketches may lie on any planes (add_plane, then add_sketch on it, or a
    person's sketches), so the loft runs in any direction, unlike
    add_lofted_solid's stack along +Z. Start each sketch at the matching
    corner (its first segment's start) to keep the loft from twisting. Returns
    mass properties.
    """
    return await _call(_session.loft_sketches, sketches, name)


@mcp.tool()
async def cut_profile_through_plane(points_mm: list, plane: str, depth_mm: float | None = None,
                                    name: str = "Cut", corner_radii_mm: float | list | None = None,
                                    keep_inside: bool = False) -> dict:
    """Cut a polygon sketched on a reference plane, symmetric about that plane.

    plane: 'front' (z = 0), 'top' (y = 0), 'right' (x = 0) or the name of another
    plane in the part ('Plane1'); points_mm = 3D [x, y, z] points ON that plane
    (e.g. x = 0 for 'right'), or all [u, v] in the plane's own frame (as
    add_plane and add_sketch give it). Cuts through all in
    both directions (depth_mm omitted) or depth_mm in total, centred on the
    plane. For shapes seen from the side: wedges, windows, symmetric recesses.
    corner_radii_mm rounds the corners as for add_extruded_profile.
    keep_inside=True cuts away everything OUTSIDE the profile (through all):
    extrude the front view, cut the side view with keep_inside, and the part is
    the 3D shape both views agree on. Returns mass properties.
    """
    return await _call(_session.cut_profile_through_plane, points_mm, plane, depth_mm, name, corner_radii_mm,
                       keep_inside)


@mcp.tool()
async def add_plane(base: str = "front", offset_mm: float = 0.0, angle_deg: float = 0.0,
                    about: str | None = None, name: str | None = None) -> dict:
    """Make a reference plane to sketch on: an offset or a turned plane, its position a dimension.

    base moved offset_mm along its normal (base: front/top/right or a plane by
    name), or a default plane turned angle_deg about a model axis it holds,
    about='x'/'y'/'z' (front holds x and y, top x and z, right y and z), by the
    right-hand rule. For both, turn first, then offset that plane. Returns its
    name for plane= arguments, and origin_mm, normal, x_axis and y_axis: a point
    (u, v) on it is origin + u x_axis + v y_axis.
    """
    return await _call(_session.add_plane, base, offset_mm, angle_deg, about, name)


@mcp.tool()
async def add_extruded_profile_on_plane(points_mm: list, plane: str, depth_mm: float, reverse: bool = False,
                                        name: str = "Extrude",
                                        corner_radii_mm: float | list | None = None, draft_deg: float = 0.0,
                                        merge: bool = True) -> dict:
    """Extrude a polygon drawn on a reference plane, such as one add_plane made at an angle.

    points_mm = 3D [x, y, z] points ON the plane (origin + u x_axis + v y_axis
    from add_plane), or all [u, v] in that frame. depth_mm along the plane's normal, or the other way with
    reverse=True; merged with the part. corner_radii_mm, draft_deg and merge
    work as for add_extruded_profile. Returns mass properties.
    """
    return await _call(_session.add_extruded_profile_on_plane, points_mm, plane, depth_mm, reverse, name,
                       corner_radii_mm, draft_deg, merge)


@mcp.tool()
async def list_bodies() -> dict:
    """List the part's solid bodies: name, volume and bounding box.

    A part holds several after merge=False or split_body; combine_bodies joins
    them again.
    """
    return await _call(_session.list_bodies)


@mcp.tool()
async def combine_bodies(operation: str, main: str, tools: list | None = None, name: str = "Combine") -> dict:
    """Combine solid bodies of the part into `main` (a list_bodies name).

    operation 'add' joins the tools to main, 'subtract' cuts them out of it,
    'common' keeps only what main shares with them. tools: body names, every
    other body by default. Returns mass properties and the bodies left.
    """
    return await _call(_session.combine_bodies, operation, main, tools, name)


@mcp.tool()
async def split_body(plane: str, name: str = "Split") -> dict:
    """Split the part's body in two along a plane (front/top/right or a plane by name).

    The two bodies come back by name: combine them differently, or check each
    with list_bodies. Use add_plane first for a cut anywhere else.
    """
    return await _call(_session.split_body, plane, name)


@mcp.tool()
async def add_thread(size: str, x_mm: float, y_mm: float, z_mm: float, length_mm: float,
                     internal: bool = False, name: str = "Thread") -> dict:
    """Cut a real, printable ISO metric thread (SolidWorks' own Thread feature).

    size: e.g. 'M10x1.5', 'M3x0.5', 'M10x1.0' -- checked against SolidWorks'
    thread profiles. (x_mm, y_mm, z_mm) = centre of the circular edge where the
    thread starts: the end face of a rod, or the mouth of a hole (internal=True).
    It runs length_mm into the material, right-handed. External: the rod must
    have the nominal diameter (M10 -> Ø10). Internal: drill the ISO basic minor
    diameter first, D - 1.0825*P (M10x1.5 -> Ø8.376). Returns mass properties
    and the thread's size, pitch and diameters.
    """
    return await _call(_session.add_thread, size, x_mm, y_mm, z_mm, length_mm, internal, name)


@mcp.tool()
async def add_rib(start_mm: list, end_mm: list, toward_mm: list, thickness_mm: float,
                  z_mm: float, name: str = "Rib") -> dict:
    """Add a straight stiffening rib / gusset in a plane parallel to the Front plane.

    start_mm/end_mm = [x, y] ends of the rib's free edge (add_extruded_profile
    coordinates); the plane sits at height z_mm. The rib grows toward toward_mm
    (any [x, y] point on the side to fill, e.g. the inner corner of an L-bracket)
    until it meets the part, thickness_mm thick, centred on the plane. Returns mass
    properties: a triangular gusset with legs a and b adds a*b/2 * thickness.
    """
    return await _call(_session.add_rib, start_mm, end_mm, toward_mm, thickness_mm, z_mm, name)


@mcp.tool()
async def add_hole(diameter_mm: float, x_mm: float, y_mm: float, name: str = "Hole") -> dict:
    """Cut a circular through-hole at (x_mm, y_mm), through the part's depth axis.

    The hole runs straight through the thickness (the add_box extrude direction),
    perpendicular to the width x height profile face. Coordinates share add_box's
    system (the centre of a 40x20 profile is x=20, y=10). Returns mass properties.
    """
    return await _call(_session.add_hole, diameter_mm, x_mm, y_mm, name)


@mcp.tool()
async def add_counterbore_hole(clearance_diameter_mm: float, cbore_diameter_mm: float,
                               cbore_depth_mm: float, x_mm: float, y_mm: float,
                               name: str = "Counterbore") -> dict:
    """Cut a counterbored screw hole on the +Z face at (x_mm, y_mm).

    A clearance shank through the thickness plus a larger coaxial flat-bottom
    pocket of cbore_depth_mm from the top — so a cap-head screw or heat-set insert
    sits flush/recessed (common for 3D-printed parts). cbore_diameter must exceed
    clearance_diameter. Coordinates share add_box's system. Returns mass properties.
    """
    return await _call(_session.add_counterbore_hole, clearance_diameter_mm,
                       cbore_diameter_mm, cbore_depth_mm, x_mm, y_mm, name)


@mcp.tool()
async def add_hole_on_face(diameter_mm: float, face: str, x_mm: float, y_mm: float, z_mm: float,
                           depth_mm: float | None = None, name: str = "Hole", from_edges: bool = False) -> dict:
    """Drill a round hole on ANY planar face, centred at 3D point (x, y, z) mm.

    face is "+x"/"-x"/"+y"/"-y"/"+z"/"-z": the face facing that way through the
    point is drilled, so a pocket floor or a step works too. Through all, or
    depth_mm deep (blind: heat-set inserts, screw pilots). Returns mass
    properties and `dimensions` (diameter, x, y, depth). from_edges=True
    measures x and y from the face's nearest straight edges instead of the
    origin, so the hole keeps its distance to them when the part changes
    (`measured_from` names the edges): use it where the design means it.
    """
    return await _call(_session.add_hole_on_face, diameter_mm, face, x_mm, y_mm, z_mm, depth_mm, name, from_edges)


@mcp.tool()
async def add_hole_wizard(kind: str, size: str, face: str, x_mm: float, y_mm: float, z_mm: float,
                          depth_mm: float | None = None, fit: str = "normal", thread: str = "cosmetic",
                          name: str | None = None) -> dict:
    """An ISO hole from SolidWorks' Hole Wizard, sized by its standard tables.

    kind: 'clearance' (ISO 273), 'counterbore' (socket head cap screw),
    'countersink' (socket countersunk screw) or 'tapped'; size e.g. 'M3'.
    Centred at (x, y, z) mm on the face through that point; through all, or
    depth_mm deep. fit: 'close' / 'normal' / 'loose'. For tapped holes
    thread='modeled' cuts a real, printable ISO thread instead of SolidWorks'
    cosmetic one. Returns the standard's sizes in `hole` and mass properties.
    """
    return await _call(_session.add_hole_wizard, kind, size, face, x_mm, y_mm, z_mm,
                       depth_mm, fit, thread, name)


@mcp.tool()
async def add_boss_on_face(diameter_mm: float, face: str, x_mm: float, y_mm: float, z_mm: float,
                           height_mm: float, name: str = "Boss", from_edges: bool = False) -> dict:
    """Grow a round boss (standoff, peg) height_mm out of ANY planar face, centred at (x, y, z) mm.

    The face is found as for add_hole_on_face. For a PCB standoff, add a blind
    hole in its top. from_edges works as for add_hole_on_face. Returns mass
    properties and `dimensions`.
    """
    return await _call(_session.add_boss_on_face, diameter_mm, face, x_mm, y_mm, z_mm, height_mm, name,
                       from_edges)


@mcp.tool()
async def add_extruded_profile_on_face(points_mm: list, face: str, depth_mm: float,
                                       name: str = "Boss", corner_radii_mm: float | list | None = None) -> dict:
    """Grow a polygon boss depth_mm out of ANY planar face: points_mm = [[x,y,z], ...] in mm.

    The 3D points lie on the face (found as for add_hole_on_face). For pads,
    ledges and mounting blocks on an existing part. corner_radii_mm rounds the
    corners as for add_extruded_profile. Returns mass properties.
    """
    return await _call(_session.add_extruded_profile_on_face, points_mm, face, depth_mm, name, corner_radii_mm)


@mcp.tool()
async def add_text_on_face(text: str, face: str, x_mm: float, y_mm: float, z_mm: float,
                           height_mm: float, depth_mm: float, emboss: bool = False,
                           font: str | None = None, name: str = "Text") -> dict:
    """Engrave text into ANY planar face, or emboss it with emboss=True (labels, version numbers).

    (x, y, z) is the text's lower-left corner on the face; the text runs along
    the face sketch's horizontal axis: upright along +x on the top (+z) and
    front (-y) faces, turned on the others (vertical on +/-x, upside down on
    +y), so put labels on the top or front. height_mm is the
    character height, depth_mm the engraving depth or embossing height. The
    position is two dimensions ('x', 'y'); font must be installed (default:
    SolidWorks' own). Returns text_area_mm2, since letters have no hand calculation.
    """
    return await _call(_session.add_text_on_face, text, face, x_mm, y_mm, z_mm,
                       height_mm, depth_mm, emboss, font, name)


@mcp.tool()
async def cut_profile(points_mm: list, depth_mm: float | None = None, name: str = "Cut",
                      corner_radii_mm: float | list | None = None, rotate_deg: float = 0.0,
                      about_mm: list | None = None) -> dict:
    """Cut a polygonal pocket/slot from the +Z face: points_mm = [[x,y], ...] in mm.

    Auto-closed polygon, cut blind by depth_mm or all the way through when depth_mm
    is omitted. For pockets, slots, cutouts. corner_radii_mm rounds the corners
    and rotate_deg turns the profile about about_mm, as for add_extruded_profile
    (notches at +/-60 degrees around a pivot). Returns mass properties.
    """
    return await _call(_session.cut_profile, points_mm, depth_mm, name, corner_radii_mm, rotate_deg, about_mm)


@mcp.tool()
async def cut_profile_on_face(points_mm: list, face: str,
                             depth_mm: float | None = None, name: str = "Cut",
                             corner_radii_mm: float | list | None = None) -> dict:
    """Cut a polygon pocket/slot on ANY planar face: points_mm = [[x,y,z], ...] in mm.

    The 3D points must lie on one face facing `face` ("+x"/"-x"/...), which is
    found through them; cut blind by depth_mm or through when omitted. For side
    pockets/cutouts. corner_radii_mm rounds the corners as for
    add_extruded_profile. Returns mass properties.
    """
    return await _call(_session.cut_profile_on_face, points_mm, face, depth_mm, name, corner_radii_mm)


@mcp.tool()
async def cut_offset_pocket(face: str, x_mm: float, y_mm: float, z_mm: float, rim_mm: float,
                            depth_mm: float | None = None, name: str = "Pocket") -> dict:
    """Pocket a planar face, leaving a rim rim_mm wide along its outline.

    The recessed web of an I-beam that follows a curved link, a tray, or a frame
    (depth_mm omitted: through all). The face is the one facing `face`
    ('+z', ...) through the point (x, y, z). The rim follows the outline, arcs
    and splines included; holes in the face stay holes. rim and depth come back
    as dimensions, and the pocket follows the outline when it changes. Returns
    mass properties.
    """
    return await _call(_session.cut_offset_pocket, face, x_mm, y_mm, z_mm, rim_mm, depth_mm, name)


@mcp.tool()
async def cut_slot(length_mm: float, width_mm: float, x_mm: float, y_mm: float,
                   angle_deg: float = 0.0, depth_mm: float | None = None,
                   name: str = "Slot") -> dict:
    """Cut a straight slotted hole (obround) on the +Z face.

    Centred at (x_mm, y_mm); length_mm is centre-to-centre of the rounded ends,
    width_mm the slot width, angle_deg its orientation in the +Z plane (0 = +X).
    Cut blind by depth_mm or through when omitted. Returns mass properties.
    """
    return await _call(_session.cut_slot, length_mm, width_mm, x_mm, y_mm,
                       angle_deg, depth_mm, name)


@mcp.tool()
async def add_extruded_slot(start_mm: list, end_mm: list, width_mm: float, depth_mm: float,
                            name: str = "Slot") -> dict:
    """Extrude a stadium (rounded tab, lug or link) from point start_mm to end_mm ([x, y] mm).

    The half-round ends are centred on the two points themselves; width_mm is
    the tab's width, depth_mm the extrusion along +Z. Volume = (width * length
    + pi * (width/2)^2) * depth. Returns mass properties.
    """
    return await _call(_session.add_extruded_slot, start_mm, end_mm, width_mm, depth_mm, name)


@mcp.tool()
async def extrude_sketch(sketch: str, depth_mm: float | None = None, reverse: bool = False,
                         name: str = "Extrude", up_to: str | None = None) -> dict:
    """Extrude an existing sketch of the current part by name, e.g. one a person drew.

    depth_mm along the sketch's normal (reverse=True: the other way), merged
    with the body. Or up_to='next': up to the next face of the part, ending on
    its shape (a post into a curved wall) and following it when it changes;
    or up_to='@x,y,z': up to the face through that point, also where 'next'
    fails (a side of the profile on a face: the refusal names a point ahead).
    The sketch keeps its own dimensions and relations, so the person's design
    stays in charge; read_sketch shows it first. Returns mass properties.
    """
    return await _call(_session.extrude_sketch, sketch, depth_mm, reverse, name, up_to)


@mcp.tool()
async def add_sketch(plane: str, start_mm: list, segments: list, name: str | None = None) -> dict:
    """Draw a sketch of lines, arcs and splines on a plane, fully defined, to extrude or cut.

    plane: "front", "top", "right" or a plane by name (add_plane). Points are
    [u, v] in the plane's own axes, which the result gives (origin_mm + u
    x_axis + v y_axis): front is (x, y), top (x, -z), right (-z, y).
    The outline starts at start_mm; each segment runs on from where the last
    ended: {"line": [u, v]}; {"arc": [u, v], "through": [u, v]} (an arc through
    a middle point); {"arc": [u, v], "tangent": true} (an arc flowing on from
    the segment before); {"spline": [[u, v], ..., [u, v]]} (through the points,
    ending at the last). "tangent": true on a line checks that it flows on.
    End on start_mm to close the outline. Segments that meet smoothly get a
    tangent relation, the rest is dimensioned from the origin: x<i>/y<i> for
    the i-th point given (points_mm lists them; start_mm is 0), r<k> for the
    radius of segment k. Then extrude_sketch / cut_sketch the returned sketch.
    A large spline can return pending=true, ok=null. Collect the same call
    with answer_dialog(wait_s=60) until held_call_result or an error arrives.
    """
    # Hundreds of spline points can take several minutes to dimension in
    # SolidWorks. Keep short sketches on the normal timeout.
    points = sum(len(s["spline"]) for s in segments
                 if isinstance(s, dict) and isinstance(s.get("spline"), (list, tuple)))
    return await _call(_session.add_sketch, plane, start_mm, segments, name, _allow_pending=points >= 300)


@mcp.tool()
async def cut_sketch(sketch: str, depth_mm: float | None = None, reverse: bool = False,
                     name: str = "Cut") -> dict:
    """Cut an existing sketch of the current part by name into the body.

    depth_mm deep, or through all when depth_mm is omitted, against the
    sketch's normal: into the part from a face. From a plane with the part in
    front of it (a box on the Front plane) give reverse=True. Returns mass
    properties.
    """
    return await _call(_session.cut_sketch, sketch, depth_mm, reverse, name)


@mcp.tool()
async def add_fillet(radius_mm: float, edges: str = "all", name: str = "Fillet",
                     radii_at_mm: list | None = None, skip_shorter_mm: float | None = None,
                     tangent_propagation: bool = False) -> dict:
    """Round edges of the current part with one constant radius (mm).

    edges: "all" (default), "x"/"y"/"z" for edges parallel to that world axis,
    a face outline like "+z:outline" (the outer edges of the top face, not those
    of holes in it), every edge of one feature like "feature:Boss" (its top and
    where it meets the part: a moulded look), or explicit indices like "2,5" from
    list_edges. radii_at_mm = [[x, y, z, r], ...] makes the radius vary: r at
    the edge end at each point (list_edges gives the ends), radius_mm at the
    other ends, straight in between; 'vertex_radii' gives each end's dimension.
    skip_shorter_mm leaves out edges shorter than that. tangent_propagation=True
    carries the round on along edges that run on smoothly from the given ones,
    as SolidWorks does by default: an edge ending where it runs into another
    tangentially, such as round a fillet, only rounds so. A refusal names the
    edges the radius does not fit (each tried alone, and with propagation).
    Returns the number of edges filleted and the mass properties.
    """
    return await _call(_session.add_fillet, radius_mm, edges, name, radii_at_mm, skip_shorter_mm,
                       tangent_propagation)


@mcp.tool()
async def add_full_round(face: str, x_mm: float, y_mm: float, z_mm: float, name: str = "FullRound") -> dict:
    """Round a rib's top off completely: a full round fillet, as on a moulded part.

    The face facing `face` ("+z", ...) through the point (x, y, z) is the top;
    the two opposite flat side faces along it that lie closest together are the
    sides, so the round runs across the rib, not along it. The radius is half
    their distance (width_mm in the result) and follows the rib. Hand
    calculation: a rib w wide and L long loses L w^2 (1/2 - pi/8).
    """
    return await _call(_session.add_full_round, face, x_mm, y_mm, z_mm, name)


@mcp.tool()
async def add_chamfer(distance_mm: float, edges: str = "all", name: str = "Chamfer",
                      angle_deg: float = 45.0, from_face: str | None = None) -> dict:
    """Chamfer edges of the current part: distance_mm back along a face, at angle_deg (default 45°) to it.

    edges: "all" (default), "x"/"y"/"z", a face outline like "+z:outline", a
    feature's edges like "feature:Boss", or explicit indices like "2,5" from
    list_edges. Another angle than 45° needs from_face, which way the face that
    the distance runs along faces: "-z", angle_deg=60 makes an underside edge
    printable without support (round an arc the chamfer is a cone). Returns the
    number of edges chamfered and the mass properties.
    """
    return await _call(_session.add_chamfer, distance_mm, edges, name, angle_deg, from_face)


@mcp.tool()
async def add_linear_pattern(count: int, spacing_mm: float, direction: str = "+x",
                             feature_name: str | None = None) -> dict:
    """Repeat a feature `count` times, `spacing_mm` apart, along a direction.

    direction: "+x"/"-x"/"+y"/... feature_name: the feature to repeat (e.g.
    "Hole"); defaults to the most recently added feature. Returns mass properties.
    """
    return await _call(_session.add_linear_pattern, count, spacing_mm, direction, feature_name)


@mcp.tool()
async def add_circular_pattern(count: int, center_x_mm: float, center_y_mm: float,
                               feature_name: str | None = None) -> dict:
    """Repeat a feature `count` times evenly around 360° about an axis.

    The axis is the cylindrical face nearest (center_x_mm, center_y_mm) — e.g. a
    centre hole drilled there. feature_name defaults to the last feature. Bolt
    circle: drill a centre hole + one bolt hole, then pattern the bolt hole.
    """
    return await _call(_session.add_circular_pattern, count, center_x_mm, center_y_mm, feature_name)


@mcp.tool()
async def add_mirror(plane: str, offset_mm: float = 0.0, features: list | None = None,
                     name: str = "Mirror") -> dict:
    """Mirror features, or the whole body, about the 'front'/'top'/'right' plane moved offset_mm.

    Mirrors about z / y / x = offset_mm; plane may also name another plane in
    the part ('Plane1'), moved offset_mm along its normal. features: list_features names; the
    copies follow their seeds. Without features the body is mirrored and
    merged: model half of a symmetric part, mirror it about the face where the
    halves meet. The plane position comes back as dimension 'plane_offset'.
    Fails, leaving the part as it was, when a copy would land outside the part.
    """
    return await _call(_session.add_mirror, plane, offset_mm, features, name)


@mcp.tool()
async def add_shell(thickness_mm: float, open_face: str | list = "+z") -> dict:
    """Hollow the current part to a wall of thickness_mm, opening one face or more.

    open_face: a direction "+z"/"-z"/"+x"/... removes that planar face (open
    shell), "#5" the face of that list_faces index, and a list ["+z", "#5"]
    opens several; "none" makes a closed hollow. Shell before cutting openings:
    a shell after them puts a wall along every cut edge. Returns the resulting
    mass properties.
    """
    return await _call(_session.add_shell, thickness_mm, open_face)


@mcp.tool()
async def set_dimension(dimension_name: str, value_mm: float) -> dict:
    """Set a named driving dimension (e.g. 'D1@BlockExtrude') in mm, rebuild, and remeasure.

    This is the parametric edit at the heart of the correction loop. The result's
    broken_features names the features that fail since the change (a later cut
    now off the part, a split whose bodies moved): fix or undo them first. Every
    modelling tool returns its dimensions by role in `dimensions`. An angle (a
    revolve, an angle mate) takes degrees; list_dimensions shows the unit. A
    point's coordinate from the origin (a sketch's 'x3', 'y2') takes a sign,
    -5 being across the origin; any other length is a size, refused below 0.
    A value SolidWorks does not take (a dimension an equation drives, a size
    of 0) is refused with the reason, and the part is left as it was.
    """
    return await _call(_session.set_dimension, dimension_name, value_mm)


@mcp.tool()
async def slice_mesh(path: str, axis: str, heights_mm: list, frame: str = "object") -> dict:
    """Cross-sections of an STL/3MF mesh at the given heights along axis 'x'/'y'/'z'.

    For modelling a part that must fit something that only exists as a mesh.
    Returns each section's closed loops, largest first, as polygon points (mm)
    ready to use as profiles. frame (3MF): 'object' (the mesh's own frame) or
    'build' (as placed on the slicer's plate). Needs no SolidWorks.
    """
    return await _call_without_solidworks(_session.slice_mesh, path, axis, heights_mm, frame)


@mcp.tool()
async def compare_with_mesh(path: str, axis: str, heights_mm: list, frame: str = "object",
                            offset_mm: list | None = None) -> dict:
    """Compare the current part's cross-sections with a reference mesh's at the same heights.

    offset_mm [dx, dy, dz] moves the mesh into the part's frame. A different
    area means a misread feature; equal areas with different extents a
    shifted frame. Returns per-section pairs and the worst differences.
    """
    return await _call(_session.compare_with_mesh, path, axis, heights_mm, frame, offset_mm)


@mcp.tool()
async def list_dimensions(contains: str | None = None) -> dict:
    """List every dimension in the current part: name (for set_dimension), feature, value, unit.

    For a part opened from disk, or when the names the tools returned are gone.
    contains (e.g. 'Sketch3' or 'Pad') keeps those whose name or feature holds
    that text; use it on a large part, whose full list is too long to read.
    """
    return await _call(_session.list_dimensions, contains)


@mcp.tool()
async def read_sketch(name: str) -> dict:
    """Read a sketch of the current part back, e.g. one a person drew (a list_features name).

    Gives its lines, arcs, circles and splines in MODEL coordinates (mm),
    construction geometry marked, its dimensions (for set_dimension) and
    whether it is fully defined: check a design against fixed points before
    building on it with extrude_sketch / cut_sketch.
    """
    return await _call(_session.read_sketch, name)


@mcp.tool()
async def list_features() -> dict:
    """List the current part's modelling history in tree order: name, type, suppressed.

    For a part opened from disk, or to find the step to undo. Flags features
    that fail to rebuild and names sketches that are not fully defined.
    """
    return await _call(_session.list_features)


@mcp.tool()
async def delete_feature(name: str, with_children: bool = False, with_equations: bool = False,
                         dry_run: bool = False) -> dict:
    """Delete a feature (a list_features name) with its sketch, then rebuild and remeasure.

    The way to undo a step. Refuses when other features are built on it and
    names them, and what is built on those; with_children=True deletes them
    all. dry_run=True only lists what would go (would_delete). Equations that
    named its dimensions break and come back as broken_equations;
    with_equations=True deletes them (global variables stay).
    """
    return await _call(_session.delete_feature, name, with_children, with_equations, dry_run)


@mcp.tool()
async def suppress_feature(name: str, suppress: bool = True) -> dict:
    """Suppress a feature, or bring it back with suppress=False; rebuild and remeasure.

    Keeps the feature and its dimensions, unlike delete_feature, so it suits
    trying a variant. Features that depend on it follow both ways.
    """
    return await _call(_session.suppress_feature, name, suppress)


@mcp.tool()
async def reorder_feature(name: str, before: str) -> dict:
    """Move a feature (a list_features name), with its sketch, to just before another one; rebuild and remeasure.

    For a boss added last that filled holes cut earlier: build it at the end
    as usual, then move it before the first of those cuts, and they cut
    through it again. Reference planes and axes it is built on move along
    (moved_along); refused, the part as it was, when it is built on another
    feature at or after that place. Returns the new order (features) and the
    features that fail to rebuild (failing_features).
    """
    return await _call(_session.reorder_feature, name, before)


@mcp.tool()
async def set_appearance(rgb: list | None = None, transparency: float | None = None,
                         component: str | None = None) -> dict:
    """Colour and/or see-through of the current part, or of one component in an assembly.

    rgb: [r, g, b], 0..255 each; transparency: 0 solid .. 1 clear (0 makes a
    see-through component solid again). In an assembly, component names it
    ('Bracket-1', 'Leg-1/Thigh-1'); the colour then belongs to the assembly and
    the part keeps its own. What is left out stays as it was.
    """
    return await _call(_session.set_appearance, rgb, transparency, component)


@mcp.tool()
async def set_material(name: str, database: str = "", density_kg_m3: float | None = None) -> dict:
    """Assign a material by name (e.g. "6061 Alloy", "AISI 1020", "ABS").

    Makes mass and density reflect a real material instead of the 1000 kg/m³
    default. One SolidWorks does not have (say "TPU") comes with its density:
    density_kg_m3=1210 makes it, by that name, carrying only the density.
    The English names work on a SolidWorks in another language too.
    Returns mass properties including density.
    """
    return await _call(_session.set_material, name, database, density_kg_m3)


@mcp.tool()
async def set_equation(equation: str) -> dict:
    """Add an equation, or replace the one that sets the same name; rebuild and remeasure.

    A SolidWorks equation string, e.g. '"D1@BlockExtrude" = 25' or
    '"D1@BlockExtrude" = 2 * "D1@Sketch1"'. A global variable is '"W" = 40';
    link a dimension to it with '"width@Sketch1" = "W"', and set '"W" = 45'
    again to change it. Persists a relation (unlike set_dimension). Returns
    the index, whether it replaced one, the features that fail to rebuild
    (failing_features) and mass properties.
    """
    return await _call(_session.set_equation, equation)


@mcp.tool()
async def set_equations(equations: list) -> dict:
    """Add or replace a list of equations at once, with one rebuild at the end.

    As set_equation for each, in order (later ones may use earlier ones). A
    refused equation undoes the whole list. Returns per equation its index and
    whether it replaced one, failing_features and mass properties.
    """
    return await _call(_session.set_equations, equations)


@mcp.tool()
async def list_equations() -> dict:
    """List the equations and global variables: index, equation, name it sets, value, global.

    `broken` marks an equation that names a dimension or variable that is gone,
    as one left behind by delete_feature; delete_equation removes it.
    automatic_solve_order False means SolidWorks solves them as listed: one
    above the line that sets its variable then warns and lags a rebuild. Any
    set_equation turns it on.
    """
    return await _call(_session.list_equations)


@mcp.tool()
async def delete_equation(equation: str) -> dict:
    """Delete an equation by the name it sets ("L_thigh", "D1@Boss") or its list_equations index.

    Rebuilds and returns what was deleted, failing_features and mass properties.
    """
    return await _call(_session.delete_equation, equation)


@mcp.tool()
async def list_documents() -> dict:
    """List the documents open in SolidWorks: title, path (empty until saved), type, unsaved changes.

    `current` marks the one the tools work on, `active` SolidWorks' own. Parts
    an open assembly loaded come along, with visible false. `windows` counts
    the visible ones against `window_limit`: new_part, new_assembly, open_part
    and open_assembly refuse a new window past it (SOLIDWORKS_MCP_MAX_OPEN_DOCUMENTS,
    default 8, 0 = off), and insert_component closes the window it opened.
    """
    return await _call(_session.list_documents)


@mcp.tool()
async def activate_document(title: str) -> dict:
    """Make an open document current again by its title, also a new one that was never saved.

    For after open_part / close_part on another document; list_documents gives
    the titles.
    """
    return await _call(_session.activate_document, title)


@mcp.tool()
async def delete_mate(name: str) -> dict:
    """Delete a mate of the current assembly by name (list_components, or add_mate's 'mate').

    Its components are free to move again. Returns the mates left.
    """
    return await _call(_session.delete_mate, name)


@mcp.tool()
async def suppress_mate(name: str, suppress: bool = True) -> dict:
    """Suppress a mate so it stops holding its components (it stays in the tree), or bring it back.

    suppress=False brings it back. Returns whether it is suppressed now.
    """
    return await _call(_session.suppress_mate, name, suppress)


@mcp.tool()
async def delete_component(component: str) -> dict:
    """Remove a component from the current assembly, with the mates that hold it.

    component: its name in list_components ("Bracket-1", or "Bracket" while
    there is one). Returns the mates deleted, the components left and the
    assembly's mass properties.
    """
    return await _call(_session.delete_component, component)


@mcp.tool()
async def rebuild(top_only: bool = False) -> dict:
    """Force a rebuild of the current part or assembly and report whether it rebuilt without errors.

    In an assembly, mate_errors names each mate SolidWorks flags, and each
    mate that lost a face or edge it used (it rebuilds fine, but holds nothing).
    """
    return await _call(_session.rebuild, top_only)


@mcp.tool()
async def get_simulation_status() -> dict:
    """Load the installed SOLIDWORKS Simulation add-in if necessary and verify CosmosWorks.

    A connected add-in does not prove solver authorization. No study is created.
    On pending=true collect the same call with answer_dialog(wait_s=60).
    """
    return await _call(_session.get_simulation_status, _allow_pending=True)


@mcp.tool()
async def combine_parts(parts: list, save_path: str) -> dict:
    """Copy several parts, each in its assembly position, into one new multi-body part.

    For a strength study of a bolted group (run_static_study bonds touching
    bodies). parts: [{"path": ".SLDPRT", "transform": [12 numbers], "name":
    optional body name, "skip_bodies": optional list of words, bodies whose
    name contains one are left out}]. transform is the component's Transform2:
    9 rotation numbers as SolidWorks gives them, then the translation in mm;
    left out = no move. The new part's coordinates are then the assembly's.
    Source files are opened read-only and stay unchanged. save_path must be
    new; the saved part becomes the current one. Returns its bodies.
    """
    return await _call(_session.combine_parts, parts, save_path)


@mcp.tool()
async def find_contact_faces(neighbours: list) -> dict:
    """The current part's faces that touch neighbouring parts: where to fix or load it.

    neighbours: like combine_parts' parts, placed in the current part's
    coordinates. Planes lying on each other and cylinders with one axis and
    radius (a bearing seat) count, within 0.05 mm. Returns each face as
    list_faces does ('#k' = its index) with the parts it touches, and
    between_own_bodies: faces where bodies of the current part touch.
    A clearance fit larger than 2 % of the radius is not found.
    """
    return await _call(_session.find_contact_faces, neighbours)


@mcp.tool()
async def run_static_study(study_name: str, output_dir: str, material: str, fixed_faces: list, loads: list,
                           mesh_sizes_mm: list[float], database: str = "", yield_limit_mpa: float | None = None,
                           tolerance_ratio: float = 0.05, body_materials: dict | None = None,
                           bolts: list | None = None, contact: str = "bonded",
                           bolt_friction: float | None = None, solver: str = "auto",
                           mesh_controls: list | None = None, check_reaction: str = "auto",
                           plots: str = "last") -> dict:
    """Run linear static SOLIDWORKS Simulation on a copy of the current saved part.

    Give a fresh study_name under output_dir. material is a library name, e.g.
    '6061-T6 (SS)'. database optionally names a .sldmat. Fixed faces and each
    load's faces accept '+z', '-y:inner', '#5' from list_faces, [x,y,z] mm
    or {"face":"+x","point_mm":[40,5,3]}. Use points inside trimmed faces.
    Example for a 40 x 20 x 10 box, fixed_faces=["-x"], mesh_sizes_mm=[4,2]:
    loads=[{"faces":["+x"],"point_mm":[40,10,5],"force_n":[0,0,-100],"torque_nm":[1,0,0]}].
    Each distributed load is a total force and/or moment about its remote
    point, in part axes. Combine components acting on the same faces.
    Mesh sizes decrease, tolerance is size * tolerance_ratio. Returns each
    mesh's peak von Mises (MPa), resultant displacement (mm), minimum yield
    safety factor (library yield or yield_limit_mpa), PNGs and summary files.
    On pending=true use answer_dialog(wait_s=60) until held_call_result.
    Do not repeat. Inspect any solver dialog with list_dialogs.
    Simulation solves only in the first document it ran in per SolidWorks
    session, so when this SolidWorks already ran a study (or the commit is
    low and SolidWorks holds it) the call first restarts SolidWorks (about
    30 s; refused while another document is unsaved) and reports
    restarted_solidworks. Put all mesh sizes of a part in one call.
    A part with several solid bodies (e.g. a frame and a bolted titanium bar)
    needs body_materials, {list_bodies name: material}; bodies left out get
    material. Touching bodies are bonded (Simulation's global default), '#k'
    counts faces over all bodies as list_faces lists them, and each mesh
    reports per-body peak von Mises and safety factor against that body's yield.
    Bolted bodies: contact='no_penetration' plus bolts, each a screw
    {"head_hole": '#6' (clearance hole), "thread": '#143' (tapped hole,
    coaxial), "preload_n": axial preload, optional head_diameter_mm,
    shank_diameter_mm, young_gpa (210), poisson (0.28), coupling
    ('distributed'|'rigid')}. The head sits on the clearance hole's end
    away from the thread. The clamped faces get a local no-penetration
    contact, frictionless unless bolt_friction (mu) is given; without
    friction the preload carries no shear. Each mesh reports the bolts'
    connector forces.
    solver: 'auto' (Simulation picks; contact makes it pick direct sparse),
    'ffeplus', 'direct_sparse' or 'intel'. mesh_controls: [{"faces": [...],
    "size_mm": 1.0 or one size per mesh_sizes_mm entry, "ratio": 1.5}] refine
    only near those faces, so a convergence check need not refine the part.
    check_reaction: 'auto' (default; the fixture reaction must balance the
    loads on the first mesh, up to 60,000 nodes), 'first', 'all' or 'none'
    (a check took 24 s at 130,000 nodes, 529 s at 640,000). Every load's
    faces must carry stress in any case. Several parts: put them apart in one
    file with combine_parts and solve them in one study, each with its own
    fixture and loads; that saves a restart (~100 s) per part. plots: stress and displacement PNGs of the 'last'
    (finest) mesh, 'all' or 'none'. member_stress gives, per body, the peak, 99.9 % and 99 %
    surface stress away from fixed, loaded and touching faces, whose edges are
    singular; compare designs by it, at one mesh size. The analysis document is kept between calls on the
    same unchanged part, so a later call skips the restart (~80 s).
    """
    return await _call(_session.run_static_study, study_name, output_dir, material, fixed_faces, loads,
                       mesh_sizes_mm, database, yield_limit_mpa, tolerance_ratio, body_materials,
                       bolts, contact, bolt_friction, solver, mesh_controls, check_reaction, plots,
                       _allow_pending=True)


@mcp.tool()
async def get_mass_properties() -> dict:
    """Get volume (mm^3), mass (kg), surface area (mm^2), centre of mass, and bounding box."""
    return await _call(_session.get_mass_properties)


@mcp.tool()
async def get_bounding_box() -> dict:
    """Get the tight bounding box of the current part (min/max/size in mm)."""
    return await _call(_session.get_bounding_box)


@mcp.tool()
async def list_faces(component: str | None = None) -> dict:
    """List the part's faces (index, planar?, normal, area, centre) for inspection.

    A cylindrical face also gives its axis, radius and a point on the axis (for
    a hole: its centre), so hole patterns can be read off. component: a
    component of the current assembly, listed in its own frame (e.g. an
    imported servo); for a sub-assembly, every part's faces in the
    sub-assembly's frame, each naming its part. A part's indices shift as
    features are added; a component's are ordered by part, type, centre and
    area, so they stay while its shape does. add_mate takes them as '#5'.
    """
    return await _call(_session.list_faces, component)


@mcp.tool()
async def list_edges(face: str | None = None, feature: str | None = None, within_mm: list | None = None,
                     min_length_mm: float | None = None) -> dict:
    """List the part's edges: index, type, length, ends; lines also axis and midpoint.

    Narrow it on a big part: face (a list_faces index, "#5"), feature (the edges
    of the faces it made), within_mm ([[x1, y1, z1], [x2, y2, z2]]: both ends
    inside), min_length_mm. Indices are always those of the whole part: use them
    with add_fillet/add_chamfer edges="2,5".
    """
    return await _call(_session.list_edges, face, feature, within_mm, min_length_mm)


@mcp.tool()
async def check_printability(up: str = "+z", overhang_deg: float = 45.0,
                             min_wall_mm: float | None = None) -> dict:
    """Check the current part for 3D printing, built along `up` ('+z', '-y', ...).

    Overhangs: downward faces leaning more than overhang_deg from vertical (90 =
    a flat ceiling) need support; the faces on the bed do not count. Gives the
    overhanging area per face (list_faces index) with its worst lean and centre,
    the bed contact area and the print height. Islands: each place where the
    print starts in the air, its height above the bed, centre and faces; a
    downward edge between faces too steep to overhang still needs support
    there. Unsupported edges: stretches of such an edge with air below, also
    where the rest of it rests on material (the ends of a chamfered pad's edge
    beside a tube), with length, height, centre and faces. With min_wall_mm (e.g. two
    nozzle widths) also the walls thinner than that, measured straight through
    the material from points spread over every face, with where each is thinnest;
    that stops after a minute on a detailed part, and `rays` then says how much
    it measured.
    A spot right beside an edge where faces meet at a sharp angle reads as thin
    as the wedge of material there is: that is the edge, not a wall.
    """
    return await _call(_session.check_printability, up, overhang_deg, min_wall_mm)


@mcp.tool()
async def export(path: str, file_format: str | None = None, quality: str = "fine",
                 deviation_mm: float | None = None, angle_deg: float | None = None,
                 per_component: bool = False) -> dict:
    """Export the current part or assembly to STEP/STL/IGES/Parasolid/3MF (format from extension).

    Silent (no prompts). Verifies the file appears on disk and reports its size.
    For STL/3MF, tessellation resolution is set first: quality 'coarse'|'fine'
    (default 'fine' for print quality), or pass deviation_mm (+ optional angle_deg)
    for a reproducible custom resolution (overrides quality). Ignored for other formats.
    An assembly goes to STL as one file, or one file per component with
    per_component=True (SolidWorks names them); `files` lists what was written.
    STL/3MF keep the part's or assembly's own coordinates (`frame`), also per
    component, so a mesh measures back where the model is; slicers place it anyway.
    """
    return await _call(_session.export, path, file_format, quality, deviation_mm, angle_deg, per_component)


@mcp.tool()
async def screenshot(path: str, view: str = "iso", zoom_mm: list | None = None,
                     show_planes: bool = False, from_dir: list | None = None) -> dict:
    """Save a screenshot of the current part or assembly (PNG/JPG/TIF).

    view: 'iso' (default), 'front', 'back', 'left', 'right', 'top' or 'bottom';
    or from_dir = [x, y, z], the direction to look from, e.g. [-1, 1, -1] to
    see from behind and below what iso hides (the model's +y stays up).
    Zoomed to fit, or onto a detail: zoom_mm = [[x1, y1, z1], [x2, y2, z2]], the
    corners of the region to fill the image (model mm, in any view). Reference
    planes and axes are left out, so they do not cut through the shape;
    show_planes=True keeps them.
    """
    return await _call(_session.screenshot, path, view, zoom_mm, show_planes, from_dir)


@mcp.tool()
async def make_drawing(path: str, include_dimensions: bool = True) -> dict:
    """Make a 2D drawing of the current part: a PDF, or an editable .slddrw.

    Front, top and right views in European (first angle) projection plus an
    isometric view, on an A4 sheet at the scale SolidWorks picks, with the
    model's own dimensions, each shown once: a dimensioned sketch to print or
    send. Save the part first (save_part): the drawing refers to its file.
    For dense gear sketches, include_dimensions=False skips importing model
    annotations. If pending=true, collect with answer_dialog(wait_s=60).
    """
    return await _call(_session.make_drawing, path, include_dimensions, _allow_pending=True)


@mcp.tool()
async def close_part(save: bool = False) -> dict:
    """Close the current part or assembly without saving (export/save first if needed).

    With no current document it refuses: SolidWorks' active one may be someone
    else's. activate_document makes an open document current.
    """
    return await _call(_session.close_part, save)


@mcp.tool()
async def save_part(path: str) -> dict:
    """Save the current part to a native .sldprt file (so it can be reopened/edited)."""
    return await _call(_session.save_part, path)


@mcp.tool()
async def open_part(path: str, allow_large: bool = False) -> dict:
    """Open a .sldprt, or import a STEP/IGES/Parasolid file as a new part; it becomes the current part.

    list_features shows its history, list_dimensions its dimensions. An
    imported body has no history, but the tools work on it (holes and pockets
    on its faces, bosses, fillets); an import returns its solid body count and
    mass properties. A file holding an assembly is refused, and an import over
    30 MB unless allow_large=True (it can outlast the 2-minute call limit).
    """
    return await _call(_session.open_part, path, allow_large)


# --- assemblies ---------------------------------------------------------------


@mcp.tool()
async def new_assembly() -> dict:
    """Create a new empty assembly document; it becomes the current document.

    Assemblies compose saved parts: insert_component places each part, add_mate
    constrains them, check_interference proves nothing overlaps.
    """
    return await _call(_session.new_assembly)


@mcp.tool()
async def open_assembly(path: str, allow_large: bool = False) -> dict:
    """Open a .sldasm, or import a STEP/IGES/Parasolid assembly; it becomes the current document.

    An imported assembly's parts arrive as components at their places, ready
    for list_components and add_mate; the result gives the component count.
    A file holding a single part is refused (use open_part), and an import over
    30 MB unless allow_large=True (it can outlast the 2-minute call limit).
    """
    return await _call(_session.open_assembly, path, allow_large)


@mcp.tool()
async def save_assembly(path: str) -> dict:
    """Save the current assembly to a native .sldasm file (so it can be reopened)."""
    return await _call(_session.save_assembly, path)


@mcp.tool()
async def insert_component(path: str, x_mm: float = 0.0, y_mm: float = 0.0,
                           z_mm: float = 0.0, fixed: bool | None = None) -> dict:
    """Insert a .sldprt, or a .sldasm as a sub-assembly, with its ORIGIN at (x, y, z) mm.

    The part's own origin lands exactly on that point, and the placement is read
    back and verified. fixed=True pins the component; fixed=False leaves it free
    for mates. The default fixes only the FIRST component, giving the assembly a
    ground to build against. Returns the component's name, placement and box.
    """
    return await _call(_session.insert_component, path, x_mm, y_mm, z_mm, fixed)


@mcp.tool()
async def list_components(boxes: bool = True) -> dict:
    """List the assembly's components (name, path, fixed, state, hidden, position, rotation, bounding box) and mates.

    Positions are in mm and rotations in degrees, both in assembly coordinates;
    the bounding box of each component is in assembly coordinates too. Each
    mate gives its name, SolidWorks type, the dimension of a distance or angle
    mate, and an error when SolidWorks flags it. A component that shows no
    geometry carries a `problem` (see replace_component). state is resolved,
    lightweight or suppressed; a lightweight component gets no box.
    boxes=False skips the boxes, the slow part in a large assembly.
    """
    return await _call(_session.list_components, boxes)


@mcp.tool()
async def replace_component(name: str, path: str, reattach_mates: bool = True) -> dict:
    """Put another part or assembly file in the place of a component of the current assembly.

    Keeps its position and, with reattach_mates, its mates where they still
    find their faces; `mate_errors` lists the ones that do not. Also the cure
    for a component that vanished after its part was made anew under the same
    path. Returns the new component (name, path, placement, bounding box).
    """
    return await _call(_session.replace_component, name, path, reattach_mates)


@mcp.tool()
async def set_component_transform(name: str, x_mm: float, y_mm: float, z_mm: float,
                                  rx_deg: float = 0.0, ry_deg: float = 0.0,
                                  rz_deg: float = 0.0) -> dict:
    """Move/rotate a component: its origin to (x, y, z) mm, rotated rx/ry/rz degrees.

    name is the component name ('Bed' or 'Bed-1'); rotations apply X, then Y,
    then Z about the assembly axes, and work on a fixed component too. The
    transform is read back and compared, so a move SolidWorks ignored (e.g. one
    already pinned by mates) fails loudly instead of silently leaving the part
    where it was.
    """
    return await _call(_session.set_component_transform, name, x_mm, y_mm, z_mm,
                       rx_deg, ry_deg, rz_deg)


@mcp.tool()
async def add_mate(comp_a: str, face_a: str, comp_b: str, face_b: str,
                   mate_type: str = "coincident", distance_mm: float = 0.0,
                   angle_deg: float = 0.0, flip: bool = False) -> dict:
    """Mate a face of one component to a face of another.

    comp_a/comp_b are component names ('Bed' or 'Bed-1'; 'Leg-1/Thigh-1' inside
    a sub-assembly). face_a/face_b select a face in that component's OWN frame:
    by direction "+x"/"-x"/"+y"/... (optionally "+y:inner" for the cavity side
    of a hollow part), by its list_faces(component=...) index, "#5", or by a
    point on it, "@x,y,z" (a hole's wall: its centre plus the radius along x).
    mate_type between planar faces:
    "coincident", "distance" (distance_mm), "parallel", "perpendicular" or
    "angle" (angle_deg between the faces' normals, 0..180); "concentric" between
    two cylindrical faces (a pin in a hole, a hinge axis), leaving the turn
    about the axis free. flip takes the other solution: the mirror side of a
    distance, the other turning direction of an angle. A distance or angle
    mate returns its `dimension`: drive it with
    set_dimension, or step it with check_motion. An angle mate's dimension
    then turns the joint the whole way round, past 180 and below 0 (-30 is 30
    the other way, the same turn as 330). The result is measured back
    after the rebuild; a mate that does not hold is removed and the components
    are put back.
    """
    return await _call(_session.add_mate, comp_a, face_a, comp_b, face_b,
                       mate_type, distance_mm, angle_deg, flip)


@mcp.tool()
async def check_interference(components: list[str] | None = None) -> dict:
    """Report component pairs whose solids overlap, with the volume in mm^3.

    Touching faces do not count (a bed standing on the floor is fine); only real
    overlapping material does. count == 0 means the assembly is clash-free.
    components (names or paths like 'Leg-1/Knee-1') reports only pairs among
    those (a sub-assembly includes its parts). The whole assembly is checked
    either way, so it is not faster.
    """
    return await _call(_session.check_interference, components)


@mcp.tool()
async def measure_distance(component_a: str, component_b: str | None = None,
                           point_mm: list | None = None, axis_mm: list | None = None) -> dict:
    """The smallest distance (mm) from a component to another one, a point or an axis.

    Give component_b; or point_mm = [x, y, z] in assembly mm, and the nearest
    point on the component comes back too, with inside: true when the point lies
    in its material; or axis_mm = [[x, y, z], [dx, dy, dz]], the endless line
    through that point along that direction, such as a bolt's axis. 0 means they
    touch or overlap; check_interference tells which. Sub-assemblies count with
    all their parts; one part inside is 'Leg-1/Thigh-1'.
    """
    return await _call(_session.measure_distance, component_a, component_b, point_mm, axis_mm)


@mcp.tool()
async def check_motion(dimension_name: str, values: list, distances: list | None = None) -> dict:
    """Step a joint through its range and check the assembly at every step.

    dimension_name: an angle or distance mate's dimension (add_mate returns it);
    values in degrees for an angle, mm for a distance, e.g. [30, 60, 90, 120,
    150]. Each step gives the overlapping pairs with their volume and the
    distance between each pair in distances ([["Rod", "Bolt"], ...]); the
    summary gives clash_free and each pair's smallest distance with the value
    where it occurs. The dimension goes back to its value afterwards. A joint
    inside a sub-assembly is 'D1@Angle1@Leg-1'. Refused while a mate is broken:
    the parts it should hold would drift and the result mean nothing.
    """
    return await _call(_session.check_motion, dimension_name, values, distances)


@mcp.tool()
async def swept_region(component: str, dimension: str, values: list, heights_mm: list, axis: str = "z",
                       margin_mm: float = 0.0, tolerance_mm: float = 0.2, frame: str | None = None) -> dict:
    """Outline what a component covers in a plane while a joint moves, to keep
    clear of it or cut it away.

    Steps the joint's dimension through values (as check_motion, e.g. every
    5 degrees over 30..150), cuts the component at axis = each of heights_mm
    (a few heights inside a layer, not on its faces) and joins all of it, made
    margin_mm wider, within about tolerance_mm. frame: the component to give the
    coordinates in, such as the part to cut from; else the assembly's. Each
    region's outline runs counter-clockwise in the plane's other two axes,
    (x, y) across z: give it to add_sketch as a spline. count says how many
    separate regions there are.
    """
    return await _call(_session.swept_region, component, dimension, values, heights_mm, axis,
                       margin_mm, tolerance_mm, frame)


@mcp.tool()
async def get_assembly_bounding_box() -> dict:
    """Get the bounding box of the whole assembly (min/max/size in mm)."""
    return await _call(_session.get_assembly_bounding_box)


@mcp.tool()
async def check_assembly_order(components: list[str] | None = None, inside: str | None = None,
                               directions: list | None = None, screws: list[str] | None = None, tool_mm: float = 60.0,
                               tolerance_mm: float = 0.2) -> dict:
    """Can the assembly be put together: which component comes out along which straight line, in what order, and what
    is locked in. take_apart backwards is an order of assembly.

    components: only these (names, or 'SHCS*'); inside: the parts of this
    sub-assembly instead of the top level, where a sub-assembly moves as one.
    directions: '+z' or [x, y, z]; without it the six axes and the axes of the
    parts' own cylinders. Screws (by name, or as given in screws) need free
    room for their length plus tool_mm, everything else a free way out.
    remove lists several parts where they only leave together; stuck gives
    parts no straight move frees, and what holds each: that may still come out
    by turning or tilting; screw_room_mm is what a stuck screw and its key have.
    Snap rings (STW, circlip, ...) open and leave along their axis. overlapping: parts that share material where they
    sit (threads, press fits, or a mistake), which is not counted as an
    obstacle. Steps narrower than about twice tolerance_mm can be missed.
    Minutes with more than about 60 parts.
    """
    return await _call(_session.check_assembly_order, components, inside, directions, screws, tool_mm, tolerance_mm,
                       _allow_pending=True)


@mcp.tool()
async def check_fasteners(components: list[str] | None = None, min_engagement: float = 1.5, min_room_mm: float = 1.0,
                          torques_nm: dict | None = None, nut_factor: float = 0.2, screw_yield_mpa: float = 1100.0,
                          preload_share: float = 0.6, seat_limit_mpa: float | None = None) -> dict:
    """Every screw of the assembly: thread engagement, room below the tip, holes out of line, pressure under the head.

    Found by name (SHCS, CB, screw, bolt, ...) or given in components
    ('Pin*'); a size in the name (M6x20) is taken as the thread. Alike screws come as one group, those with problems first.
    min_engagement in thread diameters (about 1 in steel, 1.5 to 2 in
    aluminium). Preload from torques_nm ({'M6': 10} or by name) and nut_factor
    K (T = K d F), else preload_share of the yield load of the thread; 1100 MPa
    is class 12.9, 940 class 10.9, 640 class 8.8. seat_limit_mpa: what the part under the head
    stands, for your material. Threads must be ISO coarse; a tapped hole
    may be drawn at its drill or its major diameter. A nut counts as a thread
    (0.7 diameters are enough there); a screw into nothing is reported.
    """
    return await _call(_session.check_fasteners, components, min_engagement, min_room_mm, torques_nm, nut_factor,
                       screw_yield_mpa, preload_share, seat_limit_mpa, _allow_pending=True)


@mcp.tool()
async def check_machinability(sides: list | None = None, min_tool_mm: float = 4.0, max_reach: float = 5.0,
                              min_wall_mm: float = 1.5) -> dict:
    """Can the current part be milled on a 3-axis machine: the set-ups it needs and what makes trouble.

    sides the tool may come from ('+z' or [x, y, z]); without it the six axes
    and those the part's own flats and holes face. Reports faces no tool
    reaches, sharp inner corners, faces needing a tool thinner than min_tool_mm
    or sticking out more than max_reach times its diameter, faces milled in parts
    from several sides, holes deeper than max_reach diameters, and walls under
    min_wall_mm. Faces are list_faces
    indexes. These are points to raise with the machinist, not a verdict:
    5-axis work, long tools and EDM do more, clamping is not looked at.
    """
    return await _call(_session.check_machinability, sides, min_tool_mm, max_reach, min_wall_mm, _allow_pending=True)


@mcp.tool()
async def tolerance_stack(chain: list[dict], min_mm: float | None = None, max_mm: float | None = None) -> dict:
    """The gap a chain of toleranced dimensions leaves: worst case, root-sum-square, and each one's share.

    chain, in order round the gap: {"name": "seat depth", "nominal_mm": 30,
    "sign": 1 (opens the gap) or -1 (closes it), "plus_mm": 0.1, "minus_mm": 0}
    (amounts; minus_mm defaults to plus_mm), or "fit": "H7" for the tolerance
    (ISO 286 up to 250 mm, letters d to p; capitals are holes), or "dimension":
    "D1@Sketch1" to read value and tolerance from the current model. "factor"
    scales a link (0.5 for a radius from a diameter). With min_mm / max_mm it
    says whether the gap stays inside, and outside_ppm if each tolerance is 3
    sigma of a centred normal spread, an assumption real processes often miss.
    """
    return await _call(_session.tolerance_stack, chain, min_mm, max_mm)


@mcp.tool()
async def export_robot_model(path: str, up: str = "+z", floating: bool = False, hold: list[str] | None = None,
                             meshes: bool = True, smallest_part_mm: float = 10.0) -> dict:
    """Write the assembly as a simulation model: MuJoCo (.xml) or URDF (.urdf), joints read from the mates.

    Components that cannot move against each other become one link with
    SolidWorks' mass, centre and inertia. Angle and distance mates count as
    drives: they are freed, an angle mate names its joint and gives it a motor;
    name in hold those that hold parts together. Sub-assemblies are rigid. The
    pose the assembly is in is joint zero. Loops (rods, linear actuators) are
    closed by MuJoCo connect constraints; URDF leaves them open. floating frees
    the base. meshes: STL files in a meshes folder beside it, without parts smaller
    than smallest_part_mm; this loads every part. Meshes do not collide. Check
    freedom, joints and left_out against what you expect.
    """
    return await _call(_session.export_robot_model, path, up, floating, hold, meshes, smallest_part_mm, _allow_pending=True)


@mcp.tool()
async def get_properties(configuration: str = "") -> dict:
    """Custom properties of the current document (title block, part number), of the whole file or one configuration."""
    return await _call(_session.get_properties, configuration)


@mcp.tool()
async def set_properties(properties: dict, configuration: str = "") -> dict:
    """Write custom properties: {"Material": "6061-T6", "Rev": "B"}; None deletes one.

    Without configuration they belong to the whole file. Title blocks and parts
    lists read them.
    """
    return await _call(_session.set_properties, properties, configuration)


@mcp.tool()
async def list_configurations() -> dict:
    """The configurations of the current part or assembly, and which is active."""
    return await _call(_session.list_configurations)


@mcp.tool()
async def activate_configuration(name: str) -> dict:
    """Switch to another configuration (list_configurations)."""
    return await _call(_session.activate_configuration, name)


@mcp.tool()
async def add_configuration(name: str, parent: str | None = None, description: str = "",
                            dimensions: dict | None = None, suppress: list | None = None,
                            unsuppress: list | None = None, activate: bool = False) -> dict:
    """Add a configuration that differs from the active one: a longer variant, one without holes.

    dimensions: {"D1@Boss": 60} (mm, degrees for an angle), suppress / unsuppress:
    feature names; they change in the new configuration only. The one that was
    active stays active; mass properties are the new one's. A change SolidWorks
    refuses removes the configuration again.
    """
    return await _call(_session.add_configuration, name, parent, description, dimensions, suppress, unsuppress,
                       activate)


@mcp.tool()
async def delete_configuration(name: str) -> dict:
    """Delete a configuration that is not the active one."""
    return await _call(_session.delete_configuration, name)


@mcp.tool()
async def rename_feature(name: str, new_name: str) -> dict:
    """Give a feature, sketch or plane a name that says what it is; its dimensions follow ('D1@Boss' becomes
    'D1@Plate').
    """
    return await _call(_session.rename_feature, name, new_name)


@mcp.tool()
async def group_features(features: list, folder: str) -> dict:
    """Put features that follow one another in the tree into a folder."""
    return await _call(_session.group_features, features, folder)


@mcp.tool()
async def roll_back(feature: str | None = None, before: bool = False) -> dict:
    """Roll the feature tree back to just after a feature (before=True: just before it), to look or insert there;
    without feature, to the end again.
    """
    return await _call(_session.roll_back, feature, before)


@mcp.tool()
async def add_draft(neutral_face: str, faces: list, angle_deg: float, add_material: bool = False,
                    name: str = "Draft") -> dict:
    """Slope faces by angle_deg from a neutral face, where they keep their size (mould and casting draft).

    neutral_face and faces: '+z', '-x', '+z:inner' or '#k' from list_faces. The
    draft takes material away; add_material=True slopes outwards instead. The
    direction is checked by the volume.
    """
    return await _call(_session.add_draft, neutral_face, faces, angle_deg, add_material, name)


@mcp.tool()
async def add_dome(face: str, height_mm: float, concave: bool = False, elliptical: bool = False, name: str = "Dome") -> dict:
    """Put a dome of height_mm on a planar face, or with concave=True a hollow into it."""
    return await _call(_session.add_dome, face, height_mm, concave, elliptical, name)


@mcp.tool()
async def cut_revolved_profile(profile_mm: list, angle_deg: float = 360.0, name: str = "RevolveCut",
                               corner_radii_mm: float | list | None = None, axis_mm: list | None = None) -> dict:
    """Turn material away: a groove, an O-ring seat, a relief.

    The profile and axis are given as in add_revolved_profile (points [x, y] on
    the Front plane, turned about Y or axis_mm). Fails if nothing was cut.
    """
    return await _call(_session.cut_revolved_profile, profile_mm, angle_deg, name, corner_radii_mm, axis_mm)


@mcp.tool()
async def add_helix(plane: str, diameter_mm: float, pitch_mm: float, turns: float, center_mm: list | None = None,
                    start_angle_deg: float = 0.0, clockwise: bool = False, reverse: bool = False,
                    name: str = "Helix") -> dict:
    """Draw a helix to sweep along with sweep_along: a spring, a coil, a worm.

    The circle of diameter_mm lies on plane ('front', 'top', 'right' or a plane's
    name) about center_mm [u, v]. start_mm is where the wire begins.
    """
    return await _call(_session.add_helix, plane, diameter_mm, pitch_mm, turns, center_mm, start_angle_deg,
                       clockwise, reverse, name)


@mcp.tool()
async def sweep_along(path: str, profile: str | None = None, diameter_mm: float | None = None, cut: bool = False,
                      name: str = "Sweep") -> dict:
    """Sweep along a sketch or helix, given by name: a round section of diameter_mm, or a closed profile sketch.

    cut=True takes the sweep away. The path may bend no tighter than the section
    allows. For a round bar through points use add_swept_pipe.
    """
    return await _call(_session.sweep_along, path, profile, diameter_mm, cut, name)


@mcp.tool()
async def scale_bodies(factor: float | list, about: str = "origin", bodies: list | None = None, name: str = "Scale") -> dict:
    """Scale bodies by one factor, or [x, y, z] (mould shrinkage), about the 'origin' or the 'centroid'. Without
    bodies all are scaled.
    """
    return await _call(_session.scale_bodies, factor, about, bodies, name)


@mcp.tool()
async def move_bodies(translate_mm: list | None = None, rotate_deg: list | None = None,
                      about_mm: list | None = None, copies: int = 0, bodies: list | None = None,
                      name: str = "MoveBody") -> dict:
    """Move bodies by translate_mm [x, y, z], or turn them by rotate_deg about one axis through about_mm.

    copies > 0 keeps the originals and repeats the step that many times. Without
    bodies (list_bodies names) all are moved.
    """
    return await _call(_session.move_bodies, translate_mm, rotate_deg, about_mm, copies, bodies, name)


@mcp.tool()
async def delete_bodies(bodies: list, keep: bool = False, name: str = "DeleteBody") -> dict:
    """Delete solid bodies by name (list_bodies), or with keep=True all but these."""
    return await _call(_session.delete_bodies, bodies, keep, name)


@mcp.tool()
async def save_body(body: str, path: str) -> dict:
    """Save one body of a multi-body part as a part file of its own, linked to this one. The current part stays
    current.
    """
    return await _call(_session.save_body, body, path)


@mcp.tool()
async def delete_faces(faces: list, heal: str = "patch", name: str = "DeleteFace") -> dict:
    """Remove faces and close the solid: takes a hole, boss or fillet off an imported part that has no feature tree.

    faces: '#k' from list_faces, all faces of the detail. heal 'patch' extends the
    neighbours over the gap, 'fill' lays one new face across it.
    """
    return await _call(_session.delete_faces, faces, heal, name)


@mcp.tool()
async def add_cosmetic_thread(edge: int, size: str, length_mm: float | None = None, name: str = "CosmeticThread") -> dict:
    """Mark a round edge as a thread for drawings ('M6x1'), without cutting it.

    edge: list_edges index. The edge is the tap drill (internal) or the bolt's
    outside (external). Without length_mm the thread runs through. For a cut
    thread use add_thread or add_tapped_hole.
    """
    return await _call(_session.add_cosmetic_thread, edge, size, length_mm, name)


@mcp.tool()
async def add_coordinate_system(vertex_mm: list, x_edge: int | None = None, y_edge: int | None = None,
                                flip_x: bool = False, flip_y: bool = False, name: str = "CoordinateSystem") -> dict:
    """Name a coordinate system at a corner of the part, for exports, CNC or measuring.

    vertex_mm is the corner; x_edge and y_edge (list_edges indexes) give its axes'
    directions, flip_x / flip_y turn them round. Without edges it stands like the part's.
    """
    return await _call(_session.add_coordinate_system, vertex_mm, x_edge, y_edge, flip_x, flip_y, name)


@mcp.tool()
async def section_properties(faces: list) -> dict:
    """Area, centroid and second moments of area of planar faces in one plane, for hand calculations.

    faces: '+x', '#k', ...; cut the part first to get at an inner section. The
    moments are about axes through the centroid along the part's x, y, z;
    principal_mm4 are the smallest and largest in the plane.
    """
    return await _call(_session.section_properties, faces)


@mcp.tool()
async def check_geometry() -> dict:
    """Ask SolidWorks whether the bodies are sound: faulty faces and edges, failing features. Do this after an
    import or before export.
    """
    return await _call(_session.check_geometry)


@mcp.tool()
async def analyze_draft(pull: str = "+z", min_deg: float = 1.0) -> dict:
    """How far each face slopes against the pull direction of a mould: 90 faces it, 0 is a wall along it, negative
    faces away.

    needs_draft lists walls under min_deg and faces that turn from one side to the other.
    """
    return await _call(_session.analyze_draft, pull, min_deg)


@mcp.tool()
async def add_base_flange(points_mm: list, thickness_mm: float, bend_radius_mm: float | None = None,
                          width_mm: float | None = None, k_factor: float = 0.5, plane: str = "front",
                          reverse: bool = False, name: str = "BaseFlange") -> dict:
    """Start a sheet-metal part: a plate, or a bent line extruded to width_mm.

    A closed outline (points [u, v] on plane) is a flat plate. With width_mm the
    points are an open line, bent with bend_radius_mm (default the thickness) at
    its corners. k_factor places the neutral line, which sets the flat length.
    """
    return await _call(_session.add_base_flange, points_mm, thickness_mm, bend_radius_mm, width_mm, k_factor, plane,
                       reverse, name)


@mcp.tool()
async def add_edge_flange(edge: int, length_mm: float, angle_deg: float = 90.0, bend_radius_mm: float | None = None,
                          flip: bool = False, name: str = "EdgeFlange") -> dict:
    """Bend a flange up along a straight edge of the sheet.

    edge: list_edges index, on the large face; length_mm is added beyond the
    sheet's edge line, angle_deg 90 stands square, flip bends to the other side.
    """
    return await _call(_session.add_edge_flange, edge, length_mm, angle_deg, bend_radius_mm, flip, name)


@mcp.tool()
async def add_sketched_bend(sketch: str, angle_deg: float = 90.0, bend_radius_mm: float | None = None,
                            reverse: bool = False, face: str = "+z", name: str = "SketchedBend") -> dict:
    """Bend the sheet along a line drawn on one of its flat faces.

    sketch: a line across the face, drawn with add_sketch on the face's plane;
    face ('+z' or '#k') is that face. reverse bends the other way.
    """
    return await _call(_session.add_sketched_bend, sketch, angle_deg, bend_radius_mm, reverse, face, name)


@mcp.tool()
async def flatten_sheet(flat: bool = True) -> dict:
    """Unfold the sheet-metal part and measure the flat blank; flat=False folds it again."""
    return await _call(_session.flatten_sheet, flat)


@mcp.tool()
async def export_flat_pattern(path: str, bend_lines: bool = True) -> dict:
    """Write the flat pattern as .dxf or .dwg, 1:1, for laser cutting, with its bend lines unless bend_lines=False.
    Save the part first.
    """
    return await _call(_session.export_flat_pattern, path, bend_lines)


@mcp.tool()
async def set_component_state(components: list, state: str | None = None, fixed: bool | None = None,
                              visible: bool | None = None) -> dict:
    """Suppress or resolve components, fix or free them, hide or show them.

    components: list_components names. state: 'suppressed', 'lightweight' or
    'resolved'. What is not given stays as it is.
    """
    return await _call(_session.set_component_state, components, state, fixed, visible)


@mcp.tool()
async def pattern_components(components: list, count: int, axis: str, spacing_mm: float | None = None,
                             angle_deg: float | None = None, name: str = "ComponentPattern") -> dict:
    """Repeat components in a row or a circle, as one feature that follows its originals.

    axis: 'x', 'y' or 'z' of the assembly: the direction of a row (spacing_mm, may
    be negative) or what a circle turns about (angle_deg between neighbours).
    count includes the originals. Free the seeds of mates that would hold copies.
    """
    return await _call(_session.pattern_components, components, count, axis, spacing_mm, angle_deg, name,
                       _allow_pending=True)


@mcp.tool()
async def mirror_components(components: list, plane: str) -> dict:
    """Place mirrored copies of components across the assembly's 'front', 'top' or 'right' plane.

    The same parts are placed again; no opposite-hand part is made, so this suits
    symmetric parts. For a left/right pair mirror the part itself (add_mirror).
    """
    return await _call(_session.mirror_components, components, plane, _allow_pending=True)


@mcp.tool()
async def explode_view(steps: list | None = None, show: bool = True) -> dict:
    """Make an exploded view, or show and collapse the one there is.

    steps: [{"components": ["bolt-1"], "axis": "z", "distance_mm": 50}, ...], done
    in order; a negative distance goes the other way. Without steps, show=True
    explodes and show=False collapses it.
    """
    return await _call(_session.explode_view, steps, show)


@mcp.tool()
async def pack_and_go(folder: str, prefix: str = "", suffix: str = "", drawings: bool = True) -> dict:
    """Copy the current document and all files it uses into an empty folder, the copies referring to each other: to
    share or keep a version.

    prefix and suffix rename the copies. Drawings of the same name lying beside
    the files come along unless drawings=False. Save everything first.
    """
    return await _call(_session.pack_and_go, folder, prefix, suffix, drawings, _allow_pending=True)


@mcp.tool()
async def new_drawing(model_path: str | None = None, sheet: str = "A3", scale: str | None = None,
                      projection: str = "first", views: bool = True, sheet_format: str | None = None) -> dict:
    """Start a drawing of the current (or a saved) model; it becomes the current document.

    Front, top, side and isometric views at the largest standard scale that fits
    the sheet ('A4'..'A0'), in 'first' (Europe, Korea) or 'third' angle projection,
    with SolidWorks' ISO border and title block if installed. views=False leaves
    the sheet empty. The view names returned are what the other drawing tools
    take. Points on a view are MODEL points [x, y, z] in mm (list_edges); at_mm is
    a place on the SHEET [x, y] in mm from its lower left. For a quick dimensioned
    print use make_drawing.
    """
    return await _call(_session.new_drawing, model_path, sheet, scale, projection, views, sheet_format,
                       _allow_pending=True)


@mcp.tool()
async def open_drawing(path: str) -> dict:
    """Open a .slddrw; it becomes the current document (read_drawing shows it)."""
    return await _call(_session.open_drawing, path, _allow_pending=True)


@mcp.tool()
async def save_drawing(path: str) -> dict:
    """Save the drawing as .slddrw, or export .pdf, .dwg, .dxf or a .png to look at. Look at the picture before
    calling a drawing done.
    """
    return await _call(_session.save_drawing, path, _allow_pending=True)


@mcp.tool()
async def add_drawing_sheet(name: str, sheet: str = "A3", scale: str = "1:1") -> dict:
    """Add a sheet to the drawing and turn to it."""
    return await _call(_session.add_drawing_sheet, name, sheet, scale)


@mcp.tool()
async def activate_sheet(name: str) -> dict:
    """Turn to another sheet of the drawing; the drawing tools work on the current one."""
    return await _call(_session.activate_sheet, name)


@mcp.tool()
async def add_drawing_view(view: str, at_mm: list, model_path: str | None = None, scale: str | None = None,
                           configuration: str | None = None) -> dict:
    """Place a view at at_mm on the sheet.

    view: 'front', 'back', 'left', 'right', 'top', 'bottom', 'isometric',
    'trimetric', 'dimetric', or 'projected:<view name>' to unfold a view towards
    at_mm. Without model_path the model of the first view is shown. scale '1:2'
    sets the view apart from the sheet's scale.
    """
    return await _call(_session.add_drawing_view, view, at_mm, model_path, scale, configuration)


@mcp.tool()
async def add_section_view(view: str, line_mm: list, at_mm: list, label: str | None = None, flip: bool = False) -> dict:
    """Cut a view along a line and show the section at at_mm.

    line_mm: two model points, [[x, y, z], [x, y, z]], beyond the part on both
    sides. The label defaults to the next free letter; flip looks the other way.
    """
    return await _call(_session.add_section_view, view, line_mm, at_mm, label, flip)


@mcp.tool()
async def add_detail_view(view: str, center_mm: list, radius_mm: float, at_mm: list, scale: str = "2:1",
                          label: str | None = None) -> dict:
    """Show the round piece of a view about a model point, enlarged ('4:1'), at at_mm."""
    return await _call(_session.add_detail_view, view, center_mm, radius_mm, at_mm, scale, label)


@mcp.tool()
async def import_model_dimensions(view: str | None = None) -> dict:
    """Bring the model's own dimensions into the views, each once, and space them out."""
    return await _call(_session.import_model_dimensions, view, _allow_pending=True)


@mcp.tool()
async def arrange_dimensions(view: str | None = None) -> dict:
    """Space the dimensions of a view, or of all views, evenly round it."""
    return await _call(_session.arrange_dimensions, view)


@mcp.tool()
async def add_drawing_dimension(view: str, points_mm: list, at_mm: list, direction: str = "auto") -> dict:
    """Dimension one edge of a view, or the distance between two.

    points_mm: one or two model points, each on an edge and away from its ends:
    one gives the length or diameter, two the distance. direction: 'auto',
    'horizontal', 'vertical', 'diameter' or 'radius'. at_mm is where the text goes.
    """
    return await _call(_session.add_drawing_dimension, view, points_mm, at_mm, direction)


@mcp.tool()
async def set_dimension_tolerance(name: str, kind: str, upper_mm: float = 0.0, lower_mm: float = 0.0,
                                  hole_fit: str = "", shaft_fit: str = "") -> dict:
    """Tolerance a dimension of the part or drawing: 'symmetric' (upper_mm), 'bilateral', 'limit', 'fit' (hole_fit
    'H7', shaft_fit 'g6'), 'basic', 'min', 'max' or 'none'.

    name as list_dimensions or read_drawing gives it. upper_mm and lower_mm are
    signed offsets, in degrees for an angle. A tolerance on the part's dimension
    follows into its drawings.
    """
    return await _call(_session.set_dimension_tolerance, name, kind, upper_mm, lower_mm, hole_fit, shaft_fit)


@mcp.tool()
async def add_drawing_note(text: str, at_mm: list, view: str | None = None, points_to_mm: list | None = None) -> dict:
    """Write a note at at_mm; with view and points_to_mm (a model point on an edge) it gets a leader.

    Chinese, Japanese and Korean text can break SolidWorks 2021's PDF export:
    save_drawing warns then.
    """
    return await _call(_session.add_drawing_note, text, at_mm, view, points_to_mm)


@mcp.tool()
async def add_datum(label: str, view: str, edge_mm: list, at_mm: list) -> dict:
    """Mark an edge of a view as a datum ('A') for feature control frames."""
    return await _call(_session.add_datum, label, view, edge_mm, at_mm)


@mcp.tool()
async def add_geometric_tolerance(control: str, tolerance_mm: float, view: str, edge_mm: list, at_mm: list,
                                  datums: list | None = None, diameter: bool = False, material: str | None = None) -> dict:
    """Point a feature control frame (ISO 1101) at an edge of a view.

    control: straightness, flatness, circularity, cylindricity, line_profile,
    surface_profile, angularity, perpendicularity, parallelism, position,
    concentricity, symmetry, circular_runout, total_runout. diameter=True for a
    round zone (hole positions); material 'maximum' or 'least' adds the modifier.
    Form controls take no datum, the others need one (add_datum).
    """
    return await _call(_session.add_geometric_tolerance, control, tolerance_mm, view, edge_mm, at_mm, datums,
                       diameter, material)


@mcp.tool()
async def add_surface_finish(roughness: str, view: str, edge_mm: list, at_mm: list, process: str = "machined") -> dict:
    """Put a surface finish symbol ('Ra 1.6') on an edge of a view. process: 'machined', 'unmachined' or 'any'."""
    return await _call(_session.add_surface_finish, roughness, view, edge_mm, at_mm, process)


@mcp.tool()
async def add_center_marks(view: str | None = None) -> dict:
    """Put centre marks on the holes of a view, or of all views, that has none yet."""
    return await _call(_session.add_center_marks, view)


@mcp.tool()
async def add_parts_list(view: str, at_mm: list, kind: str = "top_level", balloons: bool = True) -> dict:
    """Add a parts list (BOM) for a view of an assembly, and balloons numbering the parts in the view.

    at_mm is the table's upper left corner. kind: 'top_level', 'parts' (parts
    only) or 'indented' (with sub-assemblies).
    """
    return await _call(_session.add_parts_list, view, at_mm, kind, balloons, _allow_pending=True)


@mcp.tool()
async def read_drawing() -> dict:
    """Read the current sheet: views, dimensions, notes, and its problems (views off the sheet or overlapping,
    dimensions that lost their edge or cover each other).
    """
    return await _call(_session.read_drawing)


@mcp.tool()
async def lookup_api(query: str, limit: int = 40) -> dict:
    """Search SolidWorks' API as installed here, for run_python: methods with their arguments, properties,
    constants.

    query: words that must all occur, 'IFeatureManager Shell' or 'swEndCond'.
    """
    return await _call(_session.lookup_api, query, limit)


@mcp.tool()
async def import_dxf_sketch(path: str, plane: str = "front", origin_mm: list | None = None,
                            layers: list | None = None, name: str = "DxfSketch") -> dict:
    """Draw the outline of an ASCII .dxf (lines, arcs, circles, polylines) as a sketch, then extrude_sketch or
    cut_sketch it.

    This is how a 2D drawing becomes a part: one view's outline is extruded, the
    others are cut from it. layers limits what is read; origin_mm is the DXF point
    to lay on the part's origin. left_out counts what is not read (text, splines).
    """
    return await _call(_session.import_dxf_sketch, path, plane, origin_mm, layers, name)


@mcp.tool()
async def set_document_units(system: str) -> dict:
    """Show the document in 'mmgs', 'cgs', 'mks' or 'ips' units. The tools keep using mm; sizes do not change."""
    return await _call(_session.set_document_units, system)


@mcp.tool()
async def export_files(files: list | str, folder: str, file_format: str = "step") -> dict:
    """Export many saved parts and assemblies in one go.

    files: a list of paths or a pattern ('C:/robot/*.sldprt'); file_format as in
    export ('step', 'stl', ...). The current document stays current.
    """
    return await _call(_session.export_files, files, folder, file_format, _allow_pending=True)


@mcp.tool()
async def run_macro(path: str, module: str, procedure: str = "main") -> dict:
    """Run a recorded SolidWorks macro (.swp or .dll) the user names. It can do anything in SolidWorks: run only
    macros the user trusts, and nothing is rolled back.
    """
    return await _call(_session.run_macro, path, module, procedure, _allow_pending=True)


_FAMILIES = {
    "configurations": ("get_properties", "set_properties", "list_configurations", "activate_configuration",
                       "add_configuration", "delete_configuration", "rename_feature", "group_features", "roll_back"),
    "shapes": ("add_draft", "add_dome", "cut_revolved_profile", "add_helix", "sweep_along", "scale_bodies",
               "move_bodies", "delete_bodies", "save_body", "delete_faces", "add_cosmetic_thread",
               "add_coordinate_system", "section_properties", "check_geometry", "analyze_draft"),
    "sheet_metal": ("add_base_flange", "add_edge_flange", "add_sketched_bend", "flatten_sheet",
                    "export_flat_pattern"),
    "assembly_extras": ("set_component_state", "pattern_components", "mirror_components", "explode_view",
                        "pack_and_go"),
    "drawings": ("new_drawing", "open_drawing", "save_drawing", "add_drawing_sheet", "activate_sheet",
                 "add_drawing_view", "add_section_view", "add_detail_view", "import_model_dimensions",
                 "arrange_dimensions", "add_drawing_dimension", "set_dimension_tolerance", "add_drawing_note",
                 "add_datum", "add_geometric_tolerance", "add_surface_finish", "add_center_marks", "add_parts_list",
                 "read_drawing"),
    "design_checks": ("check_assembly_order", "check_fasteners", "check_machinability", "tolerance_stack",
                      "export_robot_model"),
    "extras": ("lookup_api", "import_dxf_sketch", "set_document_units", "export_files", "run_macro"),
}
_FAMILY_TOOLS = frozenset(n for names in _FAMILIES.values() for n in names)


def _keep_off_the_list(listed: str) -> None:
    """Take the families off the tool list, but for those named in
    SOLIDWORKS_MCP_LIST ('drawings,shapes' or 'all'): a listed tool's
    description costs the agent context in every session, used or not.
    more_tools describes them when needed and batch runs them."""
    wanted = {f.strip().lower() for f in listed.split(",") if f.strip()}
    unknown = wanted - set(_FAMILIES) - {"all"}
    if unknown:
        sys.exit(f"SOLIDWORKS_MCP_LIST: no tool family {sorted(unknown)}; there are {sorted(_FAMILIES)} and 'all'.")
    for family, names in _FAMILIES.items():
        if family not in wanted and "all" not in wanted:
            for name in names:
                mcp.remove_tool(name)


_keep_off_the_list(os.environ.get("SOLIDWORKS_MCP_LIST", ""))


def _usage(name: str) -> str:
    """How to call a tool: its name and arguments, 'add_dome(face: str, ...)'."""
    signature = inspect.signature(globals()[name]).replace(return_annotation=inspect.Signature.empty)
    return f"{name}{signature}"


@mcp.tool(description="Describe tools that are not on this list; run them with batch: "
                      '{"tool": "new_drawing", "args": {...}}.\n\n'
                      "names: a family below, or some of its tools (cheaper).\n"
                      + "\n".join(f"{family}: {', '.join(names)}" for family, names in _FAMILIES.items()))
async def more_tools(names: list[str] | str) -> dict:
    wanted = [n.strip() for n in (names.split(",") if isinstance(names, str) else names)]
    chosen = list(dict.fromkeys(t for n in wanted for t in _FAMILIES.get(n, (n,))))
    unknown = [n for n in chosen if n not in _FAMILY_TOOLS]
    if unknown or not chosen:
        return {"ok": False, "error": f"No such tools or families: {unknown}. Families: {', '.join(_FAMILIES)}."}
    return {"ok": True, "run_with": "batch", "tools": {_usage(n): inspect.getdoc(globals()[n]) for n in chosen}}


# Tools that work around a held call or would nest: never inside a batch.
_NOT_IN_BATCH = frozenset({"batch", "stop_python", "answer_dialog", "list_dialogs"})
# Echoes of the input and frame details: dropped from all but the last step's result.
_ECHO_KEYS = ("points_mm", "origin_mm", "x_axis", "y_axis", "normal")


def _compact(result):
    """Shorten an intermediate step's result: volume and box instead of the full mass properties."""
    if not isinstance(result, dict):
        return result
    out = {k: v for k, v in result.items() if k not in _ECHO_KEYS}
    mp = out.get("mass_properties")
    if isinstance(mp, dict):
        bb = mp.get("bounding_box_mm") or {}
        out["mass_properties"] = {"volume_mm3": mp.get("volume_mm3"),
                                  "bbox_mm": [bb.get("min_mm"), bb.get("max_mm")]}
    return out


@mcp.tool()
async def batch(steps: list, stop_on_error: bool = True, detail: str = "last") -> dict:
    """Run several tools in one call, in order: one round trip instead of many.

    steps: [{"tool": "open_part", "args": {"path": "..."}},
            {"tool": "set_dimension", "args": {"dimension_name": "D1@Boss", "value_mm": 12}},
            {"tool": "save_part", "args": {}}, {"tool": "close_part"}]
    Any tool except batch, stop_python, answer_dialog and list_dialogs. Each step
    is guarded as on its own: a failed step leaves the part as it was before
    that step; earlier steps stay done. With stop_on_error (default) the batch
    stops at the first failure and reports `failed_step` and the documents
    still open, so a part opened by the batch can be closed. A step held by a
    modal dialog fails the batch with call_on_hold: answer_dialog then returns
    that step's result only; send the remaining steps again. detail "last"
    (default) gives the last step's full result and, for the others, volume
    and bounding box instead of the full mass properties; "all" gives every
    result in full. Check the numbers of every step as you would one by one.
    A pending_step pauses the batch even with stop_on_error=False. Collect
    that step with answer_dialog before sending only the steps after it.
    """
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "error": "steps must be a non-empty list of {tool, args}."}
    results, failed = [], None
    for i, step in enumerate(steps):
        name = step.get("tool") if isinstance(step, dict) else None
        args = (step.get("args") or {}) if isinstance(step, dict) else {}
        fn = globals().get(name) if isinstance(name, str) else None
        if name in _NOT_IN_BATCH or fn is None or not name or name.startswith("_") or not callable(fn)                 or name not in _BATCHABLE:
            res = {"ok": False, "error": f"Step {i}: unknown or non-batchable tool {name!r}."}
        elif not isinstance(args, dict):
            res = {"ok": False, "error": f"Step {i}: args must be an object."}
        else:
            try:
                res = await fn(**args)
            except TypeError as exc:  # wrong or missing argument names
                res = {"ok": False, "error": f"Step {i} ({name}): {exc}. Usage: {_usage(name)}"}
        ok = not (isinstance(res, dict) and res.get("ok") is False)
        results.append({"step": i, "tool": name, **(res if isinstance(res, dict) else {"result": res})})
        if results[-1].get("pending"):
            break
        if not ok and failed is None:
            failed = i
            if stop_on_error:
                break
    if detail != "all":
        results = [r if j == len(results) - 1 else _compact(r) for j, r in enumerate(results)]
    out = {"ok": failed is None, "steps_run": len(results), "steps_total": len(steps), "results": results}
    if results[-1].get("pending"):
        out.update(_pending_result(), pending_step=results[-1]["step"])
        if failed is not None:
            out.update(ok=False, failed_step=failed, error=results[failed].get("error"))
        return out
    if failed is not None:
        out["failed_step"] = failed
        out["error"] = results[failed].get("error")
        if _worker is not None and _worker.pending is not None and not _worker.pending.done():
            # the failed step waits on a dialog: answer_dialog returns that step's result only
            out["call_on_hold"] = True
            out["next"] = (f"Answer the dialog with answer_dialog; it returns step {failed}'s result. "
                           f"Then send steps {failed + 1}.. again.")
        else:
            docs = await _call(_session.list_documents)
            out["documents_open"] = docs.get("documents") if isinstance(docs, dict) else None
    return out


def main() -> None:
    """Entry point: run the MCP server over stdio, or the selftest with --selftest."""
    parser = argparse.ArgumentParser(prog="solidworks-mcp", description="MCP server for a running SolidWorks.")
    parser.add_argument("--selftest", action="store_true",
                        help="check this machine's SolidWorks with a few small parts, print a report and exit")
    selftest = parser.parse_args().selftest
    try:
        if not selftest:
            mcp.run()
        elif _worker is None:
            sys.exit(run_selftest(_session))
        else:
            sys.exit(_worker.submit(lambda: run_selftest(_session)).result())
    finally:
        if _worker is not None:
            _worker.shutdown()


_BATCHABLE = frozenset(n for n, f in list(globals().items())
                        if callable(f) and getattr(f, "__module__", None) == __name__
                        and n in {t.name for t in mcp._tool_manager.list_tools()} | _FAMILY_TOOLS) - _NOT_IN_BATCH

if __name__ == "__main__":
    main()
