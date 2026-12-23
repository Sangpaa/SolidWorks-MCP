"""Drawings that stay open to work on: sheets, projected, section and detail
views, dimensions with tolerances, datums, feature control frames, surface
finish, notes, parts lists and balloons, and a check of the finished sheet.

Anything on a view is pointed at with MODEL coordinates in mm (what list_edges
and list_faces print), turned into sheet positions through the view's own
transform; where text goes is given on the SHEET, in mm from its lower left.

The functions take the session as their first argument and become its methods
(session.py). Which SolidWorks calls these take, and how, comes from
andrewbartels1/SolidworksMCP-python (MIT); see THIRD_PARTY.md.
"""

import glob
import math
import os
import re

import pythoncom
from win32com.client import VARIANT

from . import binding
from .constants import (SW_DOC_ASSEMBLY, SW_DOC_DRAWING, SW_IMPORT_ENTIRE_MODEL, SW_INSERT_DIMENSIONS,
                        SW_OPEN_DOC_SILENT, SW_PREF_DEFAULT_TEMPLATE_DRAWING)
from .errors import SolidWorksError
from .units import m_to_mm, mm_to_m

# swDwgPaperSizes_e, width and height in mm
_PAPER = {"A4": (6, 297, 210), "A3": (8, 420, 297), "A2": (9, 594, 420), "A1": (10, 841, 594), "A0": (11, 1189, 841)}
_FORMAT_FILE, _FORMAT_NONE = 12, 13                    # swDwgTemplates_e: custom, none
_SCALES = ((10, 1), (5, 1), (2, 1), (1, 1), (1, 2), (1, 5), (1, 10), (1, 20), (1, 50), (1, 100))  # ISO 5455
_MODEL_VIEWS = ("front", "back", "left", "right", "top", "bottom", "isometric", "trimetric", "dimetric")
_VIEW_TYPES = {1: "sheet", 2: "section", 3: "detail", 4: "projected", 5: "auxiliary", 6: "standard", 7: "model",
               8: "predefined", 9: "relative", 10: "alternate position"}
_MARGIN_MM, _GAP_MM, _TITLE_MM = 20.0, 25.0, 45.0
_DETAIL_CIRCLE = 1
_CENTER_MARK_HOLES = 1                                 # swAutoInsertCenterMarkTypes_e
_CENTER_MARK = 13                                      # swAnnotationType_e
_ALIGN_AUTO = 0                                        # swAlignDimensionType_e.swAlignDimensionType_AutoArrange
_TOLERANCES = {"none": 0, "basic": 1, "bilateral": 2, "limit": 3, "symmetric": 4, "min": 5, "max": 6, "fit": 7}
_CONTROLS = {"straightness": "STRAIGHT", "flatness": "FLAT", "circularity": "CIRC", "cylindricity": "CYL",
             "line_profile": "LPROF", "surface_profile": "SPROF", "angularity": "ANGULAR",
             "perpendicularity": "PERP", "parallelism": "PARA", "position": "POSI", "concentricity": "CONC",
             "symmetry": "SYMMETRY", "circular_runout": "SRUN", "total_runout": "TRUN"}
_FORM = {"straightness", "flatness", "circularity", "cylindricity"}
_MODIFIERS = {None: "", "maximum": "<MOD-MMC>", "least": "<MOD-LMC>"}
_FINISHES = {"any": 0, "machined": 1, "unmachined": 2}  # swSFSymType_e
_BOM_TYPES = {"parts": 1, "top_level": 2, "indented": 3}
_ASIAN = ("korean", "japanese", "chinese", "chinese-simplified")
_ASIAN_LETTERS = ((0x1100, 0x11FF), (0x3040, 0x30FF), (0x3130, 0x318F), (0x3400, 0x9FFF), (0xAC00, 0xD7AF))
_SAVED_AS = (".slddrw", ".pdf", ".dwg", ".dxf", ".png")


def _doubles(values):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in values])


def _drawing(session):
    model = session._require_model()
    if model.GetType() != SW_DOC_DRAWING:
        raise SolidWorksError(f"The current document '{model.GetTitle()}' is no drawing. Call new_drawing, "
                              "open_drawing or activate_document.")
    return binding.wrap(model, session._mod.IDrawingDoc)


def _extension(session):
    return binding.wrap(session._model.Extension, session._mod.IModelDocExtension)


def _sheet(session):
    return binding.wrap(_drawing(session).GetCurrentSheet(), session._mod.ISheet)


def _views(session) -> list:
    """The views on the current sheet, without the sheet itself."""
    view, found = binding.wrap(_drawing(session).GetFirstView(), session._mod.IView), []
    while view is not None:
        view = binding.wrap(view.GetNextView(), session._mod.IView)
        if view is not None:
            found.append(view)
    return found


def _view(session, name):
    found = _views(session)
    for view in found:
        if view.GetName2().lower() == str(name).strip().lower():
            return view
    raise SolidWorksError(f"No view '{name}' on this sheet. Views: {[v.GetName2() for v in found]}.")


def _through(session, transform, point):
    utility = binding.wrap(session._sw.GetMathUtility(), session._mod.IMathUtility)
    moved = binding.wrap(utility.CreatePoint(_doubles(point)), session._mod.IMathPoint).MultiplyTransform(transform)
    return list(binding.wrap(moved, session._mod.IMathPoint).ArrayData)


def _on_sheet(session, view, point_mm):
    """A model point's place on the sheet (metres)."""
    if len(point_mm) != 3:
        raise SolidWorksError(f"A point on the model is [x, y, z] in mm (got {point_mm}).")
    x, y, _ = _through(session, view.ModelToViewTransform, [mm_to_m(c) for c in point_mm])
    return x, y


def _in_view_sketch(session, view, point_mm):
    sketch = binding.wrap(view.GetSketch(), session._mod.ISketch)
    x, y, _ = _through(session, sketch.ModelToSketchTransform, [*_on_sheet(session, view, point_mm), 0.0])
    return x, y


def _place(value, what="at_mm"):
    if value is None or len(value) != 2:
        raise SolidWorksError(f"{what} is [x, y] on the sheet, in mm from its lower left corner.")
    return mm_to_m(value[0]), mm_to_m(value[1])


def _box(outline):
    return [round(m_to_mm(v), 2) for v in outline]


def _view_entry(session, view) -> dict:
    return {"name": view.GetName2(), "type": _VIEW_TYPES.get(view.Type, str(view.Type)), "scale": view.ScaleDecimal,
            "outline_mm": _box(view.GetOutline())}


def _scale_pair(scale) -> tuple:
    try:
        top, bottom = (float(v) for v in str(scale).split(":"))
        if top <= 0 or bottom <= 0:
            raise ValueError
    except ValueError:
        raise SolidWorksError(f"scale is written '1:2' or '2:1' (got '{scale}').") from None
    return top, bottom


def _paper(sheet):
    if str(sheet).upper() not in _PAPER:
        raise SolidWorksError(f"sheet is one of {', '.join(_PAPER)} (got '{sheet}').")
    return _PAPER[str(sheet).upper()]


def _sheet_format(session, sheet) -> str:
    """SolidWorks' own ISO border and title block for a size, or '' if not installed."""
    if sheet.upper() == "A4":  # ISO's A4 stands upright, the sheet lies
        return ""
    folders = [os.path.dirname(session._sw.GetUserPreferenceStringValue(SW_PREF_DEFAULT_TEMPLATE_DRAWING) or ""),
               os.path.join(session._sw.GetExecutablePath(), "lang"),
               os.path.join(os.environ.get("PROGRAMDATA", ""), "SolidWorks")]
    for folder in folders:
        if folder and os.path.isdir(folder):
            for found in glob.glob(os.path.join(folder, "**", f"{sheet.lower()} - iso.slddrt"), recursive=True):
                return found
    return ""


def _model_view_name(document, view) -> str:
    """SolidWorks' name for a view, which is translated: taken by its place in the list."""
    if view not in _MODEL_VIEWS:
        raise SolidWorksError(f"view is one of {', '.join(_MODEL_VIEWS)} (got '{view}').")
    return document.GetModelViewNames()[_MODEL_VIEWS.index(view) + 1]  # the first is 'normal to'


def _wanted_model(session, path):
    """The document a drawing shows: an open one, or opened for it."""
    if path is None:
        document = session._require_model()
        if document.GetType() == SW_DOC_DRAWING:
            raise SolidWorksError("Give model_path: the current document is a drawing.")
        if not document.GetPathName():
            raise SolidWorksError("Save the model first: a drawing refers to its file.")
        return document
    path = os.path.abspath(path)
    found = binding.wrap(session._sw.GetOpenDocumentByName(path), session._mod.IModelDoc2)
    if found is None:
        if not os.path.isfile(path):
            raise SolidWorksError(f"File not found: {path}")
        kind = SW_DOC_ASSEMBLY if path.lower().endswith(".sldasm") else 1
        result = session._sw.OpenDoc6(path, kind, SW_OPEN_DOC_SILENT, "", 0, 0)
        found = binding.wrap(result[0] if isinstance(result, tuple) else result, session._mod.IModelDoc2)
        if found is None:
            raise SolidWorksError(f"Could not open the model: {path}")
    return found


def new_drawing(session, model_path: str | None = None, sheet: str = "A3", scale: str | None = None,
                projection: str = "first", views: bool = True, sheet_format: str | None = None) -> dict:
    """Start a drawing of the current (or a saved) model: front, top, side and
    isometric views, at the largest standard scale that fits."""
    code, width, height = _paper(sheet)
    if projection not in ("first", "third"):
        raise SolidWorksError(f"projection is 'first' or 'third' (got '{projection}').")
    pair = _scale_pair(scale) if scale else None
    if sheet_format and not os.path.isfile(sheet_format):
        raise SolidWorksError(f"No sheet format file {sheet_format}.")
    document = _wanted_model(session, model_path)
    source, iso_name = document.GetPathName(), _model_view_name(document, "isometric")
    front_name = _model_view_name(document, "front")
    session._guard_document_limit()
    template = session._sw.GetUserPreferenceStringValue(SW_PREF_DEFAULT_TEMPLATE_DRAWING)
    previous = session._model
    model = binding.wrap(session._sw.NewDocument(template, code, mm_to_m(width), mm_to_m(height)), session._mod.IModelDoc2)
    if model is None:
        raise SolidWorksError(f"SolidWorks could not start a drawing from the template '{template}'.")
    session._model = model
    try:
        drawing, first = _drawing(session), projection == "first"
        border = sheet_format or _sheet_format(session, str(sheet))
        name = _sheet(session).GetName()

        def setup(top, bottom):
            if not drawing.SetupSheet5(name, code, _FORMAT_FILE if border else _FORMAT_NONE, top, bottom, first, border,
                                       mm_to_m(width), mm_to_m(height), "", False):
                raise SolidWorksError(f"SolidWorks did not set up the {sheet} sheet.")

        setup(*(pair or (1, 1)))
        placed = []
        if views:
            middle = mm_to_m(width / 2), mm_to_m(height / 2)
            front = binding.wrap(drawing.CreateDrawViewFromModelView3(source, front_name, *middle, 0.0), session._mod.IView)
            if front is None:
                raise SolidWorksError("SolidWorks could not place the front view.")
            front.UseSheetScale = True

            def project(dx, dy):
                session._model.ClearSelection2(True)
                _extension(session).SelectByID2(front.GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
                view = binding.wrap(drawing.CreateUnfoldedViewAt3(middle[0] + dx, middle[1] + dy, 0.0, False),
                                    session._mod.IView)
                if view is None:
                    raise SolidWorksError("SolidWorks could not project a view from the front view.")
                return view

            reach = sum(front.GetOutline()[2:]) or 1.0
            top_view, side = project(0.0, -reach if first else reach), project(reach, 0.0)
            iso = binding.wrap(drawing.CreateDrawViewFromModelView3(source, iso_name, *middle, 0.0), session._mod.IView)
            if iso is None:
                raise SolidWorksError("SolidWorks could not place the isometric view.")
            iso.UseSheetScale = True
            session._model.ClearSelection2(True)
            session._model.ForceRebuild3(False)  # until then the views keep a scale of their own
            placed = [front, top_view, side, iso]
            sizes = [[m_to_mm(b[2] - b[0]) / v.ScaleDecimal, m_to_mm(b[3] - b[1]) / v.ScaleDecimal]
                     for v, b in ((v, v.GetOutline()) for v in placed)]
            columns = [max(sizes[0][0], sizes[1][0]), max(sizes[2][0], sizes[3][0])]
            rows = [max(sizes[0][1], sizes[2][1]), max(sizes[1][1], sizes[3][1])]
            free = width - 2 * _MARGIN_MM - _GAP_MM * 2, height - _MARGIN_MM - _TITLE_MM - _GAP_MM * 2
            if pair is None:
                pair = next((s for s in _SCALES if sum(columns) * s[0] / s[1] <= free[0]
                             and sum(rows) * s[0] / s[1] <= free[1]), _SCALES[-1])
                setup(*pair)
            factor = pair[0] / pair[1]
            slack = [(free[0] - sum(columns) * factor) / 3, (free[1] - sum(rows) * factor) / 3]
            left = _MARGIN_MM + _GAP_MM / 2 + slack[0] + columns[0] * factor / 2
            right = width - _MARGIN_MM - _GAP_MM / 2 - slack[0] - columns[1] * factor / 2
            upper, lower = (rows if first else rows[::-1])
            high = height - _MARGIN_MM - _GAP_MM / 2 - slack[1] - upper * factor / 2
            low = _TITLE_MM + _GAP_MM / 2 + slack[1] + lower * factor / 2
            y_front, y_top = (high, low) if first else (low, high)
            for view, at in ((front, (left, y_front)), (top_view, (left, y_top)), (side, (right, y_front)),
                             (iso, (right, y_top))):
                view.Position = _doubles([mm_to_m(c) for c in at])
        session._model.ForceRebuild3(False)
    except BaseException:
        title = model.GetTitle()
        session._model = previous
        session._sw.CloseDoc(title)
        raise
    top, bottom = _sheet(session).GetProperties2()[2:4]
    return {"ok": True, "title": model.GetTitle(), "model": source, "sheet": name, "sheet_mm": [width, height],
            "scale": f"{top:g}:{bottom:g}", "projection": projection, "sheet_format": border or None,
            "views": [_view_entry(session, v) for v in placed]}


def open_drawing(session, path: str) -> dict:
    """Open a .slddrw; it becomes the current document."""
    path = os.path.abspath(path)
    if not path.lower().endswith(".slddrw") or not os.path.isfile(path):
        raise SolidWorksError(f"No .slddrw file at {path}.")
    session._ensure()
    session._guard_document_limit(path)
    result = session._sw.OpenDoc6(path, SW_DOC_DRAWING, SW_OPEN_DOC_SILENT, "", 0, 0)
    model = binding.wrap(result[0] if isinstance(result, tuple) else result, session._mod.IModelDoc2)
    if model is None:
        raise SolidWorksError(f"Could not open the drawing: {path}")
    session._model = model
    return {"ok": True, "title": model.GetTitle(), "path": path, "sheets": list(_drawing(session).GetSheetNames())}


def save_drawing(session, path: str) -> dict:
    """Save the drawing (.slddrw), or export it: .pdf, .dwg, .dxf,
    or the current sheet as a picture to look at (.png)."""
    _drawing(session)
    path = os.path.abspath(path)
    if not path.lower().endswith(_SAVED_AS):
        raise SolidWorksError(f"A drawing is saved as {', '.join(_SAVED_AS)}.")
    session._write_via_saveas3(path, session._model)
    result = {"ok": True, "path": path, "bytes": os.path.getsize(path)}
    if path.lower().endswith((".pdf", ".png")):
        page = binding.wrap(_drawing(session).GetFirstView(), session._mod.IView)
        if any(_has_asian(n.GetText()) and "$PRP" not in n.PropertyLinkedText  # the title block's do no harm
               for v in (page, *_views(session)) for n in _notes(session, v)):
            result["warning"] = ("The sheet has Chinese, Japanese or Korean notes. SolidWorks 2021 was seen to leave out "
                                 "everything drawn after the first one: look at the file, and write them in Latin "
                                 "letters if lines are missing.")
    return result


def add_drawing_sheet(session, name: str, sheet: str = "A3", scale: str = "1:1") -> dict:
    """Add a sheet to the drawing and turn to it."""
    drawing, (code, width, height), pair = _drawing(session), _paper(sheet), _scale_pair(scale)
    if name in drawing.GetSheetNames():
        raise SolidWorksError(f"There is already a sheet '{name}'.")
    first, border = bool(_sheet(session).GetProperties2()[4]), _sheet_format(session, str(sheet))
    if not drawing.NewSheet4(name, code, _FORMAT_FILE if border else _FORMAT_NONE, *pair, first, border, mm_to_m(width),
                             mm_to_m(height), "", 0.0, 0.0, 0.0, 0.0, 0, 0):
        raise SolidWorksError(f"SolidWorks made no sheet '{name}'.")
    return activate_sheet(session, name)


def activate_sheet(session, name: str) -> dict:
    """Turn to another sheet: the drawing tools work on the current one."""
    drawing = _drawing(session)
    if name not in drawing.GetSheetNames() or not drawing.ActivateSheet(name):
        raise SolidWorksError(f"No sheet '{name}'. Sheets: {list(drawing.GetSheetNames())}.")
    return {"ok": True, "sheet": _sheet(session).GetName(), "sheets": list(drawing.GetSheetNames())}


def add_drawing_view(session, view: str, at_mm: list, model_path: str | None = None, scale: str | None = None,
                     configuration: str | None = None) -> dict:
    """Place one view: a model view ('isometric', 'back', ...), or
    'projected:<view>', which unfolds a view towards at_mm."""
    drawing, (x, y) = _drawing(session), _place(at_mm)
    pair = _scale_pair(scale) if scale else None
    if view.startswith("projected:"):
        parent = _view(session, view.split(":", 1)[1])
        session._model.ClearSelection2(True)
        _extension(session).SelectByID2(parent.GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
        made = drawing.CreateUnfoldedViewAt3(x, y, 0.0, False)
    else:
        if model_path is None:
            present = _views(session)
            if not present:
                raise SolidWorksError("Give model_path: the sheet has no view to take the model from.")
            model_path = present[0].GetReferencedModelName()
        document = _wanted_model(session, model_path)
        made = drawing.CreateDrawViewFromModelView3(document.GetPathName(), _model_view_name(document, view), x, y, 0.0)
    session._model.ClearSelection2(True)
    made = binding.wrap(made, session._mod.IView)
    if made is None:
        raise SolidWorksError(f"SolidWorks could not place the view '{view}'.")
    if configuration is not None:
        made.ReferencedConfiguration = configuration
    if pair:
        made.ScaleDecimal = pair[0] / pair[1]
    else:
        made.UseSheetScale = True
    session._model.ForceRebuild3(False)
    if configuration is not None and made.ReferencedConfiguration != configuration:
        raise SolidWorksError(f"The model has no configuration '{configuration}'.")
    return {"ok": True, "view": _view_entry(session, made)}


def _next_letter(session, label):
    if label:
        return label
    used = {m.group(1) for m in (re.search(r"\b([A-Z])(?:-\1)?$", v.GetName2()) for v in _views(session)) if m}
    return next(c for c in "ABCDEFGHJKLMNPRSTUVWXYZ" if c not in used)


def _label(session, view, text):
    """Rewrite a view's label in English where SolidWorks speaks an Asian
    language: its PDF and PNG exports dropped all that is drawn after the first
    such text, views and border included (SW 2021 SP4.1 on Windows 11, with
    every font tried)."""
    if session._sw.GetCurrentLanguage().lower() not in _ASIAN:
        return
    for note in _notes(session, view):
        if "<VL" in note.PropertyLinkedText:
            note.SetText(text)


def _has_asian(text) -> bool:
    return any(low <= ord(c) <= high for c in text for low, high in _ASIAN_LETTERS)


def add_section_view(session, view: str, line_mm: list, at_mm: list, label: str | None = None,
                     flip: bool = False) -> dict:
    """Cut a view along a line between two points of the model."""
    drawing, parent, (x, y) = _drawing(session), _view(session, view), _place(at_mm)
    if len(line_mm) != 2:
        raise SolidWorksError("line_mm is two model points, [[x, y, z], [x, y, z]].")
    start, end = (_in_view_sketch(session, parent, p) for p in line_mm)
    letter = _next_letter(session, label)
    drawing.ActivateView(parent.GetName2())
    manager = binding.wrap(session._model.SketchManager, session._mod.ISketchManager)
    manager.AddToDB = True
    try:
        line = manager.CreateLine(*start, 0.0, *end, 0.0)
    finally:
        manager.AddToDB = False
    if line is None:
        raise SolidWorksError("The section line could not be drawn: its two points fall together in this view.")
    session._model.ClearSelection2(True)
    binding.wrap(line, session._mod.ISketchSegment).Select4(False, None)
    made = binding.wrap(drawing.CreateSectionViewAt5(x, y, 0.0, letter, 0, None, 0.0), session._mod.IView)
    session._model.ClearSelection2(True)
    if made is None:
        raise SolidWorksError("SolidWorks made no section view: the line must run right across the view.")
    if flip:
        section = binding.wrap(made.GetSection(), session._mod.IDrSection)
        section.SetReversedCutDirection(not section.GetReversedCutDirection())
    _label(session, made, f"SECTION {letter}-{letter}")
    session._model.ForceRebuild3(False)
    return {"ok": True, "label": letter, "view": _view_entry(session, made)}


def add_detail_view(session, view: str, center_mm: list, radius_mm: float, at_mm: list, scale: str = "2:1",
                    label: str | None = None) -> dict:
    """Enlarge a round piece of a view, about a point of the model."""
    drawing, parent, (x, y) = _drawing(session), _view(session, view), _place(at_mm)
    pair, center = _scale_pair(scale), _in_view_sketch(session, parent, center_mm)
    if radius_mm <= 0:
        raise SolidWorksError("radius_mm must be positive.")
    letter = _next_letter(session, label)
    drawing.ActivateView(parent.GetName2())
    manager = binding.wrap(session._model.SketchManager, session._mod.ISketchManager)
    circle = manager.CreateCircleByRadius(*center, 0.0, mm_to_m(radius_mm))
    if circle is None:
        raise SolidWorksError("The detail circle could not be drawn.")
    session._model.ClearSelection2(True)
    binding.wrap(circle, session._mod.ISketchSegment).Select4(False, None)
    made = binding.wrap(drawing.CreateDetailViewAt4(x, y, 0.0, 0, *pair, letter, _DETAIL_CIRCLE, False, False, False, 0),
                        session._mod.IView)
    session._model.ClearSelection2(True)
    if made is None:
        raise SolidWorksError("SolidWorks made no detail view.")
    _label(session, made, f"DETAIL {letter} ({pair[0]:g}:{pair[1]:g})")
    return {"ok": True, "label": letter, "view": _view_entry(session, made)}


def _pick(session, view, point_mm, append=False):
    """Select the edge (or corner) of a view that passes through a model point."""
    _drawing(session).ActivateView(view.GetName2())
    x, y = _on_sheet(session, view, point_mm)
    if not any(_extension(session).SelectByID2("", kind, x, y, 0.0, append, 0, None, 0)
               for kind in ("EDGE", "SILHOUETTE", "VERTEX")):
        raise SolidWorksError(f"View '{view.GetName2()}' shows no edge at {point_mm} mm of the model. Take a point on an "
                              "edge (list_edges), away from its ends.")
    return x, y


def _dimensions(session, view) -> list:
    found, item = [], binding.wrap(view.GetFirstDisplayDimension5(), session._mod.IDisplayDimension)
    while item is not None:
        found.append(item)
        item = binding.wrap(item.GetNext5(), session._mod.IDisplayDimension)
    return found


def _dimension_entry(session, item) -> dict:
    dimension = binding.wrap(item.GetDimension2(0), session._mod.IDimension)
    annotation = binding.wrap(item.GetAnnotation(), session._mod.IAnnotation)
    entry = {"name": "@".join(dimension.FullName.split("@")[:2]), "value": round(dimension.Value, 6),
             "at_mm": [round(m_to_mm(c), 2) for c in annotation.GetPosition()[:2]]}
    if annotation.IsDangling():
        entry["dangling"] = True
    return entry


def import_model_dimensions(session, view: str | None = None) -> dict:
    """Bring in the model's own dimensions, each once, and line them up."""
    drawing = _drawing(session)
    session._model.ClearSelection2(True)
    if view is not None:
        _extension(session).SelectByID2(_view(session, view).GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
    made = drawing.InsertModelAnnotations3(SW_IMPORT_ENTIRE_MODEL, SW_INSERT_DIMENSIONS, view is None, True, False, False) or ()
    session._model.ClearSelection2(True)
    return {**arrange_dimensions(session, view), "imported": len(made)}


def arrange_dimensions(session, view: str | None = None) -> dict:
    """Space the dimensions of a view, or of every view, evenly round it."""
    rows = []
    for each in ([_view(session, view)] if view else _views(session)):
        session._model.ClearSelection2(True)
        items = _dimensions(session, each)
        manager = binding.wrap(session._model.SelectionManager, session._mod.ISelectionMgr)
        for item in items:
            data = binding.wrap(manager.CreateSelectData(), session._mod.ISelectData)
            binding.wrap(item.GetAnnotation(), session._mod.IAnnotation).Select3(True, data)
        if len(items) > 1:
            _extension(session).AlignDimensions(_ALIGN_AUTO, 0.0)
        rows += [{"view": each.GetName2(), **_dimension_entry(session, i)} for i in items]
    session._model.ClearSelection2(True)
    return {"ok": True, "count": len(rows), "dimensions": rows}


def add_drawing_dimension(session, view: str, points_mm: list, at_mm: list, direction: str = "auto") -> dict:
    """Dimension one edge (its length or diameter) or the distance between two,
    each picked by a point of the model on it."""
    calls = {"auto": "AddDimension2", "horizontal": "AddHorizontalDimension2", "vertical": "AddVerticalDimension2",
             "diameter": "AddDiameterDimension2", "radius": "AddRadialDimension2"}
    if direction not in calls:
        raise SolidWorksError(f"direction is one of {', '.join(calls)} (got '{direction}').")
    if len(points_mm) not in (1, 2):
        raise SolidWorksError("points_mm is one or two points of the model.")
    target, (x, y) = _view(session, view), _place(at_mm)
    session._model.ClearSelection2(True)
    for i, point in enumerate(points_mm):
        _pick(session, target, point, append=i > 0)
    made = binding.wrap(getattr(session._model, calls[direction])(x, y, 0.0), session._mod.IDisplayDimension)
    session._model.ClearSelection2(True)
    if made is None:
        raise SolidWorksError("SolidWorks made no dimension between these edges.")
    return {"ok": True, "view": target.GetName2(), **_dimension_entry(session, made)}


def set_dimension_tolerance(session, name: str, kind: str, upper_mm: float = 0.0, lower_mm: float = 0.0,
                            hole_fit: str = "", shaft_fit: str = "") -> dict:
    """Tolerance a dimension of the current part or drawing (degrees for an angle)."""
    if kind not in _TOLERANCES:
        raise SolidWorksError(f"kind is one of {', '.join(_TOLERANCES)} (got '{kind}').")
    if kind == "fit" and not (hole_fit or shaft_fit):
        raise SolidWorksError("A fit needs hole_fit ('H7') or shaft_fit ('g6').")
    if kind == "symmetric" and upper_mm <= 0 or kind in ("bilateral", "limit") and upper_mm <= lower_mm:
        raise SolidWorksError("upper_mm must be above lower_mm (and above 0 for a symmetric tolerance).")
    if session._require_model().GetType() == SW_DOC_DRAWING:
        wanted, items = name.lower(), [(v, i) for v in _views(session) for i in _dimensions(session, v)]
        found = [i for _, i in items if _dimension_entry(session, i)["name"].lower() == wanted]
        if not found:
            raise SolidWorksError(f"No dimension '{name}' on this sheet (read_drawing lists them).")
        dimension = binding.wrap(found[0].GetDimension2(0), session._mod.IDimension)
    else:
        dimension = binding.wrap(session._model.Parameter(name), session._mod.IDimension)
        if dimension is None:
            raise SolidWorksError(f"No dimension '{name}' (list_dimensions shows them).")
    to_si = math.radians if dimension.GetType() == 1 else mm_to_m  # swDimensionParamTypeDoubleAngular
    tolerance = binding.wrap(dimension.Tolerance, session._mod.IDimensionTolerance)
    tolerance.Type = _TOLERANCES[kind]
    if kind == "fit":
        tolerance.SetFitValues(hole_fit, shaft_fit)
        read = tolerance.GetHoleFitValue(), tolerance.GetShaftFitValue()
        if read != (hole_fit, shaft_fit):
            raise SolidWorksError(f"SolidWorks does not know the fit {hole_fit or shaft_fit}: it kept {read}.")
    elif kind in ("bilateral", "limit", "symmetric"):
        low = -upper_mm if kind == "symmetric" else lower_mm
        tolerance.SetValues(to_si(low), to_si(upper_mm))
    session._model.GraphicsRedraw2()
    if tolerance.Type != _TOLERANCES[kind]:
        raise SolidWorksError(f"SolidWorks did not set a {kind} tolerance on '{name}'.")
    return {"ok": True, "dimension": name, "kind": kind, "value": round(dimension.Value, 6),
            **({"hole_fit": hole_fit, "shaft_fit": shaft_fit} if kind == "fit" else
               {"upper_mm": upper_mm, "lower_mm": -upper_mm if kind == "symmetric" else lower_mm})}


def _set_position(session, item, at):
    annotation = binding.wrap(item.GetAnnotation(), session._mod.IAnnotation)
    annotation.SetPosition2(at[0], at[1], 0.0)
    return annotation


def add_drawing_note(session, text: str, at_mm: list, view: str | None = None, points_to_mm: list | None = None) -> dict:
    """A note on the sheet, with a leader if it points to an edge of a view."""
    _drawing(session)
    at = _place(at_mm)
    if not text.strip():
        raise SolidWorksError("The note is empty.")
    session._model.ClearSelection2(True)
    if points_to_mm is not None:
        _pick(session, _view(session, view), points_to_mm)
    else:
        activate_sheet(session, _sheet(session).GetName())  # else the note belongs to the last view used
    note = binding.wrap(session._model.InsertNote(text), session._mod.INote)
    session._model.ClearSelection2(True)
    if note is None:
        raise SolidWorksError("SolidWorks made no note.")
    annotation = _set_position(session, note, at)
    if points_to_mm is not None:
        annotation.SetLeader3(1, 0, True, False, False, False)  # a straight leader from the nearer side
    return {"ok": True, "note": note.GetText(), "at_mm": at_mm}


def add_datum(session, label: str, view: str, edge_mm: list, at_mm: list) -> dict:
    """A datum letter on an edge of a view."""
    if not re.fullmatch(r"[A-Za-z]{1,2}", label):
        raise SolidWorksError(f"A datum is a letter (got '{label}').")
    at, target = _place(at_mm), _view(session, view)
    session._model.ClearSelection2(True)
    _pick(session, target, edge_mm)
    tag = binding.wrap(session._model.InsertDatumTag2(), session._mod.IDatumTag)
    session._model.ClearSelection2(True)
    if tag is None:
        raise SolidWorksError("SolidWorks made no datum there.")
    tag.SetLabel(label.upper())
    _set_position(session, tag, at)
    return {"ok": True, "datum": tag.GetLabel(), "view": target.GetName2()}


def add_geometric_tolerance(session, control: str, tolerance_mm: float, view: str, edge_mm: list, at_mm: list,
                            datums: list | None = None, diameter: bool = False, material: str | None = None) -> dict:
    """A feature control frame (ISO 1101) pointing to an edge of a view."""
    datums = [str(d).upper() for d in datums or []]
    if control not in _CONTROLS:
        raise SolidWorksError(f"control is one of {', '.join(_CONTROLS)} (got '{control}').")
    if tolerance_mm <= 0 or len(datums) > 3 or material not in _MODIFIERS:
        raise SolidWorksError("tolerance_mm must be positive, with up to three datums; material is 'maximum', 'least' or None.")
    if control in _FORM and datums:
        raise SolidWorksError(f"{control} refers to no datum.")
    if control not in _FORM and not datums and control not in ("line_profile", "surface_profile", "position"):
        raise SolidWorksError(f"{control} needs a datum.")
    at, target = _place(at_mm), _view(session, view)
    session._model.ClearSelection2(True)
    _pick(session, target, edge_mm)
    frame = binding.wrap(session._model.InsertGtol(), session._mod.IGtol)
    session._model.ClearSelection2(True)
    if frame is None:
        raise SolidWorksError("SolidWorks made no feature control frame there.")
    frame.SetFrameSymbols2(1, f"<IGTOL-{_CONTROLS[control]}>", diameter, _MODIFIERS[material], False, "", "", "", "")
    frame.SetFrameValues(1, f"{tolerance_mm:g}", "", *[*datums, "", "", ""][:3])
    _set_position(session, frame, at)
    read = [str(v) for v in frame.GetFrameValues(1) or ()]
    if not read or read[0] != f"{tolerance_mm:g}" or [d for d in read[2:5] if d] != datums:
        raise SolidWorksError(f"The frame did not take its values: it reads {read}.")
    return {"ok": True, "control": control, "tolerance_mm": tolerance_mm, "datums": datums, "view": target.GetName2()}


def add_surface_finish(session, roughness: str, view: str, edge_mm: list, at_mm: list, process: str = "machined") -> dict:
    """A surface finish symbol ('Ra 1.6') on an edge of a view."""
    if process not in _FINISHES:
        raise SolidWorksError(f"process is one of {', '.join(_FINISHES)} (got '{process}').")
    at, target = _place(at_mm), _view(session, view)
    session._model.ClearSelection2(True)
    _pick(session, target, edge_mm)
    symbol = _extension(session).InsertSurfaceFinishSymbol3(_FINISHES[process], 1, *at, 0.0, 0, 1, "", "", "", "",
                                                            roughness, "", "")
    session._model.ClearSelection2(True)
    if symbol is None:
        raise SolidWorksError("SolidWorks made no surface finish symbol there.")
    return {"ok": True, "roughness": roughness, "process": process, "view": target.GetName2()}


def add_center_marks(session, view: str | None = None) -> dict:
    """Centre marks on every hole of a view, or of all views, that has none yet
    (many templates mark holes by themselves)."""
    def marks(target):  # GetCenterMarkCount stays 0 (SW 2021)
        return sum(binding.wrap(a, session._mod.IAnnotation).GetType() == _CENTER_MARK
                   for a in target.GetAnnotations() or ())

    counts = {}
    for target in ([_view(session, view)] if view else _views(session)):
        if not marks(target):  # a second pass would lay marks over the first
            target.AutoInsertCenterMarks2(_CENTER_MARK_HOLES, 1, True, True, True, 0.0, 0.0, True, False, 0.0)
        counts[target.GetName2()] = marks(target)
    return {"ok": True, "marks": counts}


def _table_rows(session, table) -> list:
    return [[str(table.Text(r, c) or "") for c in range(table.ColumnCount)] for r in range(table.RowCount)]


def add_parts_list(session, view: str, at_mm: list, kind: str = "top_level", balloons: bool = True) -> dict:
    """A bill of materials for a view of an assembly, its upper left corner at
    at_mm, and balloons numbering the parts in the view."""
    if kind not in _BOM_TYPES:
        raise SolidWorksError(f"kind is one of {', '.join(_BOM_TYPES)} (got '{kind}').")
    drawing, target, at = _drawing(session), _view(session, view), _place(at_mm)
    if not str(target.GetReferencedModelName()).lower().endswith(".sldasm"):
        raise SolidWorksError("A parts list needs a view of an assembly.")
    folder = os.path.join(session._sw.GetExecutablePath(), "lang")
    language = session._sw.GetCurrentLanguage()
    own = "english" if language.lower() in _ASIAN else language  # headings too would break the PDF (see _label)
    templates = (glob.glob(os.path.join(folder, own, "bom-standard.sldbomtbt"))
                 or sorted(glob.glob(os.path.join(folder, "*", "bom-standard.sldbomtbt"))))
    if not templates:
        raise SolidWorksError(f"No bom-standard.sldbomtbt under {folder}.")
    table = target.InsertBomTable4(False, *at, 1, _BOM_TYPES[kind], target.ReferencedConfiguration, templates[0], False,
                                   1 if kind == "indented" else 0, False)
    if table is None:
        raise SolidWorksError("SolidWorks made no parts list.")
    rows, notes = _table_rows(session, binding.wrap(table, session._mod.ITableAnnotation)), ()
    if balloons:
        session._model.ClearSelection2(True)
        drawing.ActivateView(target.GetName2())
        _extension(session).SelectByID2(target.GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
        options = binding.wrap(drawing.CreateAutoBalloonOptions(), session._mod.IAutoBalloonOptions)
        options.IgnoreMultiple = True
        options.InsertMagneticLine = False
        notes = drawing.AutoBalloon5(options) or ()
        session._model.ClearSelection2(True)
    return {"ok": True, "view": target.GetName2(), "rows": rows,
            "balloons": [binding.wrap(n, session._mod.INote).GetText() for n in notes]}


def _notes(session, view) -> list:
    return [n for n in (binding.wrap(raw, session._mod.INote) for raw in (view.GetNotes() or ())) if n is not None]


def read_drawing(session) -> dict:
    """The current sheet as data: views, dimensions, notes, and what is wrong
    with it: views off the sheet or over each other, dimensions left dangling
    or lying on another one."""
    drawing, sheet = _drawing(session), _sheet(session)
    properties = sheet.GetProperties2()
    width, height = m_to_mm(properties[5]), m_to_mm(properties[6])
    views, problems, places = [], [], []
    for view in _views(session):
        entry = _view_entry(session, view)
        entry["model"] = os.path.basename(view.GetReferencedModelName() or "")
        entry["dimensions"] = [_dimension_entry(session, i) for i in _dimensions(session, view)]
        entry["notes"] = [n.GetText() for n in _notes(session, view)]
        x0, y0, x1, y1 = entry["outline_mm"]
        if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
            problems.append(f"View '{entry['name']}' runs off the sheet.")
        for other in views:
            a0, b0, a1, b1 = other["outline_mm"]
            if min(x1, a1) - max(x0, a0) > 0.5 and min(y1, b1) - max(y0, b0) > 0.5:
                problems.append(f"Views '{other['name']}' and '{entry['name']}' overlap.")
        for dimension in entry["dimensions"]:
            if dimension.get("dangling"):
                problems.append(f"Dimension {dimension['name']} in '{entry['name']}' has lost its edge.")
            for name, place in places:
                if math.dist(place, dimension["at_mm"]) < 2.0:
                    problems.append(f"Dimensions {name} and {dimension['name']} lie on each other.")
            places.append((dimension["name"], dimension["at_mm"]))
        views.append(entry)
    page = binding.wrap(drawing.GetFirstView(), session._mod.IView)
    return {"ok": True, "sheet": sheet.GetName(), "sheets": list(drawing.GetSheetNames()), "sheet_mm": [width, height],
            "scale": f"{properties[2]:g}:{properties[3]:g}", "projection": "first" if properties[4] else "third",
            "views": views, "notes": [t for t in (n.GetText() for n in _notes(session, page)) if len(t) > 1], "problems": problems}


TOOLS = (new_drawing, open_drawing, save_drawing, add_drawing_sheet, activate_sheet, add_drawing_view, add_section_view,
         add_detail_view, import_model_dimensions, arrange_dimensions, add_drawing_dimension, set_dimension_tolerance,
         add_drawing_note, add_datum, add_geometric_tolerance, add_surface_finish, add_center_marks, add_parts_list,
         read_drawing)
READ_ONLY = {"save_drawing", "read_drawing"}
