"""Sheet metal: a base flange, flanges on its edges, bends on a drawn line, the
flat pattern and its DXF for the laser cutter.

The functions take the session as their first argument and become its methods
(session.py). The edge-flange recipe (its profile sketch drawn by hand) comes
from andrewbartels1/SolidworksMCP-python (MIT); see THIRD_PARTY.md.
"""

import math
import os

import pythoncom
from win32com.client import VARIANT

from . import binding
from .constants import SW_THIS_CONFIGURATION, SW_SUPPRESS_FEATURE, SW_UNSUPPRESS_DEPENDENT
from .errors import SolidWorksError
from .shape_tools import _edge, _features, _pick_faces, _select
from .units import deg_to_rad, m_to_mm, mm_to_m

_K_FACTOR = 2                 # swBendAllowanceTypes_e.swBendAllowanceKFactor
_ONE_DIRECTION = 1            # DirToUse: 0 builds nothing
_DEFAULT_RADIUS, _FLIP = 1, 2  # swInsertEdgeFlangeOptions_e
_MATERIAL_INSIDE = 1          # swFlangePositionTypes_e
_RELIEF_RECTANGULAR = 1       # swSheetMetalReliefTypes_e
_OUTER_SHARP = 1              # swFlangeDimTypes_e
_BEND_CENTERLINE = 0          # swFlangePositionTypes_e: the line is the middle of the bend
_EXPORT_SHEET_METAL = 1       # swExportToDWG_e
_FLAT_GEOMETRY, _BEND_LINES = 1, 4


def _dispatches(items):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [getattr(i, "_oleobj_", i) for i in items])


def _require_sheet_metal(session):
    session._require_part()
    if not any(body.IsSheetMetal() for body in session._part_bodies()):
        raise SolidWorksError("The part is no sheet metal: start with add_base_flange.")


def _thickness_mm(session) -> float:
    for feature in session._iter_features():
        if feature.GetTypeName2() == "SheetMetal":
            data = binding.wrap(feature.GetDefinition(), session._mod.ISheetMetalFeatureData)
            return m_to_mm(data.Thickness)
    raise SolidWorksError("The part has no sheet-metal feature to read the thickness from.")


def add_base_flange(session, points_mm: list, thickness_mm: float, bend_radius_mm: float | None = None,
                    width_mm: float | None = None, k_factor: float = 0.5, plane: str = "front",
                    reverse: bool = False, name: str = "BaseFlange") -> dict:
    """Start a sheet-metal part. A closed outline gives a flat plate; with
    width_mm the points are an open line, bent at its corners and extruded."""
    if thickness_mm <= 0 or not 0 < k_factor < 1:
        raise SolidWorksError("thickness_mm must be positive and k_factor between 0 and 1.")
    radius = thickness_mm if bend_radius_mm is None else bend_radius_mm
    session._require_part()
    model = session._model
    reference, _ = session._plane_at(plane, 0.0)
    model.ClearSelection2(True)
    if not reference.Select2(False, 0):
        raise SolidWorksError(f"Could not select the plane '{plane}'.")
    before = {f.Name for f in session._history()}
    sk = binding.wrap(model.SketchManager, session._mod.ISketchManager)
    if width_mm is None:
        sketch = session._sketch_closed_polygon(sk, points_mm)
    else:
        points = [(float(x), float(y)) for x, y in points_mm]
        if len(points) < 2 or width_mm <= 0:
            raise SolidWorksError("An open line needs at least two points and a positive width_mm.")
        sk.InsertSketch(True)
        try:
            lines = session._draw_polyline(sk, [(mm_to_m(x), mm_to_m(y)) for x, y in points], closed=False)
            sketch = session._define_sketch(sk, lines)
        finally:
            model.ClearSelection2(True)
            sk.InsertSketch(True)
    drawn = [f for f in session._history() if f.Name not in before]
    if not drawn or not drawn[-1].Select2(False, 0):
        raise SolidWorksError("SolidWorks kept no sketch for the flange.")
    allowance = binding.wrap(_features(session).CreateCustomBendAllowance(), session._mod.ICustomBendAllowance)
    allowance.Type, allowance.KFactor = _K_FACTOR, k_factor
    feature = _features(session).InsertSheetMetalBaseFlange2(
        mm_to_m(thickness_mm), reverse, mm_to_m(radius), mm_to_m(width_mm or 0.0), 0.0, False, 0, 0, _ONE_DIRECTION,
        allowance, False, 0, 0.0, 0.0, 0.5, True, False, True, True)
    if feature is None:
        raise SolidWorksError("SolidWorks made no base flange: the line may not cross itself, and each leg must be "
                              "longer than its bends.")
    return session._finish_feature(feature, name, thickness_mm=thickness_mm, bend_radius_mm=radius, k_factor=k_factor,
                                   **sketch)


def add_edge_flange(session, edge: int, length_mm: float, angle_deg: float = 90.0,
                    bend_radius_mm: float | None = None, flip: bool = False, name: str = "EdgeFlange") -> dict:
    """Bend a flange up from a straight edge of the sheet, over its whole width."""
    if length_mm <= 0 or not 0 < angle_deg < 180:
        raise SolidWorksError("length_mm must be positive and angle_deg between 0 and 180.")
    _require_sheet_metal(session)
    model, bend = session._model, _edge(session, edge)
    _select(session, [bend])
    sketch_feature = model.InsertSketchForEdgeFlange(bend, deg_to_rad(angle_deg), flip)
    if sketch_feature is None:
        raise SolidWorksError(f"Edge {edge} takes no flange: use a straight edge of the sheet's large face.")
    binding.wrap(sketch_feature, session._mod.IFeature).Select2(False, 0)
    model.EditSketch()
    manager = binding.wrap(model.SketchManager, session._mod.ISketchManager)
    sketch = binding.wrap(model.GetActiveSketch2(), session._mod.ISketch)
    try:
        _select(session, [bend])
        manager.SketchUseEdge(False)
        line = binding.wrap((sketch.GetSketchSegments() or (None,))[0], session._mod.ISketchLine)
        start, end = (binding.wrap(p, session._mod.ISketchPoint) for p in (line.GetStartPoint2(), line.GetEndPoint2()))
        rise = mm_to_m(length_mm)
        corners = [(start.X, start.Y), (start.X, start.Y + rise), (end.X, end.Y + rise), (end.X, end.Y)]
        manager.AddToDB = True
        for (x1, y1), (x2, y2) in zip(corners, corners[1:]):
            manager.CreateLine(x1, y1, 0.0, x2, y2, 0.0)
        manager.AddToDB = False
        session._fix_sketch(manager, [binding.wrap(s, session._mod.ISketchSegment)
                                      for s in sketch.GetSketchSegments() or ()])
    finally:
        manager.AddToDB = False
        model.ClearSelection2(True)
        manager.InsertSketch(True)
    options = (_DEFAULT_RADIUS if bend_radius_mm is None else 0) | (_FLIP if flip else 0)
    feature = _features(session).InsertSheetMetalEdgeFlange2(
        _dispatches([bend]), _dispatches([sketch]), options, deg_to_rad(angle_deg), mm_to_m(bend_radius_mm or 0.0),
        _MATERIAL_INSIDE, mm_to_m(length_mm), _RELIEF_RECTANGULAR, 0.5, 0.0, 0.0, _OUTER_SHARP, None)
    if feature is None:
        raise SolidWorksError(f"SolidWorks made no flange on edge {edge}.")
    return session._finish_feature(feature, name, angle_deg=angle_deg)


def add_sketched_bend(session, sketch: str, angle_deg: float = 90.0, bend_radius_mm: float | None = None,
                      reverse: bool = False, face: str = "+z", name: str = "SketchedBend") -> dict:
    """Bend the sheet along a line drawn on one of its faces (add_sketch on the
    face's plane); `face` is that face, which keeps its place on one side."""
    _require_sheet_metal(session)
    line, fixed = session._sketch_by_name(sketch), _pick_faces(session, face)
    _select(session, fixed)
    if not line.Select2(True, 0):
        raise SolidWorksError(f"Could not select the sketch '{sketch}'.")
    feature = _features(session).InsertSheetMetal3dBend(
        deg_to_rad(angle_deg), bend_radius_mm is None, mm_to_m(bend_radius_mm or 0.0), reverse, _BEND_CENTERLINE, None)
    if feature is None:
        raise SolidWorksError(f"SolidWorks made no bend from '{sketch}': it must hold a line across the flat face "
                              f"{face} and lie in it.")
    return session._finish_feature(binding.wrap(feature, session._mod.IFeature), name, angle_deg=angle_deg)


def _flat_pattern(session):
    for feature in session._iter_features():
        if feature.GetTypeName2() == "FlatPattern":
            return feature
    raise SolidWorksError("The part has no flat pattern.")


def flatten_sheet(session, flat: bool = True) -> dict:
    """Unfold the sheet (or fold it back) and measure it."""
    _require_sheet_metal(session)
    pattern = _flat_pattern(session)
    action = SW_UNSUPPRESS_DEPENDENT if flat else SW_SUPPRESS_FEATURE
    if not pattern.SetSuppression2(action, SW_THIS_CONFIGURATION, None):
        raise SolidWorksError("SolidWorks did not change the flat pattern.")
    rebuilt = bool(session._model.ForceRebuild3(False))
    return {"ok": True, "flat": flat, "rebuild_ok": rebuilt, "thickness_mm": round(_thickness_mm(session), 6),
            "bounding_box_mm": session._bounding_box()}


def export_flat_pattern(session, path: str, bend_lines: bool = True) -> dict:
    """The flat pattern as DXF or DWG, 1:1, ready to cut."""
    _require_sheet_metal(session)
    source = session._model.GetPathName()
    if not source:
        raise SolidWorksError("Save the part first (save_part): the export reads its file.")
    path = os.path.abspath(path)
    if os.path.splitext(path)[1].lower() not in (".dxf", ".dwg"):
        raise SolidWorksError("path must end in .dxf or .dwg.")
    stamp = os.path.getmtime(path) if os.path.isfile(path) else None
    document = binding.wrap(session._model, session._mod.IPartDoc)
    frame = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0])
    document.ExportToDWG2(path, source, _EXPORT_SHEET_METAL, True, frame, False, False,
                          _FLAT_GEOMETRY | (_BEND_LINES if bend_lines else 0), None)
    if not os.path.isfile(path) or os.path.getmtime(path) == stamp:
        raise SolidWorksError(f"SolidWorks did not write {path}.")
    return {"ok": True, "path": path, "bytes": os.path.getsize(path), "bend_lines": bend_lines}


TOOLS = (add_base_flange, add_edge_flange, add_sketched_bend, flatten_sheet, export_flat_pattern)
READ_ONLY = set()
