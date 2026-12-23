"""Static studies of one part (one or several solid bodies, bonded or bolted) in SOLIDWORKS Simulation, on the MCP COM thread.

The Simulation 2021 makepy wrappers can read the wrong property by DISPID.
Resolve *all* CosmosWorks names on the live interface. Only the native solver
meshes, solves and evaluates stresses, displacements and factors of safety.
"""

import csv
import json
import math
import re
import time
from pathlib import Path

import pythoncom
from win32com.client import VARIANT

from . import binding, contacts
from .constants import SW_DONT_REBUILD_ACTIVE_DOC
from .errors import SolidWorksError

# SOLIDWORKS Simulation 2021, sws* enumerations (cosworks.tlb).
STATIC, FIXED, DIRECT_LOAD = 0, 0, 0
DISTRIBUTED, CONSTANT_WEIGHT = 1, 0
MM, NEWTON, NEWTON_METRE, MPA = 0, 0, 0, 3
STANDARD, HIGH_QUALITY, CURRENT_MESH = 0, 1, 1
STRESS, DISPLACEMENT, VON, URES = 2, 1, 9, 3
VON_MISES_HENCKY, TOP_FACE, USER_LIMIT = 0, 1, 2
STEP = 1
# swsBoltType_e, swsContactType_e, swsConnectorConnectionType_e, swsUnitSystem_e
SCREW, BONDED, NO_PENETRATION, RIGID, SI = 2, 0, 2, 0, 0
# CreateContactSet takes swsContactSetTypeStaticNonLinear_e also in a linear
# static study (cosworks 29.4): 0 reads back 0, while 2 (swsContactType_e's
# no penetration) reads back 3.
SET_NO_PENETRATION = 0
SOLVERS = {"auto": 0, "direct_sparse": 1, "ffeplus": 2, "intel": 7}  # swsSolverType_e
CONTACTS = {"bonded": BONDED, "no_penetration": NO_PENETRATION}


def _invoke(obj, name, flags, *args):
    ole = getattr(obj, "_oleobj_", obj)
    try:
        return ole.Invoke(ole.GetIDsOfNames(name), 0, flags, flags != pythoncom.DISPATCH_PROPERTYPUT, *args)
    except pythoncom.com_error as exc:
        # Keep HRESULT, description and exception details, including license errors.
        raise SolidWorksError(f"Simulation {name}: {exc}") from exc


def _get(obj, name):
    return _invoke(obj, name, pythoncom.DISPATCH_PROPERTYGET)


def _put(obj, name, value):
    _invoke(obj, name, pythoncom.DISPATCH_PROPERTYPUT, value)


def _call(obj, name, *args):
    return _invoke(obj, name, pythoncom.DISPATCH_METHOD, *args)


def _dispatch_array(objects):
    """SAFEARRAY of VARIANT(VT_DISPATCH), like VBA's Array(face1, face2)."""
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT,
                   [VARIANT(pythoncom.VT_DISPATCH, getattr(o, "_oleobj_", o)) for o in objects])


def _out(kind=pythoncom.VT_I4):
    return VARIANT(pythoncom.VT_BYREF | kind, 0.0 if kind == pythoncom.VT_R8 else 0)


def _check(code, method):
    if code != 0:
        raise SolidWorksError(f"Simulation {method} returned error code {code}.")


def _required(value, method):
    if value is None:
        raise SolidWorksError(f"Simulation {method} returned no object or data.")
    return value


def _checked(obj, name, *args):
    error = _out()
    value = _call(obj, name, *args, error)
    _check(error.value, name)
    return _required(value, name)


def _connect(sw):
    """Use an existing add-in when loaded. Load only the running version's DLL."""
    library = Path(sw.GetExecutablePath()) / "Simulation" / "cosworks.dll"
    prog_id = "SldWorks.Simulation"
    report = {"addin": prog_id, "dll": str(library), "load_code": None}
    try:
        try:
            addin = sw.GetAddInObject(prog_id)
        except pythoncom.com_error as exc:
            report["initial_error"] = str(exc)
            addin = None
        if addin is None:
            if not library.is_file():
                raise SolidWorksError(f"Simulation add-in not found: {library}")
            report["load_code"] = sw.LoadAddIn(str(library))
            addin = sw.GetAddInObject(prog_id)
        if addin is None:
            raise SolidWorksError(f"GetAddInObject({prog_id!r}) returned None. Check the Simulation license.")
        cw = _required(_get(addin, "CosmosWorks"), "CosmosWorks")
        report["version"] = str(_required(_get(cw, "VersionNumber"), "VersionNumber"))
        return cw, report
    except Exception as exc:
        raise SolidWorksError(f"Simulation add-in unavailable. {report}. {exc}") from exc


def status(session):
    _, info = _connect(session._ensure())
    return {"ok": True, **info, "solver_verified": False}


def _number(x, field, *, positive=False):
    if (isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
            or (positive and x <= 0)):
        raise SolidWorksError(f"{field} needs a {'positive ' if positive else ''}finite number, got {x!r}.")
    return float(x)


def _vector(values, field):
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise SolidWorksError(f"{field} must be [x, y, z] in the part frame.")
    return [_number(x, field) for x in values]


def _validate(name, fixed_faces, loads, sizes, material, yield_limit_mpa, tol_ratio):
    if (not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,48}", name)
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM\d|LPT\d)", name)):
        raise SolidWorksError("Use 1 to 48 letters, digits, underscores or hyphens for study_name.")
    if not isinstance(material, str) or not material.strip():
        raise SolidWorksError("Specify a material in a SolidWorks .sldmat library.")
    if not isinstance(fixed_faces, list) or not fixed_faces:
        raise SolidWorksError("fixed_faces must contain one or more face selectors.")
    if not isinstance(sizes, list) or not sizes:
        raise SolidWorksError("mesh_sizes_mm must contain one or more element sizes, coarse to fine.")
    for s in sizes:
        _number(s, "mesh_sizes_mm", positive=True)
    if any(a <= b for a, b in zip(sizes, sizes[1:])):
        raise SolidWorksError("mesh_sizes_mm must be strictly decreasing.")
    if _number(tol_ratio, "tolerance_ratio", positive=True) >= 1:
        raise SolidWorksError("tolerance_ratio must be less than 1.")
    if yield_limit_mpa is not None:
        _number(yield_limit_mpa, "yield_limit_mpa", positive=True)
    if not isinstance(loads, list) or not loads:
        raise SolidWorksError("Specify at least one force or torque.")
    normalized = []
    for load in loads:
        if not isinstance(load, dict) or set(load) - {"faces", "point_mm", "force_n", "torque_nm"}:
            raise SolidWorksError("Each load accepts faces, point_mm, force_n and torque_nm.")
        if not isinstance(load.get("faces"), list) or not load["faces"]:
            raise SolidWorksError("Each load requires a nonempty faces list.")
        point = _vector(load.get("point_mm"), "point_mm")
        force = _vector(load.get("force_n", [0, 0, 0]), "force_n")
        moment = _vector(load.get("torque_nm", [0, 0, 0]), "torque_nm")
        if not any(force + moment):
            raise SolidWorksError("A zero load cannot be solved.")
        normalized.append(dict(faces=load["faces"], point_mm=point, force_n=force, torque_nm=moment))
    return normalized


_BOLT_KEYS = {"head_hole", "thread", "head_diameter_mm", "shank_diameter_mm", "preload_n",
              "young_gpa", "poisson", "coupling"}


def _validate_mesh_controls(controls, sizes):
    """[{faces, size_mm (one value or one per mesh size), ratio}] -> size per mesh."""
    if controls is None:
        return []
    if not isinstance(controls, list) or not controls:
        raise SolidWorksError("mesh_controls must be a nonempty list of {faces, size_mm, ratio}.")
    rows = []
    for control in controls:
        if (not isinstance(control, dict) or set(control) - {"faces", "size_mm", "ratio"}
                or not isinstance(control.get("faces"), list) or not control["faces"] or "size_mm" not in control):
            raise SolidWorksError(f"Each mesh control needs faces and size_mm; ratio is optional. Got {control!r}.")
        size = control["size_mm"]
        size = list(size) if isinstance(size, (list, tuple)) else [size] * len(sizes)
        if len(size) != len(sizes):
            raise SolidWorksError("A mesh control's size_mm list needs one size per mesh_sizes_mm entry.")
        size = [_number(s, "mesh control size_mm", positive=True) for s in size]
        if any(s > g for s, g in zip(size, sizes)):
            raise SolidWorksError("A mesh control's size_mm must not exceed the global size of that mesh.")
        ratio = _number(control.get("ratio", 1.5), "mesh control ratio", positive=True)
        if not 1 <= ratio <= 10:
            raise SolidWorksError("Mesh control ratio (growth away from the faces) is 1 to 10.")
        rows.append({"faces": control["faces"], "size_mm": size, "ratio": ratio})
    return rows


def _validate_bolts(bolts, contact, friction=None):
    """Screws through a clearance hole into a threaded hole of another body."""
    if friction is not None and (bolts is None or not 0 < _number(friction, "bolt_friction") <= 1):
        raise SolidWorksError("bolt_friction (0 < mu <= 1) applies to the contact between bolted bodies; give bolts.")
    if contact not in CONTACTS:
        raise SolidWorksError(f"contact is one of {sorted(CONTACTS)}, got {contact!r}.")
    if bolts is None:
        return []
    if not isinstance(bolts, list) or not bolts:
        raise SolidWorksError("bolts must be a nonempty list of screw definitions.")
    if contact == "bonded":
        raise SolidWorksError("Bolts need contact='no_penetration': bonded bodies carry the load "
                              "through the bond and the bolts change nothing.")
    rows = []
    for bolt in bolts:
        if not isinstance(bolt, dict) or set(bolt) - _BOLT_KEYS or not {"head_hole", "thread", "preload_n"} <= set(bolt):
            raise SolidWorksError(f"Each bolt needs head_hole, thread and preload_n; optional "
                                  f"head_diameter_mm, shank_diameter_mm, young_gpa, poisson, coupling. Got {bolt!r}.")
        coupling = bolt.get("coupling", "distributed")
        if coupling not in ("distributed", "rigid"):
            raise SolidWorksError("Bolt coupling is 'distributed' or 'rigid'.")
        poisson = _number(bolt.get("poisson", 0.28), "poisson", positive=True)
        if poisson >= 0.5:
            raise SolidWorksError("poisson must be below 0.5.")
        preload = _number(bolt["preload_n"], "preload_n")
        if preload < 0:
            raise SolidWorksError("preload_n is an axial preload in N, 0 or more.")
        rows.append({"head_hole": bolt["head_hole"], "thread": bolt["thread"],
                     "head_diameter_mm": _number(bolt.get("head_diameter_mm"), "head_diameter_mm", positive=True)
                     if "head_diameter_mm" in bolt else None,
                     "shank_diameter_mm": _number(bolt.get("shank_diameter_mm"), "shank_diameter_mm", positive=True)
                     if "shank_diameter_mm" in bolt else None,
                     "preload_n": preload, "young_gpa": _number(bolt.get("young_gpa", 210), "young_gpa", positive=True),
                     "poisson": poisson, "coupling": coupling})
    return rows


def _material_library(session, name, database):
    if database:
        path = Path(database).resolve()
    else:
        sw = session._sw
        path = Path(sw.GetExecutablePath()) / "lang" / sw.GetCurrentLanguage() / "sldmaterials"
        path /= "solidworks materials.sldmat"
        name = session._localized_material(name, session._local_materials()) or name
    if path.suffix.lower() != ".sldmat" or not path.is_file():
        raise SolidWorksError(f"Material library not found: {path}")
    return str(path), name


def _face_indices(session, faces, selectors):
    """Choose trimmed faces in list_faces order. Reject ambiguous edge picks."""
    picked = []
    for sel in selectors:
        direction, point = sel, None
        if isinstance(sel, dict):
            if set(sel) - {"face", "point_mm"}:
                raise SolidWorksError(f"Unknown face selector options: {sel!r}.")
            direction, point = sel.get("face"), _vector(sel.get("point_mm"), "point_mm")
        elif isinstance(sel, (list, tuple)):
            direction, point = None, _vector(sel, "point_mm")
        elif not isinstance(sel, str):
            raise SolidWorksError(f"Use a direction, '#index' or point_mm for face {sel!r}.")
        index = session._face_index(direction)
        if index is not None:
            if index >= len(faces):
                raise SolidWorksError(f"No face #{index}. Use list_faces on the current part.")
            candidates = [index]
        elif direction is not None:
            target, side = session._parse_face_selector(direction, None if point else "outer")
            # Keep the index alongside each early-bound face. Coplanar split
            # faces require a point or an index, never an arbitrary first face.
            facing = [(i, level) for i, face in enumerate(faces)
                      for _, level in session._planar_faces_facing([face], target)]
            if not facing:
                raise SolidWorksError(f"No plane faces {direction!r}.")
            if side:
                level = (max if side == "outer" else min)(v for _, v in facing)
                facing = [(i, v) for i, v in facing if abs(v - level) < 1e-6]
            candidates = [i for i, _ in facing]
        else:
            candidates = range(len(faces))
        if point is not None:
            candidates = [i for i in candidates
                          if session._off_face_mm(faces[i], point) <= session._ON_FACE_TOLERANCE_MM]
        if len(candidates) != 1:
            raise SolidWorksError(f"{sel!r} matched {len(candidates)} faces. "
                                  "Give a point inside one trimmed face or a list_faces '#index'.")
        if candidates[0] in picked:
            raise SolidWorksError(f"Duplicate face #{candidates[0]} in the same selection.")
        picked.append(candidates[0])
    return picked


def _face_bodies(session):
    """The body name of each face in _all_faces order."""
    bodies = session._bodies_by_name() if len(session._part_bodies()) > 1 else session._part_bodies()
    return [body.Name for body in bodies for _ in session._body_faces(body)]


def _touching_planes(session, faces, owners, first, second):
    """Planar faces of body `first` that lie on a planar face of body `second`
    (opposite normals, same plane within 0.01 mm): (sources, targets)."""
    planes = {}
    for i, face in enumerate(faces):
        if owners[i] in (first, second):
            entry = session._face_entry(i, face)
            if entry.get("type") == "planar":
                n = entry["normal"]
                planes[i] = (n, sum(a * b for a, b in zip(n, entry["center_mm"])))
    sources, targets = [], []
    for i, (n, d) in planes.items():
        if owners[i] != first:
            continue
        for j, (m, e) in planes.items():
            if owners[j] == second and sum(a * b for a, b in zip(n, m)) < -0.9999 and abs(d + e) < 0.01:
                sources += [i] if i not in sources else []
                targets += [j] if j not in targets else []
    return sources, targets


def _all_faces(session):
    """Faces of every solid body, in list_faces order (bodies sorted by name)."""
    bodies = session._bodies_by_name() if len(session._part_bodies()) > 1 else session._part_bodies()
    return [binding.wrap(f, session._mod.IFace2) for body in bodies for f in session._body_faces(body)]


def _selections(session, fixed, loads, bolts=(), controls=()):
    """Resolve every face a study uses, with CommandInProgress set: right after
    a restart it was not, and finding the clamped faces of six bolts took
    23 s instead of 2 s (SolidWorks redraws between COM calls)."""
    switch = getattr(session, "_command_in_progress", None)
    before = switch(True) if switch else None
    try:
        return _resolve(session, fixed, loads, bolts, controls)
    finally:
        if switch:
            switch(before)


def _resolve(session, fixed, loads, bolts=(), controls=()):
    session._require_part()
    if not session._part_bodies():
        raise SolidWorksError("Static studies need a solid body.")
    faces = _all_faces(session)
    fixture = _face_indices(session, faces, fixed)
    used = set(fixture)
    rows = []
    for load in loads:
        ids = _face_indices(session, faces, load["faces"])
        overlap = used.intersection(ids)
        if overlap:
            raise SolidWorksError(f"Faces {sorted(overlap)} already fixed or loaded. "
                                  "Combine force and torque on the same face in one load.")
        used.update(ids)
        rows.append({**load, "face_indices": ids})
    picked = []
    for bolt in bolts:
        head, thread = (_face_indices(session, faces, [bolt[k]])[0] for k in ("head_hole", "thread"))
        picked.append({**bolt, "head_index": head, "thread_index": thread,
                       **_bolt_geometry(session, faces, head, thread)[0]})
        used.update((head, thread))
    refined = [{**c, "face_indices": _face_indices(session, faces, c["faces"])} for c in controls]
    used.update(i for c in refined for i in c["face_indices"])
    out = {"fixed_indices": fixture, "loads": rows,
           "faces": [session._face_entry(i, faces[i]) for i in sorted(used)]}
    if refined:
        out["mesh_controls"] = refined
    if picked:
        out["bolts"] = picked
        owners = _face_bodies(session)
        pairs = []
        for bolt in picked:
            pair = (owners[bolt["head_index"]], owners[bolt["thread_index"]])
            if pair[0] == pair[1]:
                raise SolidWorksError(f"Bolt holes #{bolt['head_index']} and #{bolt['thread_index']} are in one "
                                      f"body ({pair[0]}); a bolt joins two bodies.")
            if pair not in [p["bodies"] for p in pairs]:
                sources, targets = _touching_planes(session, faces, owners, *pair)
                if not sources:
                    raise SolidWorksError(f"No planar faces of {pair[0]} lie on {pair[1]}: nothing to clamp.")
                pairs.append({"bodies": pair, "source_indices": sources, "target_indices": targets})
        # Simulation stops a bolted study without a local contact between the
        # clamped bodies ("contact is not defined for the bolt connector").
        out["bolt_contacts"] = [{**p, "bodies": list(p["bodies"])} for p in pairs]
    return faces, out


def _circle_edges(session, face):
    """(edge, centre mm, radius mm) of the circular edges of a face."""
    rows = []
    for edge in face.GetEdges() or ():
        edge = binding.wrap(edge, session._mod.IEdge)
        curve = binding.wrap(edge.GetCurve(), session._mod.ICurve)
        if curve.IsCircle():
            p = curve.CircleParams
            rows.append((edge, [1000 * x for x in p[:3]], 1000 * p[6]))
    return rows


def _bolt_geometry(session, faces, head, thread):
    """Check that the clearance hole and the threaded hole are coaxial and
    name the hole edge the head sits on: the end of the clearance hole
    farthest from the thread."""
    a, b = (session._face_entry(i, faces[i]).get("cylinder") for i in (head, thread))
    if not a or not b:
        raise SolidWorksError(f"Bolt faces #{head} and #{thread} must both be cylinders (list_faces).")
    axis = a["axis"]
    if abs(sum(x * y for x, y in zip(axis, b["axis"]))) < 0.999:
        raise SolidWorksError(f"Bolt holes #{head} and #{thread} are not parallel.")
    d = [q - p for p, q in zip(a["point_mm"], b["point_mm"])]
    along = sum(x * y for x, y in zip(d, axis))
    off = math.sqrt(max(0.0, sum(x * x for x in d) - along * along))
    if off > 0.1:
        raise SolidWorksError(f"Bolt holes #{head} and #{thread} are {off:.2f} mm off axis.")
    if b["radius_mm"] >= a["radius_mm"]:
        raise SolidWorksError(f"The head hole #{head} (r {a['radius_mm']} mm) must be wider than the "
                              f"threaded hole #{thread} (r {b['radius_mm']} mm).")
    centre = session._face_entry(thread, faces[thread])["center_mm"]
    edges = [e for e in _circle_edges(session, faces[head]) if abs(e[2] - a["radius_mm"]) < 1e-3]
    if len(edges) < 2:
        raise SolidWorksError(f"Head hole #{head} needs two circular end edges; it has {len(edges)}.")
    edges.sort(key=lambda e: -abs(sum((x - c) * u for x, c, u in zip(e[1], centre, axis))))
    return ({"head_edge_center_mm": [round(x, 4) for x in edges[0][1]],
             "hole_radius_mm": a["radius_mm"], "thread_radius_mm": b["radius_mm"]}, edges[0][0])


def _read_components(remote, kind, requested):
    # Plain Invoke with BYREF VARIANTs gives DISP_E_TYPEMISMATCH here; use the
    # typelib's exact signature (long*, then 3 x (long*, double*), void return).
    i4, r8 = (pythoncom.VT_BYREF | pythoncom.VT_I4, 2), (pythoncom.VT_BYREF | pythoncom.VT_R8, 2)
    arg_types = (i4,) + (i4, r8) * 3
    ole = getattr(remote, "_oleobj_", remote)
    name = "Get" + kind + "Values"
    try:
        values = list(ole.InvokeTypes(ole.GetIDsOfNames(name), 0, pythoncom.DISPATCH_METHOD,
                                      (pythoncom.VT_VOID, 0), arg_types, 0, 0, 0.0, 0, 0.0, 0, 0.0))
    except pythoncom.com_error as exc:
        # SW 2021 SP4 (cosworks 29.4) rejects this getter with DISP_E_TYPEMISMATCH for
        # every argument typing tried (raw/typed I4, VT_BOOL, VARIANT). Record it and
        # rely on the post-solve reaction check instead of failing the study.
        return {"requested": list(requested), "readback": None, "readback_error": str(exc)}
    actual = [values[i+1] if values[0] and values[i] else 0.0 for i in (1, 3, 5)]
    if not all(math.isclose(a, b, rel_tol=1e-7, abs_tol=1e-9) for a, b in zip(requested, actual)):
        raise SolidWorksError(f"Remote {kind} read back {actual}, requested {requested}. Solver not started.")
    return actual


def _remote(manager, entities, load):
    """One distributed coupling per selection. Components are totals, global axes."""
    point = load["point_mm"]
    remote = _checked(manager, "AddRemoteLoad", DIRECT_LOAD, entities, MM, *point)
    _call(remote, "RemoteLoadBeginEdit")
    try:
        if not _get(remote, "AllowDistributedCoupling"):
            raise SolidWorksError("This study does not allow distributed coupling for the selected faces.")
        _put(remote, "ConnectionType", DISTRIBUTED)
        _put(remote, "WeightingFactor", CONSTANT_WEIGHT)
        _put(remote, "ForceUnit", NEWTON)
        _put(remote, "MomentUnit", NEWTON_METRE)
        for field, kind in (("force_n", "ForceOrTranslation"), ("torque_nm", "MomentOrRotation")):
            if any(load[field]):
                # 0 = free, 1 = force or moment. 2 would prescribe a motion.
                pairs = [x for v in load[field] for x in (int(v != 0.0), v)]
                _call(remote, "Set" + kind + "ValuesEx", 1, *pairs)
    except Exception:
        try:
            _call(remote, "RemoteLoadEndEdit")
        except Exception:
            pass  # Preserve the original edit error.
        raise
    _check(_call(remote, "RemoteLoadEndEdit"), "RemoteLoadEndEdit")
    for prop, unit in (("LocationUnit", MM), ("ForceOrTranslationUnit", NEWTON),
                       ("MomentOrRotationUnit", NEWTON_METRE)):
        if _get(remote, prop) != unit:
            raise SolidWorksError(f"Unexpected remote {prop}. Solver not started.")
    positions = [_out(pythoncom.VT_R8) for _ in range(3)]
    _call(remote, "GetLocationValues", *positions)
    actual = [x.value for x in positions]
    if not all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(actual, point)):
        raise SolidWorksError(f"Remote point read back {actual} mm, requested {point}. Solver not started.")
    return {"point_mm": actual, "force_n": _read_components(remote, "ForceOrTranslation", load["force_n"]),
            "torque_nm": _read_components(remote, "MomentOrRotation", load["torque_nm"])}


def _bolt(session, manager, faces, bolt):
    """A screw connector: head on the clearance hole's outer edge, thread on the tapped hole."""
    edge = _bolt_geometry(session, faces, bolt["head_index"], bolt["thread_index"])[1]
    connector = _checked(manager, "AddBoltConnector", SCREW, _dispatch_array([edge]),
                         _dispatch_array([faces[bolt["thread_index"]]]))
    _call(connector, "BoltConnectorBeginEdit")
    try:
        wanted = {"BoltUnit": MM, "MaterialSource": 1, "MaterialUnit": SI,
                  "YoungModulus": bolt["young_gpa"] * 1e9, "PoissonsRatio": bolt["poisson"],
                  "PreLoadForceType": 0, "PreLoadForceValue": bolt["preload_n"]}
        if bolt["head_diameter_mm"] is not None:
            wanted["HeadDiameterValue"] = bolt["head_diameter_mm"]
        if bolt["shank_diameter_mm"] is not None:
            wanted["BoltShankDiameterValue"] = bolt["shank_diameter_mm"]
        for prop, value in wanted.items():
            _put(connector, prop, value)
        if bolt["coupling"] == "distributed" and not _get(connector, "AllowDistributedCoupling"):
            raise SolidWorksError("This bolt does not allow distributed coupling; use coupling='rigid'.")
        # Write-only in cosworks 29.4: it cannot be read back.
        _put(connector, "ConnectionType", DISTRIBUTED if bolt["coupling"] == "distributed" else RIGID)
    except Exception:
        try:
            _call(connector, "BoltConnectorEndEdit")
        except Exception:
            pass  # Preserve the original edit error.
        raise
    _check(_call(connector, "BoltConnectorEndEdit"), "BoltConnectorEndEdit")
    read = {prop: _get(connector, prop) for prop in wanted}
    for prop, value in wanted.items():
        if not math.isclose(float(read[prop]), float(value), rel_tol=1e-6, abs_tol=1e-9):
            raise SolidWorksError(f"Bolt {prop} read back {read[prop]}, requested {value}. Solver not started.")
    return {"head_index": bolt["head_index"], "thread_index": bolt["thread_index"],
            "head_diameter_mm": read.get("HeadDiameterValue", _get(connector, "HeadDiameterValue")),
            "shank_diameter_mm": read.get("BoltShankDiameterValue", _get(connector, "BoltShankDiameterValue")),
            "preload_n": bolt["preload_n"], "coupling": bolt["coupling"]}


def _connector_forces(results, name):
    """Simulation's connector force readout for one bolt (SI), raw when its layout is unknown."""
    try:
        raw = _checked(results, "GetConnectorForces2", STEP, name, 0)
    except SolidWorksError as exc:
        return {"error": str(exc)}
    return [float(v) for v in raw]


def _apply_material(study, database, name, limit, body_materials=None):
    """Assign the library material to every Simulation body: {body: (material, properties)}.

    body_materials maps a SolidWorks body name to (database, material); other
    bodies get (database, name). A multi-body part must name its bodies so a
    second material is never left out by mistake."""
    manager = _required(_get(study, "SolidManager"), "SolidManager")
    if _get(manager, "ComponentCount") != 1:
        raise SolidWorksError("Expected one Simulation component.")
    component = _checked(manager, "GetComponentAt", 0)
    count = _get(component, "SolidBodyCount")
    body_materials = dict(body_materials or {})
    if count != 1 and not body_materials:
        raise SolidWorksError(f"This part has {count} solid bodies. Give body_materials "
                              "(list_bodies names; bodies left out get material).")
    applied = {}
    for i in range(count):
        body = _checked(component, "GetSolidBodyAt", i)
        # Simulation names a body "<localized 'Solid Body'> N(<SolidWorks body name>)".
        key = None
        if count != 1:
            label = str(_get(body, "SolidBodyName"))
            key = (re.fullmatch(r".*?\((.*)\)", label) or re.fullmatch(r"(.*)", label)).group(1)
        db, mat = body_materials.get(key, (database, name))
        applied[key] = _body_material(body, db, mat, limit)
    unknown = set(body_materials) - set(applied)
    if unknown:
        raise SolidWorksError(f"body_materials names {sorted(unknown)}, but Simulation's bodies are "
                              f"{sorted(k for k in applied if k)}. Solver not started.")
    return applied


def _body_material(body, database, name, limit):
    # ICWSolidBody.SetLibraryMaterial returns a Boolean (True = applied), not an error code.
    if _call(body, "SetLibraryMaterial", database, name) is not True:
        raise SolidWorksError(f"Simulation SetLibraryMaterial({database!r}, {name!r}) returned False.")
    material = _required(_call(body, "GetSolidBodyMaterial"), "GetSolidBodyMaterial")
    applied = _get(material, "MaterialName")
    if str(applied).strip().casefold() != name.strip().casefold():
        raise SolidWorksError(f"Simulation applied {applied!r} instead of {name!r}.")
    # swsUnitSystemSI. Report actual Simulation values alongside the design
    # limit: a library's yield strength may differ from a project allowance.
    values = {}
    for key, field in (("EX", "elastic_modulus_pa"), ("NUXY", "poisson_ratio"), ("SIGYLD", "yield_pa")):
        dependent = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        value = _call(material, "GetPropertyByName2", 0, key, dependent)
        values[field] = _number(value, f"{name} {key}", positive=key == "EX" or (key == "SIGYLD" and limit is None))
        if dependent.value:
            raise SolidWorksError(f"{name} has temperature-dependent {key}. Specify a constant material.")
    if not -1 < values["poisson_ratio"] < 0.5:
        raise SolidWorksError(f"Invalid Poisson's ratio for {name}: {values['poisson_ratio']}.")
    return applied, values


def _mesh_controls(study, faces, controls, step):
    """Local element size on faces, applied before CreateMesh; read back."""
    mesh = _required(_get(study, "Mesh"), "Mesh")
    rows = []
    for control in controls:
        size = control["size_mm"][step]
        made = _checked(mesh, "ApplyMeshControl", _dispatch_array([faces[i] for i in control["face_indices"]]))
        _call(made, "MeshControlBeginEdit")
        try:
            _put(made, "Units", MM)
            _put(made, "ElementSize", size)
            _put(made, "Ratio", control["ratio"])
        except Exception:
            try:
                _call(made, "MeshControlEndEdit")
            except Exception:
                pass  # Preserve the original edit error.
            raise
        _check(_call(made, "MeshControlEndEdit"), "MeshControlEndEdit")
        got = {p: _get(made, p) for p in ("Units", "ElementSize", "Ratio", "EntityCount")}
        if (got["Units"] != MM or not math.isclose(got["ElementSize"], size, rel_tol=1e-6)
                or not math.isclose(got["Ratio"], control["ratio"], rel_tol=1e-6)
                or got["EntityCount"] != len(control["face_indices"])):
            raise SolidWorksError(f"Mesh control read back {got}, requested {size} mm, ratio {control['ratio']} "
                                  f"on {len(control['face_indices'])} faces. Solver not started.")
        rows.append({"name": _get(made, "Name"), "face_indices": control["face_indices"],
                     "size_mm": size, "ratio": control["ratio"]})
    return rows


def _mesh(study, size, ratio):
    mesh = _required(_get(study, "Mesh"), "Mesh")
    _put(mesh, "MesherType", STANDARD)
    _put(mesh, "Quality", HIGH_QUALITY)
    _put(mesh, "Unit", MM)
    tolerance = size * ratio
    _check(_call(study, "CreateMesh", MM, size, tolerance), "CreateMesh")
    mesh = _required(_get(study, "Mesh"), "Mesh")
    state, nodes, elements = (_get(mesh, p) for p in ("MeshState", "NodeCount", "ElementCount"))
    if state != CURRENT_MESH or nodes <= 0 or elements <= 0:
        raise SolidWorksError(f"No current mesh (state={state}, nodes={nodes}, elements={elements}). "
                              "Solver not started.")
    if (_get(mesh, "MesherType") != STANDARD or _get(mesh, "Quality") != HIGH_QUALITY
            or _get(mesh, "Unit") != MM):
        raise SolidWorksError("Mesh type, quality or units differ from requested settings.")
    # SW 2021 SP4 reports ElementSize/Tolerance in metres even with Unit = mm.
    actual_size, actual_tol = (_get(mesh, p) * 1000.0 for p in ("ElementSize", "Tolerance"))
    if not (math.isclose(actual_size, size, rel_tol=1e-5)
            # SolidWorks kept 0.24 mm when asked for 0.25 at a 5 mm mesh (SW 2021 SP4):
            # a tolerance a few percent off is SolidWorks' choice, not a lost setting.
            and math.isclose(actual_tol, tolerance, rel_tol=0.05)):
        raise SolidWorksError(f"Requested size/tolerance {size}/{tolerance} mm, "
                              f"mesh reports {actual_size}/{actual_tol} mm (read in m x 1000). Solver not started.")
    return {"size_mm": actual_size, "tolerance_mm": actual_tol, "nodes": nodes, "elements": elements,
            "quality": "high", "mesher": "standard"}


def _extrema(values, name, length):
    if not isinstance(values, (list, tuple)) or len(values) != length:
        raise SolidWorksError(f"Unexpected Simulation {name} result: {values!r}")
    values = [_number(v, name) for v in values]
    if length == 4:
        if any(x < 1 or not x.is_integer() for x in values[::2]):
            raise SolidWorksError(f"Invalid {name} node numbers: {values!r}")
    lo, hi = values[1 if length == 4 else 0], values[-1]
    if lo < 0 or hi < lo or hi == 0:
        raise SolidWorksError(f"Invalid {name} extrema: {values!r}")
    return values


def _results(results, limit, yield_pa, timing=None, reaction=True):
    # DispPlane is typed IDispatch: a bare None is a type mismatch in raw Invoke.
    timing = {} if timing is None else timing
    began = time.perf_counter()
    plane = VARIANT(pythoncom.VT_DISPATCH, None)
    stress = _extrema(_checked(results, "GetMinMaxStress", VON, 0, STEP, plane, MPA), "von Mises", 4)
    timing["stress_extrema_s"] = round(time.perf_counter() - began, 2)
    displacement = _extrema(_checked(results, "GetMinMaxDisplacement", URES, STEP, plane, MM), "URES", 4)
    timing["displacement_extrema_s"] = round(time.perf_counter() - began - timing["stress_extrema_s"], 2)
    # GetMinMaxFactorOfSafety*/WithDetailSettings2 return 12 (swsFos_InvalidSelEntityArr)
    # on SW 2021 SP4 for every entity array tried. For a von Mises criterion the minimum
    # FOS is yield / max von Mises, so take it from Simulation's own stress result.
    yield_mpa = limit if limit is not None else yield_pa / 1e6
    if stress[3] <= 0:
        raise SolidWorksError(f"Invalid maximum von Mises stress: {stress[3]}.")
    fos = (yield_mpa / stress[3],)
    if reaction:
        # Total fixture reaction (SI): rows of [node, Fx, Fy, Fz, |F|, Mx, My, Mz, |M|].
        # SolidWorks returns every node of the model here: 1.2 million values and
        # about 30 s on a 133,000-node mesh (the selection variant took as long).
        began = time.perf_counter()
        raw = [float(x) for x in _checked(results, "GetReactionForcesAndMoments", STEP, plane, 0)]
        if len(raw) % 9:
            raise SolidWorksError(f"Unexpected reaction array length {len(raw)}.")
        reaction = [sum(raw[i + k] for i in range(0, len(raw), 9)) for k in (1, 2, 3)]
        timing["reaction_s"] = round(time.perf_counter() - began, 2)
    else:
        reaction = None
    return {"max_von_mises_mpa": stress[3], "stress_node": int(stress[2]),
            "max_displacement_mm": displacement[3], "displacement_node": int(displacement[2]),
            "min_factor_of_safety": fos[0], "fos_basis": "library_yield" if limit is None else "user_yield",
            "fos_method": "yield / Simulation max von Mises (FOS API returns 12 on SW 2021 SP4)",
            "yield_limit_mpa": limit, "reaction_force_n": reaction}



_FACES_PER_READ = 25


def _read_stress(results, faces, group, unread):
    """{node: von Mises MPa} of a group of faces in one call. A call took
    0.6-0.9 s on an 870,000-node mesh for 1 face as for 50, so faces are read
    together; 262 in one call killed SolidWorks (RPC failed, twice). A sliver
    face without a node fails (error 7) the call it is in: the group is then
    halved until that face is alone."""
    if not group:
        return {}
    try:
        raw = [float(v) for v in _checked(results, "GetStressForEntities2", True, VON, STEP,
                                          VARIANT(pythoncom.VT_DISPATCH, None),
                                          _dispatch_array([faces[i] for i in group]), MPA)]
    except SolidWorksError:
        if len(group) == 1:
            unread.append(f"#{group[0]}")
            return {}
        half = len(group) // 2
        return {**_read_stress(results, faces, group[:half], unread),
                **_read_stress(results, faces, group[half:], unread)}
    return dict(zip((int(n) for n in raw[0::2]), _node_values(raw)))


def _read_surface(results, faces, owners, singular):
    """([{"faces", "body", "singular", "nodes"}], ['#k' without a node]): every
    face once, in groups of one body, the singular ones (fixed, loaded,
    touching: `singular`, index sets kept apart) separate from the rest."""
    unread, groups, taken = [], [], set()

    def read(indices, body, is_singular):
        for start in range(0, len(indices), _FACES_PER_READ):
            part = indices[start:start + _FACES_PER_READ]
            groups.append({"faces": part, "body": body, "singular": is_singular,
                           "nodes": _read_stress(results, faces, part, unread)})

    for indices in [*singular, None]:
        for body in dict.fromkeys(owners):
            wanted = range(len(faces)) if indices is None else sorted(indices)
            read([i for i in wanted if owners[i] == body and i not in taken], body, indices is not None)
        taken |= set(indices or ())
    return groups, unread


def _face_with(results, faces, groups, node):
    """'#k' of a face holding the node: its group is halved, five short calls."""
    for group in groups:
        if int(node) in group["nodes"]:
            left = group["faces"]
            while len(left) > 1:
                half = left[:len(left) // 2]
                left = half if int(node) in _read_stress(results, faces, half, []) else left[len(half):]
            return f"#{left[0]}"
    return None


# The fixture reaction comes as nine values for every node of the model: 24 s for
# 130,000 nodes, 529 s for 640,000 (the solve took 59 s). Checked up to here.
REACTION_NODES = 60_000


def _loads_arrived(groups, loads, peak):
    """Raise when a load's faces carry no stress: Simulation lost it (seen in a
    second document of one SolidWorks session, and at some mesh sizes)."""
    for load in loads:
        indices = set(load["face_indices"])
        read = [max(g["nodes"].values()) for g in groups if g["nodes"] and indices & set(g["faces"])]
        if read and max(read) <= 1e-6 * peak:
            raise SolidWorksError(f"The load on {load['faces']} left no stress on its faces: Simulation lost it. "
                                  "Try another mesh size.")


def _peak_face(results, faces, groups, node):
    """A face that holds the peak node. Refine that face with mesh_controls; a
    fixture, load or contact face there is a sign of a singular edge rather
    than a stress concentration. (ICWMesh.GetNodeLocation answered 'Parameter
    not optional' to every call form on SW 2021 SP4.)"""
    face = _face_with(results, faces, groups, node)
    if face:
        return {"node": int(node), "faces": [face]}
    return {"node": int(node), "faces": [], "note": "the peak node is inside the solid, on no face"}


def _body_stresses(groups, applied, limit):
    """Peak nodal von Mises on each body's faces and its yield safety factor.

    The global peak cannot judge a two-material part (6061 next to titanium),
    so each body is checked against its own yield."""
    rows, owners = [], {g["body"] for g in groups}
    for key, (name, props) in applied.items():
        if key not in owners:
            raise SolidWorksError(f"Simulation body {key!r} is not a SolidWorks body ({sorted(owners)}).")
        read = {n: v for g in groups if g["body"] == key for n, v in g["nodes"].items()}
        if not read:
            raise SolidWorksError(f"No stress values on body {key}.")
        yield_mpa = limit if limit is not None else props["yield_pa"] / 1e6
        node = max(read, key=read.get)
        rows.append({"body": key, "material": name, "yield_mpa": yield_mpa, "max_von_mises_mpa": read[node],
                     "factor_of_safety": yield_mpa / read[node], "nodes_read": len(read), "peak_node": node})
    return rows


def _percentile(ordered, share):
    """Nearest-rank percentile of an ascending list."""
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]


def _member_rows(groups, yields):
    """Per body, the surface stress away from fixtures, loads and joints.

    A node on a singular face is dropped from every group, so an edge shared
    with a fixture does not count."""
    dropped = {n for g in groups if g["singular"] for n in g["nodes"]}
    rows = []
    for body in dict.fromkeys(g["body"] for g in groups):
        nodes = {n: v for g in groups if g["body"] == body and not g["singular"]
                 for n, v in g["nodes"].items() if n not in dropped}
        if not nodes:
            continue
        ordered = sorted(nodes.values())
        peak = ordered[-1]
        rows.append({"body": body, "member_max_mpa": peak, "member_safety_factor": yields[body] / peak if peak else None,
                     "p999_mpa": _percentile(ordered, 0.999), "p99_mpa": _percentile(ordered, 0.99),
                     "nodes": len(ordered), "peak_node": max(nodes, key=nodes.get)})
    return rows


def _quick(session, work, *args):
    """work(*args) with CommandInProgress set: hundreds of small COM reads run far faster."""
    switch = getattr(session, "_command_in_progress", None)
    before = switch(True) if switch else None
    try:
        return work(*args)
    finally:
        if switch:
            switch(before)


def _singular_faces(session, faces, owners, selection):
    """Index sets whose edges are singular: fixed, each load's, bolted, and
    faces where bodies of the part touch."""
    sets = [set(selection["fixed_indices"]), *(set(load["face_indices"]) for load in selection["loads"]),
            {i for bolt in selection.get("bolts", ()) for i in (bolt["head_index"], bolt["thread_index"])}]
    if len(set(owners)) > 1:
        sets.append(set(contacts.own_contacts([contacts.face_record(session, f) for f in faces], owners)))
    return [s for s in sets if s]


def _member_stresses(results, faces, groups, yields):
    """The members judged apart from singular edges (see _member_rows), each
    with a face that holds its peak."""
    rows = _member_rows(groups, yields)
    regular = [g for g in groups if not g["singular"]]
    for row in rows:
        row["peak_face"] = _face_with(results, faces, regular, row["peak_node"])
    return {"bodies": rows, "excluded_faces": sum(len(g["faces"]) for g in groups if g["singular"]),
            "basis": "surface nodes not on fixed, loaded, bolted or body-to-body contact faces"}


def _node_values(values):
    """GetStressForEntities2(by node) gives [node, value, node, value, ...]."""
    if len(values) % 2 == 0 and values and all(v.is_integer() and v > 0 for v in values[0::2]):
        return values[1::2]
    raise SolidWorksError(f"Unexpected GetStressForEntities2 layout ({len(values)} values: {values[:6]}).")


def _plots(session, results, folder):
    pictures = {}
    for key, plot_type, component, units in (("von_mises_mpa", STRESS, VON, MPA),
                                            ("displacement_mm", DISPLACEMENT, URES, MM)):
        plot = _checked(results, "CreatePlot", plot_type, component, units, False)
        _check(_call(plot, "ActivatePlot"), "ICWPlot.ActivatePlot")
        path = folder / (key + ".png")
        session.screenshot(str(path))
        with path.open("rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                raise SolidWorksError(f"Invalid Simulation plot at {path}.")
        pictures[key] = str(path)
    if Path(pictures["von_mises_mpa"]).read_bytes() == Path(pictures["displacement_mm"]).read_bytes():
        raise SolidWorksError("The two activated Simulation plots saved identical images. Check graphics.")
    return pictures


def _solve(session, cw, name, folder, database, material, fixed, loads, size, ratio, limit, body_materials=None,
           bolts=(), contact="bonded", friction=None, solver="auto", controls=(), step=0, reaction="auto", plots=True):
    timing, mark = {}, [time.perf_counter()]

    def lap(key):
        now = time.perf_counter()
        timing[key] = round(now - mark[0], 2)
        mark[0] = now

    session._operation_stage = f"{name}: study and material"
    doc = _required(_get(cw, "ActiveDoc"), "ActiveDoc")
    manager = _required(_get(doc, "StudyManager"), "StudyManager")
    index = _get(manager, "StudyCount")
    study = _checked(manager, "CreateNewStudy3", name, STATIC, 0)
    _put(manager, "ActiveStudy", index)
    if (_get(manager, "ActiveStudy") != index or _get(study, "Name") != name
            or _get(study, "AnalysisType") != STATIC):
        raise SolidWorksError(f"Simulation did not activate static study {name}.")
    options = _required(_get(study, "StaticStudyOptions"), "StaticStudyOptions")
    _put(options, "ResultFolder", str(folder))
    if Path(_get(options, "ResultFolder")).resolve() != folder:
        raise SolidWorksError(f"Simulation did not accept result folder {folder}.")
    for prop in ("LargeDisplacement2", "UseSoftSpring2", "UseInertialRelief2"):
        _put(options, prop, False)
        if _get(options, prop):
            raise SolidWorksError(f"Simulation refused to disable {prop}.")
    if solver != "auto":
        _put(options, "SolverType", SOLVERS[solver])
        if _get(options, "SolverType") != SOLVERS[solver]:
            raise SolidWorksError(f"Simulation did not accept solver {solver}.")
    applied_bodies = _apply_material(study, database, material, limit, body_materials)
    applied, properties = next(iter(applied_bodies.values()))
    session._operation_stage = f"{name}: fixtures and distributed loads"
    faces, selection = _selections(session, fixed, loads, bolts, controls)
    restraints = _required(_get(study, "LoadsAndRestraintsManager"), "LoadsAndRestraintsManager")
    # Raw IDispatch has no type coercion: pass typed arrays / a typed null object.
    _checked(restraints, "AddRestraint", FIXED, _dispatch_array([faces[i] for i in selection["fixed_indices"]]),
             VARIANT(pythoncom.VT_DISPATCH, None))
    for load in selection["loads"]:
        load["readback"] = _remote(restraints, _dispatch_array([faces[i] for i in load["face_indices"]]), load)
    bolt_rows = [_bolt(session, restraints, faces, bolt) for bolt in selection.get("bolts", ())]
    if _get(restraints, "Count") != 1 + len(loads) + len(bolt_rows):
        raise SolidWorksError("Unexpected Simulation fixture/load count (bolts included). Solver not started.")
    for row, index in zip(bolt_rows, range(1 + len(loads), 1 + len(loads) + len(bolt_rows))):
        row["name"] = _get(_checked(restraints, "GetLoadsAndRestraints", index), "Name")
    for row in selection.get("bolt_contacts", ()):
        manager = _required(_get(study, "ContactManager"), "ContactManager")
        made = _checked(manager, "CreateContactSet", SET_NO_PENETRATION,
                        _dispatch_array([faces[i] for i in row["source_indices"]]),
                        _dispatch_array([faces[i] for i in row["target_indices"]]))
        if friction is not None:
            _call(made, "ContactSetBeginEdit")
            _put(made, "IncludeFriction", True)
            _put(made, "FrictionValue", float(friction))
            _check(_call(made, "ContactSetEndEdit"), "ContactSetEndEdit")
            if not _get(made, "IncludeFriction") or not math.isclose(_get(made, "FrictionValue"), friction):
                raise SolidWorksError("Contact friction did not read back. Solver not started.")
        row["friction"] = friction
        got = [_get(made, p) for p in ("ContactSetType", "SourceEntityCount", "TargetEntityCount")]
        if got != [SET_NO_PENETRATION, len(row["source_indices"]), len(row["target_indices"])]:
            raise SolidWorksError(f"Contact set read back {got}. Solver not started.")
        row["name"] = _get(made, "ContactName")
    if contact != "bonded":
        contacts = _required(_get(study, "ContactManager"), "ContactManager")
        _call(contacts, "SetGlobalContact", CONTACTS[contact], 0)
        kind, option = _out(), _out()
        _call(contacts, "GetGlobalContact", kind, option)
        if kind.value != CONTACTS[contact]:
            raise SolidWorksError(f"Global contact read back {kind.value}, requested {contact}. "
                                  "Solver not started.")
    local = _mesh_controls(study, faces, selection.get("mesh_controls", ()), step) if controls else []
    lap("setup_s")
    session._operation_stage = f"{name}: CreateMesh"
    mesh = _mesh(study, size, ratio)
    lap("mesh_s")
    if local:
        mesh["controls"] = local
    session._operation_stage = f"{name}: RunAnalysis"
    _solver_pid[0] = getattr(session, "pid", None)  # also a failed run spoils later documents
    code = _call(study, "RunAnalysis")
    if code == 22:
        raise SolidWorksError("Simulation RunAnalysis returned error code 22 (swsRunAnalysisErrorAuthorizationFailed).")
    if code == 24:
        # One part lost its remote load at 4 mm with every face, fixture and solver tried (direct
        # sparse then returned zero displacement and reaction); at 3 mm the same study solved.
        raise SolidWorksError("Simulation RunAnalysis returned error code 24 (swsRunAnalysisErrorAnalysisFailed). "
                              "Try another mesh size first (seen: remote load lost at 4 mm, solved at 3 mm); "
                              "then check that every body touches a held one (find_contact_faces).")
    _check(code, "RunAnalysis")
    lap("solve_s")
    session._operation_stage = f"{name}: results and plots"
    results = _required(_get(study, "Results"), "Results")
    lap("results_object_s")
    if reaction == "auto":
        reaction = mesh["nodes"] <= REACTION_NODES
    values = _quick(session, _results, results, limit, properties["yield_pa"], timing, reaction)
    lap("results_s")
    # Equilibrium: fixture reaction must cancel the applied total force (1 % of |F| + 0.1 N;
    # a pure 2 N*m torque left 0.02 N of solver residual).
    applied_f = [sum(load["force_n"][k] for load in selection["loads"]) for k in range(3)]
    tol = 0.01 * math.sqrt(sum(f * f for f in applied_f)) + 0.1
    if reaction and not all(abs(r + f) <= tol for r, f in zip(values["reaction_force_n"], applied_f)):
        raise SolidWorksError(f"Fixture reaction {values['reaction_force_n']} N does not balance applied "
                              f"force {applied_f} N. Check the load faces and units.")
    values["applied_force_n"] = applied_f
    if len(applied_bodies) > 1 or contact != "bonded":
        values["contact"] = "global " + ("default (bonded)" if contact == "bonded" else "no penetration")
    owners = _face_bodies(session)
    try:
        singular = _quick(session, _singular_faces, session, faces, owners, selection)
        groups, unread = _quick(session, _read_surface, results, faces, owners, singular)
        values["stress_peak_face"] = _quick(session, _peak_face, results, faces, groups, values["stress_node"])
        if unread:
            values["unread_faces"] = unread
    except Exception as exc:  # noqa: BLE001 - one body is judged by the extrema already read
        groups = []
        values["stress_peak_face"] = {"error": str(exc)}
    lap("read_faces_s")
    _loads_arrived(groups, selection["loads"], values["max_von_mises_mpa"])
    if bolt_rows:
        for row in bolt_rows:
            row["forces"] = _connector_forces(results, row["name"])
        values["bolts"] = bolt_rows
    if len(applied_bodies) > 1:
        # Bodies touch through Simulation's default global contact (bonded).
        bodies = _body_stresses(groups, applied_bodies, limit)
        governing = min(bodies, key=lambda b: b["factor_of_safety"])
        applied, properties = applied_bodies[governing["body"]]
        applied = "; ".join(f"{b['body']}: {b['material']}" for b in bodies)
        values.update(bodies=bodies, min_factor_of_safety=governing["factor_of_safety"],
                      governing_body=governing["body"],
                      fos_method="per body: its yield / its peak nodal von Mises on its faces")
    lap("bolts_and_bodies_s")
    try:
        yields = {b: limit if limit is not None else p["yield_pa"] / 1e6 for b, (_, p) in applied_bodies.items()}
        if len(applied_bodies) == 1:
            yields = {n: next(iter(yields.values())) for n in owners}
        values["member_stress"] = _quick(session, _member_stresses, results, faces, groups, yields)
    except Exception as exc:  # noqa: BLE001 - extra judgement, the study itself is done
        values["member_stress"] = {"error": str(exc)}
    lap("member_stress_s")
    plots = _plots(session, results, folder) if plots else {}
    lap("plots_s")
    return {"study": name, "result_folder": str(folder), "material": applied, "solver": solver,
            "library_properties": properties, "selection": selection,
            "mesh": mesh, **values, "plots": plots, "timing": timing}


def _summary(folder, report):
    keys = ("max_von_mises_mpa", "max_displacement_mm", "min_factor_of_safety")
    rows = []
    for i, run in enumerate(report["studies"]):
        if i:
            earlier = report["studies"][i - 1]
            run["change_pct_of_fine"] = {k: 100 * abs(run[k] - earlier[k]) / run[k] for k in keys}
        rows.append({"study": run["study"], **run["mesh"], "material": run["material"],
                     "library_yield_pa": run["library_properties"]["yield_pa"],
                     "fos_basis": run["fos_basis"], "yield_limit_mpa": run["yield_limit_mpa"],
                     **{k: run[k] for k in keys},
                     **{k + "_delta_pct": run.get("change_pct_of_fine", {}).get(k) for k in keys}})
    if rows:
        with (folder / "summary.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    (folder / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
                                         + "\n", encoding="utf-8")


# Process id of the SolidWorks in which this server has started the solver.
# Measured on SOLIDWORKS 2021 SP4 (Simulation 29.4, 2026-12-21): once a study
# has run in one document, a static study in any other document of the same
# SolidWorks session loses its remote loads (STAR.exe: "no load applied",
# RunAnalysis 24), or Simulation throws while meshing, also after switching
# back to the first document. The first document's further studies (the mesh
# refinements of one call) solve. Activating the new document, setting the
# load inside or outside RemoteLoadBeginEdit/EndEdit, the non-Ex setters and a
# fresh CosmosWorks object made no difference; unloading the add-in crashed
# SolidWorks. A study started right after a restart solved every time (9 of 9).
_solver_pid = [None]


def _restart_reasons(solver_pid, pid, memory_note, restart_frees, addin_loaded=False):
    """Why SolidWorks must restart before a new study: 'simulation_used' when
    this SolidWorks already ran the solver, 'memory' when the commit is low
    and SolidWorks holds it. Raises when the commit is low and a restart would
    not free it: the solver would run short of memory."""
    reasons = []
    # A server that started after SolidWorks cannot know whether the solver
    # already ran in it: an add-in loaded before our first study counts as used
    # (a fresh SolidWorks here starts without it; run_static_study loads it).
    if pid is not None and (solver_pid == pid or (solver_pid != pid and addin_loaded)):
        reasons.append("simulation_used")
    if memory_note:
        if not restart_frees:
            raise SolidWorksError(f"Not starting the Simulation solver: {memory_note} "
                                  "(Simulation showed 'cannot write temporary file' dialogs with 4-6 GB left.)")
        reasons.append("memory")
    return reasons


# The analysis document this SolidWorks already solved in, per source file:
# {"pid", "digest", "path"}. Measured 2026-12-21 (SW 2021 SP4): reopening the
# document Simulation already ran in, without a restart, solved a new study
# with its loads (same result, reaction balanced); a fresh copy would lose
# them. Reusing it skips the restart and the add-in load (about 80 s a call).
_workspace = [None]


def _digest(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _workspace_path(original, digest):
    import tempfile
    return Path(tempfile.gettempdir()) / "solidworks_mcp_sim" / "_workspace" / f"{original.stem}_{digest[:12]}.SLDPRT"


def _reusable(session, digest):
    ws = _workspace[0]
    pid = getattr(session, "pid", None)
    return bool(ws and pid is not None and ws["pid"] == pid == _solver_pid[0] and ws["digest"] == digest
                and Path(ws["path"]).is_file())


def _fresh_solidworks(session, original, reuse=False):
    """Restart SolidWorks before a study when _restart_reasons asks for it,
    with the source part reopened in front as the current part. A reused
    analysis document needs no restart for the solver, only for memory."""
    reading = getattr(session, "memory_reading", None)
    note, frees = reading() if reading else (None, False)
    pid = getattr(session, "pid", None)
    loaded = False
    if pid is not None and _solver_pid[0] != pid:
        try:
            loaded = session._sw.GetAddInObject("SldWorks.Simulation") is not None
        except Exception:  # noqa: BLE001 - unknown counts as not loaded
            loaded = False
    reasons = _restart_reasons(_solver_pid[0], pid, note, frees, loaded)
    if reuse:
        reasons = [r for r in reasons if r != "simulation_used"]
    if not reasons:
        return None
    title = session._model.GetTitle()
    session._sw.ActivateDoc3(title, False, SW_DONT_REBUILD_ACTIVE_DOC, 0)
    try:
        done = session.restart_solidworks(False)
    except SolidWorksError as exc:
        raise SolidWorksError(f"SolidWorks must restart before this study ({', '.join(reasons)}): a study in "
                              f"another document of the same session loses its loads. {exc}") from exc
    session._require_part()
    if Path(session._model.GetPathName() or "").resolve() != original.resolve():
        raise SolidWorksError(f"After the restart the current part is {session._model.GetPathName()!r}, "
                              f"not {str(original)!r}. Open the source part and run the study again.")
    return {"reasons": reasons, "memory_before": done.get("memory_before"),
            "memory_after": done.get("memory_after"), "reopened": done.get("reopened")}


def run_static_study(session, study_name, output_dir, material, fixed_faces, loads, mesh_sizes_mm,
                     database="", yield_limit_mpa=None, tolerance_ratio=0.05, body_materials=None,
                     bolts=None, contact="bonded", bolt_friction=None, solver="auto", mesh_controls=None,
                     check_reaction="auto", plots="last"):
    """Save each refinement in its own study in the analysis document, and a
    copy of it with the results. Leave the source current."""
    if check_reaction not in ("auto", "first", "all", "none"):
        raise SolidWorksError("check_reaction is 'auto' (first mesh, if small), 'first', 'all' or 'none'.")
    if plots not in ("last", "all", "none"):
        raise SolidWorksError("plots is 'last' (finest mesh), 'all' or 'none'.")
    loads = _validate(study_name, fixed_faces, loads, mesh_sizes_mm, material, yield_limit_mpa, tolerance_ratio)
    bolts = _validate_bolts(bolts, contact, bolt_friction)
    if solver not in SOLVERS:
        raise SolidWorksError(f"solver is one of {sorted(SOLVERS)}, got {solver!r}.")
    controls = _validate_mesh_controls(mesh_controls, mesh_sizes_mm)
    if body_materials is not None and (not isinstance(body_materials, dict) or not body_materials or not all(
            isinstance(k, str) and k and isinstance(v, str) and v.strip() for k, v in body_materials.items())):
        raise SolidWorksError("body_materials maps body names (list_bodies) to library material names.")
    if not isinstance(output_dir, str) or not output_dir.strip():
        raise SolidWorksError("Choose an output_dir for the analysis copy and solver results.")
    final = Path(output_dir).resolve() / study_name
    if final.exists():
        raise SolidWorksError(f"Study folder already exists: {final}. Choose a fresh study_name.")
    # Solve in a local work folder and copy the finished folder to output_dir:
    # with results under the project folder on the Desktop the solver's
    # database was intermittently unavailable (GetReactionForcesAndMoments 1
    # swsResultsErrorDatabaseNotAvailable, Results threw) in 2 of 4 runs, and
    # "cannot write temporary file" dialogs appeared there; 0 of 3 failed in %TEMP%.
    folder = _work_folder(study_name)
    session._require_part()
    source = session._model
    original = Path(source.GetPathName() or "")
    if original.suffix.lower() != ".sldprt" or not original.is_file():
        raise SolidWorksError("Save the current solid as a .SLDPRT before running a static study.")
    session._operation_stage = "restart SolidWorks before the study"
    began = time.perf_counter()
    digest = _digest(original)
    reuse = _reusable(session, digest)
    restarted = _fresh_solidworks(session, original, reuse)
    reuse = reuse and not restarted
    workspace = _workspace_path(original, digest)
    timing = {"restart_s": round(time.perf_counter() - began, 2)}
    source = session._model
    copy = folder / f"{original.stem}_{study_name}.SLDPRT"
    session._guard_document_limit(str(copy))
    if any(Path(d.GetPathName() or "").name.casefold() == copy.name.casefold() for d in session._open_documents()):
        raise SolidWorksError(f"A part named {copy.name} is already open. Choose another study_name.")
    bodies = {b.Name for b in session._part_bodies()}
    if len(bodies) > 1 and not body_materials:
        raise SolidWorksError(f"This part has {len(bodies)} solid bodies {sorted(bodies)}. Give body_materials; "
                              "Simulation bonds touching bodies.")
    unknown = set(body_materials or ()) - bodies
    if unknown:
        raise SolidWorksError(f"body_materials names {sorted(unknown)}; the part's bodies are {sorted(bodies)}.")
    mark = time.perf_counter()
    per_body = {k: _material_library(session, v, database) for k, v in (body_materials or {}).items()}
    database, material = _material_library(session, material, database)
    original_selection = _selections(session, fixed_faces, loads, bolts, controls)[1]
    loose = []
    if len(bodies) > 1:
        try:
            loose = _quick(session, lambda: contacts.loose_bodies(
                [contacts.face_record(session, f) for f in _all_faces(session)],
                _face_bodies(session), original_selection["fixed_indices"]))
        except Exception:  # noqa: BLE001 - a hint for a failed solve, never a reason to stop
            loose = []
    timing["materials_and_faces_s"] = round(time.perf_counter() - mark, 2)
    session._operation_stage = "Simulation add-in"
    mark = time.perf_counter()
    cw, info = _connect(session._sw)
    timing["addin_s"] = round(time.perf_counter() - mark, 2)
    report = {"ok": False, "source": str(original), "analysis_part": str(copy), "simulation": info,
              "database": database, "material": material, "body_materials": body_materials,
              "contact": contact, "bolts": bolts or None, "bolt_friction": bolt_friction,
              "solver": solver, "mesh_controls": controls or None,
              "fixed_faces": fixed_faces, "loads": loads,
              "mesh_sizes_mm": mesh_sizes_mm, "summary_json": str(folder / "summary.json"),
              "summary_csv": str(folder / "summary.csv"), "studies": []}
    if loose:
        report["loose_bodies"] = loose
    if restarted:
        report["restarted_solidworks"] = restarted
    report["workspace"] = {"path": str(workspace), "reused": reuse}
    _workspace[0] = None  # set again only after this call succeeds
    folder.mkdir(parents=True, exist_ok=False)
    stage = "copy part"
    session._operation_stage = stage
    try:
        if not reuse:
            # swSaveAsOptions_Silent | swSaveAsOptions_Copy: keep the original open.
            workspace.parent.mkdir(parents=True, exist_ok=True)
            if workspace.exists():
                workspace.unlink()
            source.ClearSelection2(True)
            code = source.SaveAs3(str(workspace), 0, 1 | 2)
            _check(code, "SaveAs3(analysis document)")
            if (not workspace.is_file() or not workspace.stat().st_size
                    or Path(source.GetPathName()) != original):
                raise SolidWorksError(f"Could not verify analysis document {workspace}.")
        mark = time.perf_counter()
        session.open_part(str(workspace))
        session._require_part()
        timing["open_copy_s"] = round(time.perf_counter() - mark, 2)
        if Path(session._model.GetPathName()).resolve() != workspace.resolve():
            raise SolidWorksError("SolidWorks did not open the analysis document.")
        if reuse:
            _clear_studies(cw)
        if _selections(session, fixed_faces, loads, bolts, controls)[1] != original_selection:
            raise SolidWorksError("Face selections changed on the copy. Verify face indices and geometry.")
        timing["copy_and_open_s"] = round(time.perf_counter() - began - timing["restart_s"], 2)
        for index, size in enumerate(mesh_sizes_mm, 1):
            stage = f"{study_name}_M{index:02d}"
            directory = folder / stage
            directory.mkdir()
            run = _solve(session, cw, stage, directory, database, material, fixed_faces, loads,
                         size, tolerance_ratio, yield_limit_mpa, per_body, bolts, contact, bolt_friction,
                         solver, controls, index - 1, check_reaction == "all" or
                         (index == 1 and {"first": True, "auto": "auto"}.get(check_reaction, False)),
                         plots == "all" or (plots == "last" and index == len(mesh_sizes_mm)))
            session._operation_stage = f"{stage}: save analysis document"
            saving = time.perf_counter()
            session.save_part(str(workspace))
            run["timing"]["save_s"] = round(time.perf_counter() - saving, 2)
            report["studies"].append(run)
            _summary(folder, report)
        session._operation_stage = "copy the analysis document to the study folder"
        session._model.ClearSelection2(True)
        _check(session._model.SaveAs3(str(copy), 0, 1 | 2), "SaveAs3(analysis copy)")
        report["ok"] = True
        _workspace[0] = {"pid": getattr(session, "pid", None), "digest": digest, "path": str(workspace)}
    except Exception as exc:
        report["error"] = f"Simulation {stage} failed: {exc}"
        if loose:
            report["error"] += f" Bodies {loose} touch no held body: remove them or hold them."
        report["failed_operation"] = session._operation_stage
    finally:
        # Never close a different open document on a failed OpenDoc6.
        cleanup = []
        try:
            session._close_window_of(str(workspace))
        except Exception as exc:
            cleanup.append(f"close analysis document: {exc}")
        session._model = source
        try:
            session._require_model()
        except Exception as exc:
            cleanup.append(f"reactivate source: {exc}")
        if cleanup:
            # A lost COM session during cleanup must not hide the solver
            # or authorization error that caused the interrupted analysis.
            report["ok"] = False
            report["error"] = " ".join([report.get("error", ""), *cleanup]).strip()
    timing["total_s"] = round(time.perf_counter() - began, 2)
    report["timing"] = timing
    _summary(folder, report)
    report = _deliver(folder, final, report)
    if not report["ok"]:
        raise SolidWorksError(f"{report['error']} Diagnostics: {report['summary_json']}")
    return report


def _clear_studies(cw):
    """Delete the studies an earlier call left in a reused analysis document;
    their results were already copied to that call's study folder."""
    manager = _required(_get(_required(_get(cw, "ActiveDoc"), "ActiveDoc"), "StudyManager"), "StudyManager")
    names = [_get(_call(manager, "GetStudy", i), "Name") for i in range(_get(manager, "StudyCount"))]
    for name in names:
        _call(manager, "DeleteStudy", name)
    if _get(manager, "StudyCount"):
        raise SolidWorksError(f"Could not clear the earlier studies {names} from the analysis document.")


def _work_folder(study_name):
    import tempfile
    import uuid
    return Path(tempfile.gettempdir()) / "solidworks_mcp_sim" / f"{study_name}_{uuid.uuid4().hex[:8]}"


def _relocated(value, old, new):
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_relocated(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _relocated(v, old, new) for k, v in value.items()}
    return value


def _deliver(work, final, report):
    """Copy the work folder to output_dir/study_name, rewrite the paths in the
    report and summaries, and remove the work folder. A copy failure keeps the
    work folder and says where the results are."""
    import shutil
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(work, final)
    except OSError as exc:
        report["ok"] = False
        report["error"] = (f"{report.get('error', '')} Results stay in {work}: "
                           f"copying them to {final} failed: {exc}").strip()
        return report
    report = _relocated(report, str(work), str(final))
    report["solved_in"] = str(work)
    _summary(final, report)
    shutil.rmtree(work, ignore_errors=True)
    return report
