"""An assembly as a simulation model: MuJoCo (MJCF) or URDF.

The mates give the joints (kinematics.py), SolidWorks the mass, centre of mass
and inertia of every component, and the faces the meshes. The model starts in
the pose the assembly is in, with every joint at zero.
"""

import math
import os
import re
import struct
from xml.sax.saxutils import quoteattr

from . import binding
from .assembly_tools import _array
from .columns import cross, dot
from .errors import SolidWorksError
from .kinematics import GROUND, find_joints, mate_rows
from .units import m_to_mm

_KINDS = {0: "coincident", 1: "concentric", 2: "perpendicular", 3: "parallel", 5: "distance", 6: "angle", 16: "lock"}  # swMateType_e
_SHAPES = {0: "point", 1: "line", 2: "line", 3: "plane", 4: "line", 5: "point", 7: "line"}  # of IMateEntity2.ReferenceType
_MESH_LIMIT = 200000  # faces MuJoCo takes in one STL


def _mates(session, held) -> tuple:
    """(mates for find_joints, {joint pair: driving mate}, [mates left out])."""
    out, drives, ignored = [], [], []
    for mate in session._mates():
        if mate.IsSuppressed():
            continue
        details = binding.wrap(mate.GetSpecificFeature2(), session._mod.IMate2)
        kind = _KINDS.get(None if details is None else details.Type)
        entities = [] if details is None else [binding.wrap(details.MateEntity(i), session._mod.IMateEntity2)
                                               for i in range(details.GetMateEntityCount())]
        if kind is None or len(entities) != 2:
            ignored.append(mate.Name)
            continue
        owners, shapes = [], []
        for entity in entities:
            component = binding.wrap(entity.ReferenceComponent, session._mod.IComponent2)
            name = "" if component is None else component.Name2.split("/")[0]
            owners.append(name if name and not component.IsRoot() else GROUND)
            shape, params = _SHAPES.get(entity.ReferenceType), entity.EntityParams or ()
            if shape is None or len(params) < 6:
                shapes.append(None)
                continue
            length = math.hypot(*params[3:6])
            way = None if shape == "point" or not length else tuple(c / length for c in params[3:6])
            shapes.append((shape, tuple(params[:3]), way))
        driving = kind in ("angle", "distance") and mate.Name.lower() not in held
        if driving and kind == "angle":
            drives.append((mate.Name, frozenset(owners), _range(session, mate, details)))
            continue
        rows = mate_rows(kind, *shapes) if all(shapes) or kind == "lock" else None
        if rows is None:
            ignored.append(mate.Name)
            continue
        out.append({"name": mate.Name, "a": owners[0], "b": owners[1], "rows": rows})
    return out, drives, ignored


def _range(session, mate, details) -> tuple | None:
    """(lowest, highest) of a limit angle mate against its present value, in radians."""
    low, high = details.MinimumVariation, details.MaximumVariation
    if "limit" not in mate.GetTypeName2().lower() and high - low < 1e-6:
        return None
    entries = session._dimension_entries(mate)
    if not entries:
        return None
    now = math.radians(entries[0]["value"])
    return low - now, high - now


def _inertia(session, components) -> list:
    """[(mass kg, centre m, 3 x 3 tensor about it)] of components, along the assembly's axes."""
    extension = binding.wrap(session._model.Extension, session._mod.IModelDocExtension)
    masses = binding.wrap(extension.CreateMassProperty2(), session._mod.IMassProperty2)
    if masses is None:
        raise SolidWorksError("SolidWorks gave no mass properties (CreateMassProperty2 returned None).")
    masses.UseSystemUnits = True
    out = []
    for component in components:
        masses.SelectedItems = _array([component])
        if not masses.Recalculate():
            raise SolidWorksError(f"SolidWorks could not compute the mass of '{component.Name2}'.")
        i = masses.GetMomentOfInertia(0)  # about the centre of mass
        # SolidWorks gives the products as integrals of xy dm; a tensor has them negative (checked by hand)
        tensor = [[(1 if r == c else -1) * i[3 * r + c] for c in range(3)] for r in range(3)]
        out.append((masses.Mass, tuple(masses.CenterOfMass), tensor))
    return out


def join_masses(bodies: list) -> tuple:
    """Mass, centre and tensor of several bodies together (parallel axes)."""
    total = sum(m for m, _, _ in bodies)
    if total <= 0:
        return 0.0, (0.0, 0.0, 0.0), [[0.0] * 3 for _ in range(3)]
    centre = tuple(sum(m * c[k] for m, c, _ in bodies) / total for k in range(3))
    tensor = [[0.0] * 3 for _ in range(3)]
    for m, c, own in bodies:
        d = [p - q for p, q in zip(c, centre)]
        for r in range(3):
            for k in range(3):
                tensor[r][k] += own[r][k] + m * ((dot(d, d) if r == k else 0.0) - d[r] * d[k])
    return total, centre, tensor


def _triangles(session, component, smallest_mm) -> list:
    """The component's faces in assembly metres, without parts smaller than smallest_mm."""
    out = []
    for part in session._part_components(component):
        box = part.GetBox(False, False)
        if box and max(m_to_mm(box[k + 3] - box[k]) for k in range(3)) < smallest_mm:
            continue
        for solid in session._solid_parts(part):
            rotation, shift, scale = session._frame(solid)
            for body in session._solid_bodies(solid):
                for item in body.GetFaces() or ():
                    corners = binding.wrap(item, session._mod.IFace2).GetTessTriangles(True) or ()
                    points = [tuple(scale * dot(rotation[r], corners[k:k + 3]) + shift[r] for r in range(3))
                              for k in range(0, len(corners), 3)]
                    out.extend(zip(points[::3], points[1::3], points[2::3]))
    return out


def write_stl(path: str, triangles: list, origin) -> None:
    with open(path, "wb") as file:
        file.write(b"solidworks-mcp".ljust(80, b" ") + struct.pack("<I", len(triangles)))
        for tri in triangles:
            a, b, c = ([p - o for p, o in zip(q, origin)] for q in tri)
            normal = cross([q - p for p, q in zip(a, b)], [q - p for p, q in zip(a, c)])
            length = math.hypot(*normal) or 1.0
            file.write(struct.pack("<12fH", *(n / length for n in normal), *a, *b, *c, 0))


def _numbers(values) -> str:
    return " ".join(f"{v + 0.0:.8g}" for v in values)


def to_mjcf(model: dict) -> str:
    """The model as MJCF. model: {'name', 'gravity', 'floating', 'links':
    [{'name', 'origin', 'mass', 'centre', 'tensor', 'meshes'}], 'joints':
    [{'name', 'parent', 'child', 'kind', 'axis', 'point', 'range', 'driven'}],
    'loops': [{'name', 'parent', 'child', 'points'}]}, all in m and kg in the
    axes of the assembly."""
    links, by_parent = model["links"], {}
    for joint in model["joints"]:
        by_parent.setdefault(joint["parent"], []).append(joint)
    lines = [f"<mujoco model={quoteattr(model['name'])}>", '  <compiler angle="radian" meshdir="meshes" autolimits="true"/>',
             f'  <option gravity="{_numbers(model["gravity"])}"/>', "  <asset>"]
    lines += [f'    <mesh name={quoteattr(m)} file={quoteattr(m + ".stl")}/>' for link in links for m in link["meshes"]]
    lines += ["  </asset>", "  <worldbody>", '    <light pos="0 0 3" dir="0 0 -1" directional="true"/>']

    def body(index, joint, origin, depth):
        link, pad = links[index], "  " * depth
        lines.append(f'{pad}<body name={quoteattr(link["name"])} pos="{_numbers(p - o for p, o in zip(link["origin"], origin))}">')
        if joint is None:
            if model["floating"]:
                lines.append(f"{pad}  <freejoint/>")
        elif joint["kind"] != "fixed":
            at = "" if joint.get("point") is None else f' pos="{_numbers(p - o for p, o in zip(joint["point"], link["origin"]))}"'
            limits = f' range="{_numbers(joint["range"])}"' if joint.get("range") else ""
            for kind in ("slide", "hinge") if joint["kind"] == "cylinder" else (joint["kind"],):
                name = joint["name"] + ("_slide" if joint["kind"] == "cylinder" and kind == "slide" else "")
                axis = "" if kind == "ball" else f' axis="{_numbers(joint["axis"])}"'
                lines.append(f'{pad}  <joint name={quoteattr(name)} type="{kind}"{axis}{at if kind != "slide" else ""}{limits}/>')
        if link["mass"] > 0:
            t = link["tensor"]
            lines.append(f'{pad}  <inertial pos="{_numbers(c - o for c, o in zip(link["centre"], link["origin"]))}" mass="{link["mass"]:.8g}"'
                         f' fullinertia="{_numbers((t[0][0], t[1][1], t[2][2], t[0][1], t[0][2], t[1][2]))}"/>')
        lines.extend(f'{pad}  <geom type="mesh" mesh={quoteattr(m)} contype="0" conaffinity="0" group="2"/>' for m in link["meshes"])
        for next_joint in by_parent.get(index, ()):
            body(next_joint["child"], next_joint, link["origin"], depth + 1)
        lines.append(f"{pad}</body>")

    body(0, None, (0.0, 0.0, 0.0), 2)
    lines.append("  </worldbody>")
    if model["loops"]:
        lines.append("  <equality>")
        for loop in model["loops"]:
            first, second = links[loop["parent"]], links[loop["child"]]
            for k, point in enumerate(loop["points"]):
                lines.append(f'    <connect name={quoteattr(loop["name"] + (f"_{k + 1}" if len(loop["points"]) > 1 else ""))}'
                             f' body1={quoteattr(first["name"])} body2={quoteattr(second["name"])}'
                             f' anchor="{_numbers(p - o for p, o in zip(point, first["origin"]))}"/>')
        lines.append("  </equality>")
    driven = [j["name"] for j in model["joints"] if j.get("driven") and j["kind"] in ("hinge", "slide")]
    if driven:
        lines += ["  <actuator>", *(f"    <motor name={quoteattr(n)} joint={quoteattr(n)} gear=\"1\"/>" for n in driven), "  </actuator>"]
    return "\n".join([*lines, "</mujoco>", ""])


def to_urdf(model: dict) -> str:
    """The model as URDF: a tree, so loops are left open; a ball becomes three
    turns with weightless links between them."""
    lines = ['<?xml version="1.0"?>', f"<robot name={quoteattr(model['name'])}>"]
    links = model["links"]
    for link in links:
        lines.append(f"  <link name={quoteattr(link['name'])}>")
        if link["mass"] > 0:
            t = link["tensor"]
            lines += ["    <inertial>", f'      <origin xyz="{_numbers(c - o for c, o in zip(link["centre"], link["origin"]))}" rpy="0 0 0"/>',
                      f'      <mass value="{link["mass"]:.8g}"/>',
                      f'      <inertia ixx="{t[0][0]:.8g}" iyy="{t[1][1]:.8g}" izz="{t[2][2]:.8g}" ixy="{t[0][1]:.8g}" '
                      f'ixz="{t[0][2]:.8g}" iyz="{t[1][2]:.8g}"/>', "    </inertial>"]
        lines += [f'    <visual><geometry><mesh filename={quoteattr("meshes/" + m + ".stl")}/></geometry></visual>' for m in link["meshes"]]
        lines.append("  </link>")

    def joint(name, kind, parent, child, origin, axis, limits):
        lines.extend([f'  <joint name={quoteattr(name)} type="{kind}">', f"    <parent link={quoteattr(parent)}/>",
                      f"    <child link={quoteattr(child)}/>", f'    <origin xyz="{_numbers(origin)}" rpy="0 0 0"/>'])
        if axis:
            lines.append(f'    <axis xyz="{_numbers(axis)}"/>')
        if limits or kind == "prismatic":
            low, high = limits or (-1.0, 1.0)
            lines.append(f'    <limit lower="{low:.8g}" upper="{high:.8g}" effort="1000" velocity="100"/>')
        lines.append("  </joint>")

    for j in model["joints"]:
        parent, child = links[j["parent"]], links[j["child"]]
        steps = {"hinge": [("", j.get("axis"))], "slide": [("", j.get("axis"))], "fixed": [("", None)],
                 "cylinder": [("_slide", j.get("axis")), ("", j.get("axis"))],
                 "ball": [("_x", (1, 0, 0)), ("_y", (0, 1, 0)), ("", (0, 0, 1))]}[j["kind"]]
        before, origin = parent["name"], [p - o for p, o in zip(child["origin"], parent["origin"])]
        for k, (ending, axis) in enumerate(steps):
            last = k == len(steps) - 1
            after = child["name"] if last else f"{child['name']}{ending}"
            if not last:
                lines.append(f"  <link name={quoteattr(after)}/>")
            sliding = j["kind"] == "slide" or ending == "_slide"
            limits = j.get("range") if j["kind"] in ("hinge", "slide") else None
            kind = "fixed" if axis is None else "prismatic" if sliding else "revolute" if limits else "continuous"
            joint(j["name"] + ending, kind, before, after, origin, axis, limits)
            before, origin = after, (0.0, 0.0, 0.0)
    return "\n".join([*lines, "</robot>", ""])


def export_robot_model(session, path: str, up: str = "+z", floating: bool = False, hold: list | None = None,
                       meshes: bool = True, smallest_part_mm: float = 10.0) -> dict:
    """The assembly as an MJCF (.xml) or URDF (.urdf) model: joints from the mates, masses, meshes."""
    full = os.path.abspath(os.path.expandvars(path))
    ending = os.path.splitext(full)[1].lower()
    if ending not in (".xml", ".urdf"):
        raise SolidWorksError(f"Give a path ending in .xml (MuJoCo) or .urdf (got '{path}').")
    if not os.path.isdir(os.path.dirname(full)):
        raise SolidWorksError(f"There is no folder '{os.path.dirname(full)}'.")
    asm = session._require_assembly()
    session._refuse_broken_mates()
    components = [c for c in session._components(asm) if session._COMPONENT_STATES.get(c.GetSuppression2()) != "suppressed"]
    names = [c.Name2 for c in components]
    fixed = {c.Name2 for c in components if c.IsFixed()}
    if not fixed:
        raise SolidWorksError("No component is fixed: fix the base (set_component_state fixed=True), so there is something to move against.")
    held = {str(n).lower() for n in hold or ()}
    unknown = held - {m.Name.lower() for m in session._mates()}
    if unknown:
        raise SolidWorksError(f"No mate {', '.join(sorted(unknown))} to hold (list_components shows them).")
    mates, drives, ignored = _mates(session, held)
    found = find_joints(names, fixed, mates, [d[1] for d in drives])
    masses = dict(zip(names, _inertia(session, components)))
    by_name, taken = dict(zip(names, components)), set()
    links = []
    for members in found["links"]:
        lead = max(members, key=lambda n: masses[n][0]) if members else "base"
        mass, centre, tensor = join_masses([masses[n] for n in members])
        links.append({"name": _tidy(lead, taken), "members": members, "origin": centre if mass else (0.0, 0.0, 0.0),
                      "mass": mass, "centre": centre, "tensor": tensor, "meshes": []})
    links[0]["origin"] = (0.0, 0.0, 0.0)
    joints, taken = [], set()
    of = {GROUND: 0, **{n: k for k, link in enumerate(found["links"]) for n in link}}
    for edge in found["tree"]:
        joint = {k: edge.get(k) for k in ("parent", "child", "kind", "axis", "point")}
        drive = next((d for d in drives if {of[n] for n in d[1]} == {edge["parent"], edge["child"]}), None)
        if edge["kind"] == "cylinder" or edge["kind"] == "ball" or edge["kind"] == "slide":
            drive = None  # an angle mate drives a hinge
        joint["name"] = _tidy(drive[0] if drive else edge["mates"][0], taken)
        joint["range"], joint["driven"] = (drive[2], True) if drive else (None, False)
        if joint["point"] is not None:
            if edge["kind"] in ("hinge", "cylinder"):  # the point of the axis beside the link
                along = dot([c - p for c, p in zip(links[edge["child"]]["centre"], joint["point"])], edge["axis"])
                joint["point"] = tuple(p + along * a for p, a in zip(joint["point"], edge["axis"]))
            links[edge["child"]]["origin"] = tuple(joint["point"])
        joints.append(joint)
    loops, open_loops = [], []
    for edge in found["loops"]:
        name = _tidy(edge["mates"][0], taken)
        if edge["kind"] == "ball":
            points = [edge["point"]]
        elif edge["kind"] == "hinge":
            points = [tuple(p + s * 0.01 * a for p, a in zip(edge["point"], edge["axis"])) for s in (-1, 1)]
        else:
            open_loops.append({"mates": edge["mates"], "leaves": edge["kind"],
                               "between": [links[edge["parent"]]["name"], links[edge["child"]]["name"]]})
            continue
        loops.append({"name": name, "parent": edge["parent"], "child": edge["child"], "points": points})
    loose = [n for k in found["loose"] for n in found["links"][k]]
    kept = {0} | {j["child"] for j in joints}
    written = 0
    if meshes:
        folder = os.path.join(os.path.dirname(full), "meshes")
        os.makedirs(folder, exist_ok=True)
        for index in sorted(kept):
            triangles = [t for n in links[index]["members"] for t in _triangles(session, by_name[n], smallest_part_mm)]
            for k in range(0, len(triangles), _MESH_LIMIT):
                name = links[index]["name"] + (f"_{k // _MESH_LIMIT}" if k else "")
                write_stl(os.path.join(folder, name + ".stl"), triangles[k:k + _MESH_LIMIT], links[index]["origin"])
                links[index]["meshes"].append(name)
                written += len(triangles[k:k + _MESH_LIMIT])
    order = {old: new for new, old in enumerate(sorted(kept))}
    way = session._parse_direction(up)
    model = {"name": _tidy(os.path.splitext(os.path.basename(full))[0], set()), "gravity": tuple(-9.81 * c for c in way),
             "floating": floating, "links": [links[k] for k in sorted(kept)],
             "joints": [{**j, "parent": order[j["parent"]], "child": order[j["child"]]} for j in joints],
             "loops": [{**p, "parent": order[p["parent"]], "child": order[p["child"]]} for p in loops]}
    with open(full, "w", encoding="utf-8") as file:
        file.write(to_mjcf(model) if ending == ".xml" else to_urdf(model))
    return {
        "ok": True, "path": full, "mass_kg": round(sum(k["mass"] for k in model["links"]), 4), "freedom": found["freedom"],
        "links": [{"name": k["name"], "components": k["members"], "mass_kg": round(k["mass"], 4)} for k in model["links"]],
        "joints": [{"name": j["name"], "kind": j["kind"], "parent": links[j["parent"]]["name"], "child": links[j["child"]]["name"],
                    "driven": j["driven"], **({"axis": [round(c, 5) for c in j["axis"]]} if j["axis"] else {}),
                    **({"point_mm": [round(m_to_mm(c), 3) for c in j["point"]]} if j["point"] else {})} for j in joints],
        "loops": [p["name"] for p in loops] if ending == ".xml" else [],
        "left_out": {"loops": open_loops + ([{"mates": [p["name"]], "leaves": "a URDF is a tree"} for p in loops] if ending == ".urdf" else []),
                     "mates": ignored, "components_nothing_holds": loose},
        "triangles": written,
    }


def _tidy(name, taken) -> str:
    base = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or "part"
    out, k = base, 2
    while out in taken:
        out, k = f"{base}_{k}", k + 1
    taken.add(out)
    return out


TOOLS = (export_robot_model,)
READ_ONLY = {"export_robot_model"}
