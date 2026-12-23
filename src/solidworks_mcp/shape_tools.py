"""Features and checks beyond the basic solids: drafts, domes, helices, sweeps
along any path, bodies moved, scaled, deleted or saved, faces removed, cosmetic
threads, coordinate systems, section properties and geometry checks.

The functions take the session as their first argument and become its methods
(session.py). Which SolidWorks calls and selection marks some of them need comes
from andrewbartels1/SolidworksMCP-python (MIT); see THIRD_PARTY.md.
"""

import math
import os

import pythoncom
from win32com.client import VARIANT

from . import binding
from .errors import SolidWorksError
from .units import deg_to_rad, m_to_mm, mm_to_m

_SCALE_ABOUT = {"centroid": 0, "origin": 1}       # swScaleType_e
_DELETE_FACE = {"patch": 1, "fill": 2}            # swDeleteFaceOption
_HELIX_PITCH_REVOLUTIONS = 0                      # swHelixDefinedBy_e
_THREAD_BLIND, _THREAD_THROUGH = 0, 1             # swCosmeticThreadEnd: blind, through
_ISO = 8                                          # swWzdHoleStandards_e.swStandardISO


def _all_faces(session) -> list:
    """Every solid face, in the order list_faces counts them."""
    bodies = session._part_bodies()
    if not bodies:
        raise SolidWorksError("The part has no solid body.")
    if len(bodies) > 1:
        bodies = session._bodies_by_name()
    return [binding.wrap(f, session._mod.IFace2) for body in bodies for f in session._body_faces(body)]


def _pick_faces(session, selectors) -> list:
    """Faces by '#k' (list_faces) or direction ('+z', '-x:inner')."""
    if isinstance(selectors, (str, int)):
        selectors = [selectors]
    if not selectors:
        raise SolidWorksError("Give at least one face.")
    faces, out = _all_faces(session), []
    for selector in selectors:
        index = session._face_index(selector)
        if index is None:
            target, side = session._parse_face_selector(str(selector))
            out.append(binding.wrap(session._planar_face_by_normal(session._solid_body(), target, side), session._mod.IFace2))
        elif index >= len(faces):
            raise SolidWorksError(f"Face {selector} is out of range (#0..#{len(faces) - 1}).")
        else:
            out.append(faces[index])
        if out[-1] is None:
            raise SolidWorksError(f"No planar face '{selector}'.")
    return out


def _mark(session, value):
    manager = binding.wrap(session._model.SelectionManager, session._mod.ISelectionMgr)
    data = binding.wrap(manager.CreateSelectData(), session._mod.ISelectData)
    data.Mark = value
    return data


def _select(session, entities, mark=0, clear=True):
    if clear:
        session._model.ClearSelection2(True)
    data = _mark(session, mark)
    for entity in entities:
        if not binding.wrap(entity, session._mod.IEntity).Select4(True, data):
            raise SolidWorksError("SolidWorks did not select one of the faces or edges.")


def _edge(session, index):
    edges = list(session._solid_body().GetEdges() or ())
    if not 0 <= int(index) < len(edges):
        raise SolidWorksError(f"Edge index {index} is out of range (0..{len(edges) - 1}).")
    return binding.wrap(edges[int(index)], session._mod.IEdge)


def _features(session):
    return binding.wrap(session._model.FeatureManager, session._mod.IFeatureManager)


def _new_feature(session, before, what):
    """The feature the history gained since `before` (names): several calls
    return nothing, whether they worked or not."""
    made = [f for f in session._history() if f.Name not in before]
    if not made:
        raise SolidWorksError(what)
    return made[-1]


def _volume(session) -> float:
    return session.get_mass_properties()["mass_properties"]["volume_mm3"]


def add_draft(session, neutral_face: str, faces: list, angle_deg: float, add_material: bool = False,
              name: str = "Draft") -> dict:
    """Slope faces by angle_deg about where they meet the neutral face."""
    if not 0 < angle_deg < 45:
        raise SolidWorksError(f"angle_deg must be between 0 and 45 (got {angle_deg:g}).")
    session._require_part()
    before = _volume(session)
    for flip in (False, True):  # which way is out depends on the neutral face's side: measured, not assumed
        neutral, drafted = _pick_faces(session, neutral_face), _pick_faces(session, faces)
        _select(session, neutral, 1)
        _select(session, drafted, 2, clear=False)
        feature = _features(session).InsertMultiFaceDraft(deg_to_rad(angle_deg), flip, False, 0, False, False)
        if feature is None:
            raise SolidWorksError("SolidWorks made no draft: the faces must meet the neutral face, and the angle be "
                                  "small enough for the part.")
        if (_volume(session) > before) == bool(add_material):
            break
        binding.wrap(feature, session._mod.IFeature).Select2(False, 0)
        binding.wrap(session._model.Extension, session._mod.IModelDocExtension).DeleteSelection2(1)
    result = session._finish_feature(feature, name, angle_deg=angle_deg, faces_drafted=len(drafted))
    if (result["mass_properties"]["volume_mm3"] > before) != bool(add_material):
        raise SolidWorksError(f"The draft cannot {'add' if add_material else 'take away'} material from these faces.")
    return result


def add_dome(session, face: str, height_mm: float, concave: bool = False, elliptical: bool = False,
             name: str = "Dome") -> dict:
    """A dome on a planar face, or a hollow into it."""
    if height_mm <= 0:
        raise SolidWorksError(f"height_mm must be positive (got {height_mm:g}); concave=True goes into the part.")
    session._require_part()
    before = {f.Name for f in session._history()}
    for mark in (1, 0):
        _select(session, _pick_faces(session, face), mark)
        session._model.InsertDome(mm_to_m(height_mm), concave, elliptical)
        if any(f.Name not in before for f in session._history()):
            break
    return session._finish_feature(_new_feature(session, before, f"SolidWorks made no dome on '{face}'."), name)


def cut_revolved_profile(session, profile_mm: list, angle_deg: float = 360.0, name: str = "RevolveCut",
                         corner_radii_mm=None, axis_mm=None) -> dict:
    """Turn away material: add_revolved_profile's profile as a cut (a groove, an O-ring seat)."""
    before = _volume(session)
    result = session.add_revolved_profile(profile_mm, angle_deg, name, corner_radii_mm, axis_mm, cut=True)
    if result["mass_properties"]["volume_mm3"] >= before - 1e-6:
        raise SolidWorksError("The turned profile cut nothing: it lies outside the part.")
    return result


def add_helix(session, plane: str, diameter_mm: float, pitch_mm: float, turns: float, center_mm: list | None = None,
              start_angle_deg: float = 0.0, clockwise: bool = False, reverse: bool = False,
              name: str = "Helix") -> dict:
    """A helix to sweep along (sweep_along): a spring, a coil, a worm."""
    if min(diameter_mm, pitch_mm, turns) <= 0:
        raise SolidWorksError("diameter_mm, pitch_mm and turns must be positive.")
    model = session._require_part()
    model = session._model
    reference, _ = session._plane_at(plane, 0.0)
    model.ClearSelection2(True)
    if not reference.Select2(False, 0):
        raise SolidWorksError(f"Could not select the plane '{plane}'.")
    u, v = center_mm or (0.0, 0.0)
    sk = binding.wrap(model.SketchManager, session._mod.ISketchManager)
    before = {f.Name for f in session._history()}
    sk.InsertSketch(True)
    try:
        circle = session._draw_circle(sk, mm_to_m(u), mm_to_m(v), mm_to_m(diameter_mm / 2))
        sketch = session._define_sketch(sk, circles=[circle])
    finally:
        model.ClearSelection2(True)
        sk.InsertSketch(True)
    base = _new_feature(session, before, "SolidWorks kept no circle for the helix.")
    before.add(base.Name)
    base.Select2(False, 0)
    model.InsertHelix(reverse, clockwise, False, False, _HELIX_PITCH_REVOLUTIONS, 0.0, mm_to_m(pitch_mm), turns,
                      0.0, deg_to_rad(start_angle_deg))
    model.ClearSelection2(True)
    feature = _new_feature(session, before, "SolidWorks made no helix.")
    feature.Name = name
    curve = binding.wrap(feature.GetSpecificFeature2(), session._mod.IReferenceCurve)
    edges = [binding.wrap(e, session._mod.IEdge) for e in (curve.GetSegments() or ())] if curve else []
    start = None
    if edges:
        params = edges[0].GetCurveParams2()
        start = [round(m_to_mm(c), 4) + 0.0 for c in params[:3]]
    return {"ok": True, "feature": feature.Name, "start_mm": start, "height_mm": pitch_mm * turns,
            "length_mm": round(turns * math.hypot(math.pi * diameter_mm, pitch_mm), 3), **sketch}


def sweep_along(session, path: str, profile: str | None = None, diameter_mm: float | None = None,
                cut: bool = False, name: str = "Sweep") -> dict:
    """Sweep a closed sketch, or a circle of diameter_mm, along a sketch or helix."""
    if (profile is None) == (diameter_mm is None):
        raise SolidWorksError("Give profile (a closed sketch) or diameter_mm (a round section), not both.")
    session._require_part()
    if cut:
        volume = _volume(session)
    history = {f.Name: f for f in session._history()}

    def find(what):
        return history.get(what) or session._sketch_by_name(what)

    model = session._model
    model.ClearSelection2(True)
    if profile is not None and not find(profile).Select2(False, 1):
        raise SolidWorksError(f"Could not select the profile '{profile}'.")
    if not find(path).Select2(profile is not None, 4):
        raise SolidWorksError(f"Could not select the path '{path}'.")
    circular, diameter = diameter_mm is not None, mm_to_m(diameter_mm or 0.0)
    if cut:
        feature = _features(session).InsertCutSwept5(
            False, False, 0, False, False, 0, 0, False, 0.0, 0.0, 0, 0, True, True, 0.0, True,
            False, False, False, circular, diameter, 0)
    else:
        feature = _features(session).InsertProtrusionSwept4(
            False, False, 0, False, False, 0, 0, False, 0.0, 0.0, 0, 0, True, True, True, 0.0, True,
            circular, diameter, 0)
    model.ClearSelection2(True)
    if feature is None:
        raise SolidWorksError(f"SolidWorks swept nothing along '{path}'. The profile must be closed and lie across "
                              "the path's start, and may not run into itself in a bend.")
    result = session._finish_feature(feature, name)
    if cut and result["mass_properties"]["volume_mm3"] >= volume - 1e-6:
        raise SolidWorksError("The sweep cut nothing: it lies outside the part.")
    return result


def _bodies(session, names) -> list:
    present = session._bodies_by_name()
    if names is None:
        return present
    by_name = {b.Name: b for b in present}
    missing = [n for n in names if n not in by_name]
    if missing or not names:
        raise SolidWorksError(f"No bodies {missing}. The part has: {sorted(by_name)}.")
    return [by_name[n] for n in names]


def _select_bodies(session, bodies, mark):
    session._model.ClearSelection2(True)
    data = _mark(session, mark)
    for body in bodies:
        if not body.Select2(True, data):
            raise SolidWorksError(f"SolidWorks did not select the body '{body.Name}'.")


def scale_bodies(session, factor, about: str = "origin", bodies: list | None = None, name: str = "Scale") -> dict:
    """Scale bodies by one factor or [x, y, z] (mould shrinkage, a draft at another size)."""
    factors = list(factor) if isinstance(factor, (list, tuple)) else [factor] * 3
    if len(factors) != 3 or min(factors) <= 0:
        raise SolidWorksError(f"factor is one positive number or [x, y, z] (got {factor}).")
    if about not in _SCALE_ABOUT:
        raise SolidWorksError(f"about is {' or '.join(_SCALE_ABOUT)} (got '{about}').")
    session._require_part()
    _select_bodies(session, _bodies(session, bodies), 1)
    feature = _features(session).InsertScale(_SCALE_ABOUT[about], len(set(factors)) == 1, *factors)
    if feature is None:
        raise SolidWorksError("SolidWorks made no scale feature.")
    return session._finish_feature(feature, name, factors=factors)


def move_bodies(session, translate_mm: list | None = None, rotate_deg: list | None = None,
                about_mm: list | None = None, copies: int = 0, bodies: list | None = None,
                name: str = "MoveBody") -> dict:
    """Move bodies by translate_mm, or turn them about the axes through about_mm;
    copies > 0 leaves the originals and repeats the step."""
    if (translate_mm is None) == (rotate_deg is None):
        raise SolidWorksError("Give translate_mm or rotate_deg, not both: SolidWorks applies them in its own order.")
    shift, turn, pivot = translate_mm or [0, 0, 0], rotate_deg or [0, 0, 0], about_mm or [0, 0, 0]
    if any(len(v) != 3 for v in (shift, turn, pivot)):
        raise SolidWorksError("translate_mm, rotate_deg and about_mm are [x, y, z].")
    if sum(1 for a in turn if a) > 1:
        raise SolidWorksError("Turn about one axis at a time: several angles in one feature do not commute.")
    session._require_part()
    _select_bodies(session, _bodies(session, bodies), 1)
    feature = _features(session).InsertMoveCopyBody2(
        *(mm_to_m(v) for v in shift), 0.0, *(mm_to_m(v) for v in pivot),
        *(deg_to_rad(v) for v in reversed(turn)),  # named X, Y, Z, taken as Z, Y, X (measured, SW 2021)
        copies > 0, max(int(copies), 0))
    if feature is None:
        raise SolidWorksError("SolidWorks moved no body.")
    result = session._finish_feature(feature, name)
    return {**result, "bodies": session.list_bodies()["bodies"]}


def delete_bodies(session, bodies: list, keep: bool = False, name: str = "DeleteBody") -> dict:
    """Delete solid bodies, or with keep=True every body but these."""
    session._require_part()
    chosen, present = _bodies(session, bodies), session._bodies_by_name()
    left = len(chosen) if keep else len(present) - len(chosen)
    if left == 0 or left == len(present):
        raise SolidWorksError("That would delete every body, or none.")
    _select_bodies(session, chosen, 0)
    feature = _features(session).InsertDeleteBody2(keep)
    if feature is None:
        raise SolidWorksError("SolidWorks deleted no body.")
    result = session._finish_feature(feature, name)
    now = session.list_bodies()["bodies"]
    if len(now) != left:
        raise SolidWorksError(f"{len(now)} bodies are left, not {left}.")
    return {**result, "bodies": now}


def save_body(session, body: str, path: str) -> dict:
    """Save one body as a part of its own, linked to this one."""
    session._require_part()
    source = session._model
    if not source.GetPathName():
        raise SolidWorksError("Save the part first: the new file is linked to it.")
    path = os.path.abspath(path)
    if not path.lower().endswith(".sldprt"):
        path += ".sldprt"
    if os.path.exists(path):
        raise SolidWorksError(f"{path} already exists. Choose a new file name.")
    session._guard_document_limit()
    _select_bodies(session, _bodies(session, [body]), 0)
    document = binding.wrap(source, session._mod.IPartDoc)
    before = {d.GetTitle() for d in session._open_documents()}
    document.SaveToFile3(path, 1, 1, False, "")  # silent, cut-list properties to the file
    for opened in session._open_documents():
        if opened.GetTitle() not in before:
            session._sw.CloseDoc(opened.GetTitle())
    session._model = source
    if not os.path.isfile(path):
        raise SolidWorksError(f"SolidWorks did not write {path}.")
    return {"ok": True, "body": body, "path": path, "bytes": os.path.getsize(path)}


def delete_faces(session, faces: list, heal: str = "patch", name: str = "DeleteFace") -> dict:
    """Remove faces and close the solid again: a hole, a boss or a fillet of an imported part."""
    if heal not in _DELETE_FACE:
        raise SolidWorksError(f"heal is {' or '.join(_DELETE_FACE)} (got '{heal}').")
    session._require_part()
    before = {f.Name for f in session._history()}
    extension = binding.wrap(session._model.Extension, session._mod.IModelDocExtension)
    for mark in (0, 1):
        _select(session, _pick_faces(session, faces), mark)
        extension.InsertDeleteFace(_DELETE_FACE[heal])
        if any(f.Name not in before for f in session._history()):
            break
    return session._finish_feature(_new_feature(
        session, before, "SolidWorks could not close the solid without these faces; take all faces of the hole or "
        "boss, or heal='fill'."), name)


def add_cosmetic_thread(session, edge: int, size: str, length_mm: float | None = None,
                        name: str = "CosmeticThread") -> dict:
    """The drawing's thread symbol on a round edge (ISO, 'M6x1.0'): no geometry."""
    diameter, pitch = session._parse_thread_size(size)
    session._require_part()
    before = {f.Name for f in session._history()}
    circle = _edge(session, edge)
    curve = binding.wrap(circle.GetCurve(), session._mod.ICurve)
    if not curve.IsCircle():
        raise SolidWorksError(f"Edge {edge} is no circle.")
    held = 2 * m_to_mm(curve.CircleParams[6])
    minor = session._thread_minor_diameter(diameter, pitch)
    external = abs(held - diameter) < abs(held - minor)
    _select(session, [circle])
    end = _THREAD_THROUGH if length_mm is None else _THREAD_BLIND
    spelled = f"M{diameter:g}x{pitch:.1f}" if abs(pitch * 10 - round(pitch * 10)) < 1e-9 else f"M{diameter:g}x{pitch:g}"
    feature = _features(session).InsertCosmeticThread3(
        _ISO, "Machine Threads", spelled, mm_to_m(minor if external else diameter), end,
        mm_to_m(length_mm or 0.0), spelled)
    session._model.ClearSelection2(True)
    if feature is None:
        made = [f for f in session._iter_features() for f in session._sub_features(f) if f.GetTypeName2() == "CosmeticThread"]
        if not made:
            raise SolidWorksError(f"SolidWorks made no cosmetic thread {spelled} on edge {edge} (dia {held:g} mm).")
        feature = made[-1]
    feature = binding.wrap(feature, session._mod.IFeature)
    if feature.Name not in before:
        try:
            feature.Name = name
        except pythoncom.com_error:
            pass
    return {"ok": True, "feature": feature.Name, "size": spelled, "edge_diameter_mm": round(held, 4),
            "thread": "external" if external else "internal"}


def add_coordinate_system(session, vertex_mm: list, x_edge: int | None = None, y_edge: int | None = None,
                          flip_x: bool = False, flip_y: bool = False, name: str = "CoordinateSystem") -> dict:
    """A named frame at a corner of the part, its axes along edges."""
    session._require_part()
    edges = [binding.wrap(e, session._mod.IEdge) for e in session._solid_body().GetEdges() or ()]
    best = None
    for edge in edges:
        for raw in (edge.GetStartVertex(), edge.GetEndVertex()):
            vertex = binding.wrap(raw, session._mod.IVertex)
            if vertex is not None:
                gap = math.dist([m_to_mm(c) for c in vertex.GetPoint()], vertex_mm)
                if best is None or gap < best[0]:
                    best = gap, vertex
    if best is None or best[0] > 0.01:
        raise SolidWorksError(f"No corner of the part at {vertex_mm} mm.")
    before = {f.Name for f in session._history()}
    _select(session, [best[1]], 1)
    for index, mark in ((x_edge, 2), (y_edge, 4)):
        if index is not None:
            _select(session, [_edge(session, index)], mark, clear=False)
    _features(session).InsertCoordinateSystem(flip_x, flip_y, False)
    session._model.ClearSelection2(True)
    feature = _new_feature(session, before, "SolidWorks made no coordinate system there.")
    feature.Name = name
    extension = binding.wrap(session._model.Extension, session._mod.IModelDocExtension)
    transform = binding.wrap(extension.GetCoordinateSystemTransformByName(feature.Name), session._mod.IMathTransform)
    data = transform.ArrayData
    return {"ok": True, "feature": feature.Name, "origin_mm": [round(m_to_mm(v), 4) + 0.0 for v in data[9:12]],
            "x_axis": [round(v, 6) + 0.0 for v in data[0:3]], "y_axis": [round(v, 6) + 0.0 for v in data[3:6]],
            "z_axis": [round(v, 6) + 0.0 for v in data[6:9]]}


def section_properties(session, faces: list) -> dict:
    """Area, centroid and second moments of area of planar faces that lie in one plane."""
    session._require_part()
    chosen = _pick_faces(session, faces)
    extension = binding.wrap(session._model.Extension, session._mod.IModelDocExtension)
    entities = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [getattr(f, "_oleobj_", f) for f in chosen])
    session._model.ClearSelection2(True)  # selected faces are added to the ones given
    raw = extension.GetSectionProperties2(entities)
    session._model.ClearSelection2(True)
    if not raw or int(raw[0]) != 0:
        raise SolidWorksError(f"SolidWorks gave no section properties (status {raw[0] if raw else None}): the faces "
                              "must be planar and lie in one plane.")
    about = dict(zip(("x", "y", "z"), (v * 1e12 for v in raw[5:8])))
    return {"ok": True, "area_mm2": raw[1] * 1e6, "centroid_mm": [m_to_mm(v) for v in raw[2:5]],
            "second_moments_mm4": about, "polar_mm4": raw[11] * 1e12,
            "principal_mm4": sorted(v * 1e12 for v in raw[13:15])}


def check_geometry(session) -> dict:
    """SolidWorks' own body check: faulty faces and edges, open bodies."""
    session._require_part()
    rows = []
    for body in session._bodies_by_name():
        fault = binding.wrap(body.Check3, session._mod.IFaultEntity)
        count = int(fault.Count) if fault is not None else 0
        rows.append({"body": body.Name, "faults": count, "codes": [int(fault.ErrorCode(i)) for i in range(count)]})
    failing = session._failing_features()
    return {"ok": True, "sound": not failing and not any(r["faults"] for r in rows), "bodies": rows,
            "failing_features": failing}


def analyze_draft(session, pull: str = "+z", min_deg: float = 1.0) -> dict:
    """Each face's draft against the pull direction of a mould: 90 facing it, 0
    a wall along it, negative facing away. `needs_draft`: walls under min_deg."""
    session._require_part()
    direction = session._parse_direction(pull)
    rows = []
    for i, face in enumerate(_all_faces(session)):
        angles = [math.degrees(math.asin(max(-1.0, min(1.0, sum(n * d for n, d in zip(t[3], direction))))))
                  for t in session._face_triangles(face)]
        if angles:
            rows.append({"face": f"#{i}", "min_deg": round(min(angles), 3), "max_deg": round(max(angles), 3)})
    return {"ok": True, "pull": pull, "min_deg": min_deg, "faces": rows,
            "needs_draft": [r["face"] for r in rows if abs(r["min_deg"]) < min_deg or abs(r["max_deg"]) < min_deg
                            or r["min_deg"] * r["max_deg"] < 0]}


TOOLS = (add_draft, add_dome, cut_revolved_profile, add_helix, sweep_along, scale_bodies, move_bodies, delete_bodies,
         save_body, delete_faces, add_cosmetic_thread, add_coordinate_system, section_properties, check_geometry,
         analyze_draft)
READ_ONLY = {"section_properties", "check_geometry", "analyze_draft", "save_body"}
