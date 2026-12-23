"""Parts of an assembly placed in one part, and the faces where parts touch.

A strength study of a bolted group needs its parts as bodies of one part, in
their assembly positions, and fixed or loaded where the neighbours really
sit. combine_parts copies the bodies there; find_contact_faces compares the
current part's faces with its neighbours' and names those that touch.
"""

import math
import os

import pythoncom
from win32com.client import VARIANT

from . import binding
from .errors import SolidWorksError

_READ_ONLY_SILENT = 1 | 2  # swOpenDocOptions_Silent | swOpenDocOptions_ReadOnly


def validate_parts(parts) -> list:
    """[{path, transform, skip_bodies}] with every field checked."""
    if not isinstance(parts, list) or not parts:
        raise SolidWorksError("parts must be a non-empty list of {path, transform}.")
    out = []
    for i, part in enumerate(parts):
        if not isinstance(part, dict) or not isinstance(part.get("path"), str):
            raise SolidWorksError(f"parts[{i}] needs a path.")
        unknown = set(part) - {"path", "transform", "skip_bodies", "name"}
        if unknown:
            raise SolidWorksError(f"parts[{i}] has unknown fields {sorted(unknown)}.")
        path = os.path.abspath(part["path"])
        if not path.lower().endswith(".sldprt") or not os.path.isfile(path):
            raise SolidWorksError(f"parts[{i}]: no .SLDPRT file at {path}.")
        matrix = part.get("transform") or [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        if len(matrix) != 12 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in matrix):
            raise SolidWorksError(f"parts[{i}]: transform is 12 numbers, 9 rotation then 3 translation (mm).")
        rows = [matrix[0:3], matrix[3:6], matrix[6:9]]
        for a in range(3):
            for b in range(a, 3):
                if abs(sum(x * y for x, y in zip(rows[a], rows[b])) - (a == b)) > 1e-4:
                    raise SolidWorksError(f"parts[{i}]: the 9 rotation numbers are not a rotation.")
        out.append({"path": path, "transform": [float(v) for v in matrix],
                    "skip_bodies": list(part.get("skip_bodies") or []),
                    "name": str(part.get("name") or os.path.splitext(os.path.basename(path))[0])})
    return out


def touches(a: dict, b: dict, gap_mm: float = 0.05) -> bool:
    """Whether two face records lie on each other: planes in one plane, or
    cylinders on one axis with equal radii, whose boxes overlap."""
    if a["kind"] != b["kind"]:
        return False
    if any(min(a["box"][i + 3], b["box"][i + 3]) - max(a["box"][i], b["box"][i]) < -gap_mm for i in range(3)):
        return False
    if abs(sum(x * y for x, y in zip(a["axis"], b["axis"]))) < 0.99995:
        return False
    v = [q - p for p, q in zip(a["point"], b["point"])]
    along = sum(x * y for x, y in zip(v, a["axis"]))
    if a["kind"] == "plane":
        # two parts resting on each other share area: boxes overlap in both in-plane directions
        spans = sorted(min(a["box"][i + 3], b["box"][i + 3]) - max(a["box"][i], b["box"][i]) for i in range(3))
        return abs(along) <= gap_mm and spans[1] > gap_mm
    off = math.sqrt(max(sum(x * x for x in v) - along * along, 0.0))
    return off <= gap_mm and abs(a["radius"] - b["radius"]) <= max(gap_mm, 0.02 * a["radius"])


def face_record(session, face):
    """Plane or cylinder of a face with its box (mm); None for other surfaces."""
    face = binding.wrap(face, session._mod.IFace2)
    surface = binding.wrap(face.GetSurface(), session._mod.ISurface)
    if surface is None:
        return None
    box = [v * 1000 for v in face.GetBox()]
    if surface.IsPlane():
        p = surface.PlaneParams
        return {"kind": "plane", "axis": list(p[0:3]), "point": [v * 1000 for v in p[3:6]], "radius": 0.0, "box": box}
    if surface.IsCylinder():
        p = surface.CylinderParams
        return {"kind": "cylinder", "axis": list(p[3:6]), "point": [v * 1000 for v in p[0:3]],
                "radius": p[6] * 1000, "box": box}
    return None


def own_contacts(records, owners) -> set:
    """Indices of faces that lie on a face of another body of the same part."""
    hit = set()
    known = [(i, r) for i, r in enumerate(records) if r is not None]
    for n, (i, a) in enumerate(known):
        for j, b in known[n + 1:]:
            if owners[i] != owners[j] and touches(a, b):
                hit.update((i, j))
    return hit


def loose_bodies(records, owners, held) -> list:
    """Bodies with no chain of touching bodies to one of the held faces."""
    links = {}
    known = [(i, r) for i, r in enumerate(records) if r is not None]
    for n, (i, a) in enumerate(known):
        for j, b in known[n + 1:]:
            if owners[i] != owners[j] and owners[j] not in links.get(owners[i], ()) and touches(a, b):
                links.setdefault(owners[i], set()).add(owners[j])
                links.setdefault(owners[j], set()).add(owners[i])
    reached = {owners[i] for i in held}
    todo = list(reached)
    while todo:
        for body in links.get(todo.pop(), ()):
            if body not in reached:
                reached.add(body)
                todo.append(body)
    return sorted(set(owners) - reached)


def _placed_bodies(session, part):
    """Copies of the part's visible solid bodies, moved into place. A file that
    was not open before is opened read-only and closed again."""
    sw, mod = session._ensure(), session._mod
    target = os.path.normcase(part["path"])
    was_open = any(os.path.normcase(d.GetPathName() or "") == target for d in session._open_documents())
    made = sw.OpenDoc6(part["path"], 1, _READ_ONLY_SILENT, "", 0, 0)
    document = made[0] if isinstance(made, tuple) else made
    if document is None:
        raise SolidWorksError(f"SolidWorks could not open {part['path']}.")
    try:
        t = part["transform"]
        utility = binding.wrap(sw.GetMathUtility(), mod.IMathUtility)
        data = t[:9] + [v / 1000 for v in t[9:]] + [1.0, 0.0, 0.0, 0.0]
        move = utility.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, data))
        out = []
        for body in binding.wrap(document, mod.IPartDoc).GetBodies2(0, True) or ():
            body = binding.wrap(body, mod.IBody2)
            if any(word in body.Name for word in part["skip_bodies"]):
                continue
            copy = binding.wrap(body.Copy(), mod.IBody2)
            if not copy.ApplyTransform(move):
                raise SolidWorksError(f"Could not place body {body.Name} of {part['path']}.")
            out.append((body.Name, copy))
        return out
    finally:
        if not was_open:
            sw.CloseDoc(binding.wrap(document, mod.IModelDoc2).GetTitle())


def combine_parts(session, parts, save_path) -> dict:
    parts = validate_parts(parts)
    path = os.path.abspath(save_path)
    if not path.lower().endswith(".sldprt"):
        path += ".sldprt"
    if os.path.exists(path):
        raise SolidWorksError(f"{path} already exists. Choose a new file name.")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    session.new_part()
    target = session._model
    try:
        document, used = binding.wrap(target, session._mod.IPartDoc), set()
        for part in parts:
            bodies = _placed_bodies(session, part)
            if not bodies:
                raise SolidWorksError(f"No visible solid body left in {part['path']}.")
            for n, (_, body) in enumerate(bodies):
                feature = document.CreateFeatureFromBody3(body, False, 0)
                if feature is None:
                    raise SolidWorksError(f"SolidWorks refused a body of {part['path']}.")
                base = part["name"][:40] + (f"_b{n}" if len(bodies) > 1 else "")
                name, k = base, 2
                while name in used:  # two copies of one part: a second body of the same name is renamed by SolidWorks
                    name, k = f"{base}_{k}", k + 1
                used.add(name)
                binding.wrap(feature, session._mod.IFeature).Name = name
        session._model = target
        saved = session.save_part(path)
    except Exception:
        session._model = None
        session._sw.CloseDoc(target.GetTitle())
        raise
    return {**saved, "bodies": session.list_bodies()["bodies"]}


def find_contact_faces(session, neighbours) -> dict:
    neighbours = validate_parts(neighbours)
    session._require_part()
    current = session._model
    bodies = session._bodies_by_name() if len(session._part_bodies()) > 1 else session._part_bodies()
    faces = [(body.Name, face) for body in bodies for face in session._body_faces(body)]
    records = [face_record(session, face) for _, face in faces]
    hits = {}
    for part in neighbours:
        for name, body in _placed_bodies(session, part):
            for other in filter(None, (face_record(session, f) for f in session._body_faces(body))):
                for i, own in enumerate(records):
                    if own is not None and touches(own, other):
                        hits.setdefault(i, set()).add(part["name"])
    session._model = current
    own = own_contacts(records, [body for body, _ in faces])
    rows = [{**session._face_entry(i, faces[i][1]), "body": faces[i][0], "touches": sorted(hits[i])} for i in sorted(hits)]
    return {"ok": True, "count": len(rows), "contacts": rows, "between_own_bodies": [f"#{i}" for i in sorted(own)]}
