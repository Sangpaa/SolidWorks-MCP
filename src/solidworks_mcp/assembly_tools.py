"""Assembly work beyond placing and mating: component states, patterns, mirrored
components, exploded views and Pack and Go.

The functions take the session as their first argument and become its methods
(session.py). Which SolidWorks calls and selection marks some of them need comes
from andrewbartels1/SolidworksMCP-python (MIT); see THIRD_PARTY.md.
"""

import os
import shutil

import pythoncom
from win32com.client import VARIANT

from . import binding
from .errors import SolidWorksError
from .units import deg_to_rad, mm_to_m

_STATES = {"suppressed": 0, "lightweight": 1, "resolved": 2}  # swComponentSuppressionState_e (fully resolved)
_HIDDEN, _VISIBLE = 0, 1
_THIS_CONFIGURATION = 1
_EXPLODE_ALONG_NORMAL = 2
_AXES = ("x", "y", "z")
_PLANE_ACROSS = {"x": "right", "y": "top", "z": "front"}


def _array(items):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [getattr(i, "_oleobj_", i) for i in items])


def _assembly(session):
    session._require_assembly()
    return binding.wrap(session._model, session._mod.IAssemblyDoc)


def _found(session, names) -> list:
    if not names:
        raise SolidWorksError("Name at least one component.")
    asm = _assembly(session)
    return [session._component_by_name(asm, n) for n in ([names] if isinstance(names, str) else names)]


def _names(session) -> list:
    return [c.Name2 for c in session._components(_assembly(session))]


def _select(session, components, mark=0, clear=True):
    if clear:
        session._model.ClearSelection2(True)
    manager = binding.wrap(session._model.SelectionManager, session._mod.ISelectionMgr)
    data = binding.wrap(manager.CreateSelectData(), session._mod.ISelectData)
    data.Mark = mark
    for component in components:
        if not component.Select4(True, data, False):
            raise SolidWorksError(f"SolidWorks did not select '{component.Name2}'.")


def set_component_state(session, components: list, state: str | None = None, fixed: bool | None = None,
                        visible: bool | None = None) -> dict:
    """Suppress or resolve components, fix them in place or free them, hide or show them."""
    if state is None and fixed is None and visible is None:
        raise SolidWorksError("Give state, fixed or visible.")
    if state is not None and state not in _STATES:
        raise SolidWorksError(f"state is {', '.join(_STATES)} (got '{state}').")
    chosen, asm = _found(session, components), _assembly(session)
    for component in chosen:
        if state is not None:
            component.SetSuppression2(_STATES[state])
        if visible is not None:
            component.SetVisibility(_VISIBLE if visible else _HIDDEN, _THIS_CONFIGURATION, None)
    if fixed is not None:
        _select(session, chosen)
        (asm.FixComponent if fixed else asm.UnfixComponent)()
        session._model.ClearSelection2(True)
    asm.EditRebuild()
    rows = [{"name": c.Name2, "suppressed": bool(c.IsSuppressed()), "fixed": bool(c.IsFixed()),
             "visible": int(c.Visible) == _VISIBLE} for c in chosen]
    wrong = [r["name"] for r in rows if (state is not None and r["suppressed"] != (state == "suppressed"))
             or (fixed is not None and r["fixed"] != fixed)
             or (visible is not None and not r["suppressed"] and r["visible"] != visible)]
    if wrong:
        raise SolidWorksError(f"SolidWorks did not change {wrong}.")
    return {"ok": True, "components": rows}


def pattern_components(session, components: list, count: int, axis: str, spacing_mm: float | None = None,
                       angle_deg: float | None = None, name: str = "ComponentPattern") -> dict:
    """Repeat components along x, y or z (spacing_mm), or round that axis of the
    assembly (angle_deg between neighbours). count includes the originals."""
    if (spacing_mm is None) == (angle_deg is None):
        raise SolidWorksError("Give spacing_mm (a row) or angle_deg (a circle).")
    if count < 2 or axis not in _AXES:
        raise SolidWorksError("count must be at least 2 and axis 'x', 'y' or 'z'.")
    asm, before = _assembly(session), _names(session)
    chosen, line = _found(session, components), _reference_axis(session, axis)
    session._model.ClearSelection2(True)
    if not line.Select2(False, 2):
        raise SolidWorksError("Could not select the pattern's axis.")
    _select(session, chosen, 1, clear=False)
    manager = binding.wrap(session._model.FeatureManager, session._mod.IFeatureManager)
    if spacing_mm is not None:
        feature = manager.FeatureLinearPattern5(
            count, mm_to_m(abs(spacing_mm)), 1, 0.0, spacing_mm < 0, False, "", "", False, False, False, False, False,
            False, True, True, False, False, 0.0, 0.0, False, False)
    else:
        feature = manager.FeatureCircularPattern5(
            count, deg_to_rad(abs(angle_deg)), angle_deg < 0, "", False, False, False, False, False, False, 1, 0.0, "",
            False)
    session._model.ClearSelection2(True)
    if feature is None:
        raise SolidWorksError("SolidWorks made no component pattern.")
    feature = binding.wrap(feature, session._mod.IFeature)
    feature.Name = name
    asm.EditRebuild()
    added = [n for n in _names(session) if n not in before]
    if len(added) != (count - 1) * len(chosen):
        raise SolidWorksError(f"The pattern added {len(added)} components, not {(count - 1) * len(chosen)}.")
    return {"ok": True, "feature": feature.Name, "added": added}


def _reference_axis(session, axis):
    """The assembly's x, y or z axis as a reference axis, made once."""
    label = f"Axis {axis.upper()}"

    def axes():
        return [f for f in session._iter_features() if f.GetTypeName2() == "RefAxis"]

    found = [f for f in axes() if f.Name == label]
    if found:
        return found[0]
    first, second = (session._default_plane(p) for p in session._AXIS_PLANES[axis])
    session._model.ClearSelection2(True)
    if not (first.Select2(False, 0) and second.Select2(True, 0)) or not session._model.InsertAxis2(True):
        raise SolidWorksError(f"Could not make a reference axis along {axis}.")
    made = axes()[-1]
    made.Name = label
    session._model.ClearSelection2(True)
    return made


def mirror_components(session, components: list, plane: str) -> dict:
    """Mirrored copies of components across the assembly's front, top or right
    plane. The same parts are placed mirrored, not turned into opposite-hand
    parts: right for symmetric parts, wrong for a left/right pair."""
    asm, before = _assembly(session), _names(session)
    chosen = _found(session, components)
    reference = session._default_plane(plane)
    orientations = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I4, [0] * len(chosen))
    empty = _array([])
    session._model.ClearSelection2(True)
    asm.MirrorComponents3(reference, _array(chosen), orientations, False, empty, False, empty, 0, "", "", 0, False,
                          False, False)
    session._model.ClearSelection2(True)
    asm.EditRebuild()
    added = [n for n in _names(session) if n not in before]
    if len(added) != len(chosen):
        raise SolidWorksError(f"Mirroring added {len(added)} components, not {len(chosen)}.")
    return {"ok": True, "added": added}


def explode_view(session, steps: list | None = None, show: bool = True) -> dict:
    """An exploded view of the active configuration. steps: [{"components":
    [names], "axis": "x"|"y"|"z", "distance_mm": 50 (negative: the other
    way)}]; without steps, show or collapse the view that is there."""
    asm = _assembly(session)
    manager = binding.wrap(session._model.ConfigurationManager, session._mod.IConfigurationManager)
    configuration = binding.wrap(manager.ActiveConfiguration, session._mod.IConfiguration)
    if steps:
        for i, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("axis") not in _PLANE_ACROSS or not step.get("distance_mm"):
                raise SolidWorksError(f"Step {i} needs components, axis ('x', 'y' or 'z') and distance_mm.")
            _found(session, step.get("components"))
        if not asm.CreateExplodedView():
            raise SolidWorksError("SolidWorks made no exploded view.")
        for i in reversed(range(configuration.GetNumberOfExplodeSteps())):  # it spreads the parts by itself first
            configuration.DeleteExplodeStep(binding.wrap(configuration.GetExplodeStep(i), session._mod.IExplodeStep).Name)
        for i, step in enumerate(steps):
            _select(session, _found(session, step["components"]), 1)
            if not session._default_plane(_PLANE_ACROSS[step["axis"]]).Select2(True, 2):
                raise SolidWorksError("Could not select the explode direction.")
            distance = step["distance_mm"]
            made = configuration.AddExplodeStep2(mm_to_m(abs(distance)), _EXPLODE_ALONG_NORMAL, distance < 0, 0.0, 0,
                                                 False, False, False)
            if (made[0] if isinstance(made, tuple) else made) is None:
                raise SolidWorksError(f"SolidWorks did not take explode step {i}.")
            session._model.ClearSelection2(True)
    views = list(asm.GetExplodedViewNames() or ())
    if not views:
        raise SolidWorksError("The assembly has no exploded view: give steps to make one.")
    asm.ShowExploded2(show, views[-1])
    return {"ok": True, "view": views[-1], "views": views, "exploded": show,
            "bounding_box_mm": session._bounding_box()}


def _references(session, path) -> list:
    """The files a document on disk refers to directly."""
    raw = list(session._sw.GetDocumentDependencies2(path, False, False, False) or ())
    return raw[1::2]


def pack_and_go(session, folder: str, prefix: str = "", suffix: str = "", drawings: bool = True) -> dict:
    """Copy the current document with every file it refers to into one folder,
    the copies referring to each other."""
    model = session._require_model()
    root = model.GetPathName()
    if not root:
        raise SolidWorksError("Save the document first: Pack and Go copies the files on disk.")
    folder = os.path.abspath(folder)
    if os.path.isdir(folder) and os.listdir(folder):
        raise SolidWorksError(f"{folder} is not empty. Give a new or empty folder.")
    # The API's own Pack and Go cannot be called late-bound (GetPackAndGo asks
    # for a parameter it does not have), so the copies are re-referenced here.
    wanted, queue = {}, [root]
    while queue:
        path = queue.pop()
        key = os.path.normcase(path)
        if key in wanted or "^" in os.path.basename(path):  # virtual components live in the assembly's file
            continue
        if not os.path.isfile(path):
            raise SolidWorksError(f"{path} is referred to but not there.")
        wanted[key] = path
        drawing = os.path.splitext(path)[0] + ".slddrw"
        if drawings and os.path.isfile(drawing):
            queue.append(drawing)
        queue += _references(session, path)
    unsaved = [d.GetTitle() for d in session._open_documents()
               if os.path.normcase(d.GetPathName() or "") in wanted and d.GetSaveFlag()]
    if unsaved:
        raise SolidWorksError(f"Save the document first: Pack and Go copies the files on disk, and {unsaved} have "
                              "unsaved changes.")
    targets = {}
    for key, path in wanted.items():
        stem, extension = os.path.splitext(os.path.basename(path))
        targets[key] = os.path.join(folder, f"{prefix}{stem}{suffix}{extension}")
    names = [os.path.normcase(t) for t in targets.values()]
    twice = sorted({os.path.basename(n) for n in names if names.count(n) > 1})
    if twice:
        raise SolidWorksError(f"Files of the same name in different folders cannot share one: {twice}.")
    os.makedirs(folder, exist_ok=True)
    for key, target in targets.items():
        shutil.copyfile(wanted[key], target)
    astray = []
    for key, target in targets.items():
        for reference in _references(session, wanted[key]):
            new = targets.get(os.path.normcase(reference))
            if new is not None:
                session._sw.ReplaceReferencedDocument(target, reference, new)
        inside = os.path.normcase(folder)
        astray += [r for r in _references(session, target)
                   if "^" not in os.path.basename(r) and os.path.normcase(os.path.dirname(r)) != inside]
    if astray:
        raise SolidWorksError(f"The copies in {folder} still refer to files outside it: {sorted(set(astray))}.")
    return {"ok": True, "folder": folder, "files": sorted(os.path.basename(t) for t in targets.values()),
            "bytes": sum(os.path.getsize(t) for t in targets.values())}


TOOLS = (set_component_state, pattern_components, mirror_components, explode_view, pack_and_go)
READ_ONLY = {"pack_and_go"}
