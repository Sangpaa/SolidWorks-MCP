"""Can a part be milled: from which sides, how many set-ups, how thin and how far
out the tools get, and which corners no end mill makes.

Each face is tried from each side with tools from thick to thin: the tool, a
cylinder, must stand on (or beside) the face with nothing of the part in it or
above it. That is a 3-axis view; 5-axis work reaches more. The geometry needs no
SolidWorks and is unit-tested.
"""

import math

from . import binding
from .columns import Columns, cross, dot, frame_along
from .errors import SolidWorksError
from .units import m_to_mm

_TOOLS_MM = (20.0, 16.0, 12.0, 10.0, 8.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0)
_SIDES = ((0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0))
_TINY_MM2 = 1.0  # smaller faces are slivers left by blends: counted, not listed
_CLEAR = 0.05  # mm the mesh may stand into the tool
_FLAT = 0.02  # |cos| below this: the face runs along the tool; above 1 - this: across it
_RIM = [(math.cos(math.pi * k / 6), math.sin(math.pi * k / 6)) for k in range(12)]


def label(direction) -> str:
    for i, axis in enumerate("xyz"):
        if abs(abs(direction[i]) - 1.0) < 1e-4:
            return ("+" if direction[i] > 0 else "-") + axis
    return "[" + ", ".join(f"{c:.4g}" for c in direction) + "]"


def reach(columns: Columns, point, normal, tools, sag: float = 0.0) -> dict | None:
    """The thickest tool of `tools` that cuts the surface at `point` coming from
    the columns' direction, and how far it must stick out; None if none does."""
    u, v, d = columns.axes
    x, y, z = dot(point, u), dot(point, v), dot(point, d)
    facing = dot(normal, d)
    if facing < -_FLAT:
        return None
    nx, ny = dot(normal, u), dot(normal, v)
    across = math.hypot(nx, ny)
    for tool in tools:
        r = tool / 2
        if facing > 1 - _FLAT:  # a floor: the tool may stand off to any side of the point
            centres = _stand_off(columns, x, y, r - _CLEAR - sag, z + _CLEAR + sag)
        else:  # a wall or slope: beside it
            centres = [(x + nx / across * (r + sag), y + ny / across * (r + sag))]
        for cx, cy in centres:
            top = _highest(columns, cx, cy, r - _CLEAR - sag, z + _CLEAR + sag)
            if top is not None:
                return {"tool_mm": tool, "reach_mm": max(0.0, top - z)}
    return None


def _stand_off(columns, x, y, r, floor) -> list:
    """Where a tool may stand that still covers the floor point (x, y): pushed
    off the walls around it until it touches none."""
    cx, cy = x, y
    for _ in range(40):
        push = [0.0, 0.0]
        for c, s in _RIM:
            if not _free(columns, cx + r * c, cy + r * s, floor):
                push[0] -= c
                push[1] -= s
        length = math.hypot(*push)
        if length < 1e-6:
            return [(cx, cy)]
        cx, cy = cx + 0.1 * r * push[0] / length, cy + 0.1 * r * push[1] / length
        if math.hypot(cx - x, cy - y) > r:
            break
    return [(cx, cy)]


def _highest(columns, x, y, r, floor) -> float | None:
    """The highest material around a tool standing at (x, y) with its end at
    `floor`, or None if material is in its way."""
    if r <= 0:
        return None
    for scale in (1.0, 0.55):
        for c, s in _RIM:
            if not _free(columns, x + scale * r * c, y + scale * r * s, floor):
                return None
    if not _free(columns, x, y, floor):
        return None
    top = floor
    for c, s in _RIM:  # walls beside the shank, which the holder must clear
        for low, high in columns.at(x + (r + 1.0) * c, y + (r + 1.0) * s) or ():
            top = max(top, high)
    return top


def _free(columns, x, y, floor) -> bool:
    spans = columns.at(x, y)
    return spans is not None and all(high <= floor for _, high in spans)


def face_points(triangles, count=5) -> list:
    """A few points well inside a face's largest triangles, with their normals."""
    def area(t):
        ab, ac = [q - p for p, q in zip(t[0], t[1])], [q - p for p, q in zip(t[0], t[2])]
        return math.hypot(*cross(ab, ac)) / 2

    ranked = sorted(triangles, key=area, reverse=True)
    total, points = sum(map(area, ranked)), []
    for t in ranked[:count]:
        if points and area(t) < 0.02 * total:
            break
        points.append((tuple(0.34 * a + 0.35 * b + 0.31 * c for a, b, c in zip(*t[:3])), t[3]))
    return points


def plan(faces: dict, sides, tools=_TOOLS_MM, shared: dict | None = None) -> dict:
    """{face: {side: {'tool_mm', 'reach_mm'}}}: the thinnest tool any of a face's
    points needs, for the sides that reach all of them. faces: {index:
    triangles with outward normals}. shared collects {face: [sides]} for faces
    no side reaches whole but several reach between them."""
    everything = [t for tris in faces.values() for t in tris]
    seen = {side: Columns(everything, frame_along(side)) for side in sides}
    points = {index: face_points(tris) for index, tris in faces.items() if tris}
    out = {}
    for index, chosen in points.items():
        out[index] = {}
        covered = {}
        for side, columns in seen.items():
            results = [reach(columns, point, normal, tools) for point, normal in chosen]
            covered[side] = {k for k, found in enumerate(results) if found}
            if results and all(results):
                if dot(chosen[0][1], side) <= 1 - _FLAT:  # a wall is cut down to its foot
                    foot = min(dot(p, side) for t in faces[index] for p in t[:3])
                    for (point, _), found in zip(chosen, results):
                        found["reach_mm"] += dot(point, side) - foot
                out[index][side] = {"tool_mm": min(r["tool_mm"] for r in results),
                                    "reach_mm": max(r["reach_mm"] for r in results)}
        if shared is not None and not out[index] and len(set().union(*covered.values())) == len(chosen):
            sides_used, missing = [], set(range(len(chosen)))
            while missing:
                sides_used.append(max(covered, key=lambda s: len(covered[s] & missing)))
                missing -= covered[sides_used[-1]]
            shared[index] = sides_used
    return out


def choose_sides(reached: dict, area: dict, ratio: float, normals: dict | None = None) -> list:
    """The set-ups: the side that adds the most faces, over and over, and of
    equals the one that looks at more of them squarely. A face counts for a side
    only if no other side mills it with a much stubbier tool."""
    def slender(entry):
        return entry["reach_mm"] / entry["tool_mm"]

    good = {}
    for index, sides in reached.items():
        if sides:
            best = min(map(slender, sides.values()))
            good[index] = {s for s, e in sides.items() if slender(e) <= max(best, ratio)}
    chosen, left = [], set(good)
    while left:
        sides = sorted({s for i in left for s in good[i]}, reverse=True)
        side = max(sides, key=lambda s: (sum(s in good[i] for i in left), sum(
            area[i] for i in left if s in good[i] and i in (normals or {}) and dot(normals[i], s) > 1 - _FLAT)))
        chosen.append(side)
        left -= {i for i in left if side in good[i]}
    return chosen


def sharp_corners(faces: dict, reached: dict, normals: dict) -> list:
    """Inner corners between flat faces that keep a radius of the tool: neither
    face can be the floor the tool stands on. faces as in plan(), normals
    {index: normal of a flat face}."""
    beside = {}
    for index in normals:
        for tri in faces[index]:
            corners = [tuple(round(c, 3) for c in p) for p in tri[:3]]
            for k in range(3):
                edge = tuple(sorted((corners[k], corners[(k + 1) % 3])))
                beside.setdefault(edge, []).append((index, corners[(k + 2) % 3]))
    found = {}
    for (a, b), sides in beside.items():
        if len(sides) != 2 or sides[0][0] == sides[1][0]:
            continue
        (first, _), (second, opposite) = sides
        inward = dot([o - p for o, p in zip(opposite, a)], normals[first])
        if inward < 1e-3:
            continue  # an outer edge, or flat across
        n1, n2 = normals[first], normals[second]
        # the end of a mill leaves a sharp corner where it cuts one face with its end, the other with its side
        if any(abs(dot(n1, n2)) < _FLAT and any(dot(side, floor) > 1 - _FLAT for side in reached.get(face, ()))
               for floor, face in ((n1, first), (n2, second))):
            continue
        key = tuple(sorted((first, second)))
        entry = found.setdefault(key, {"faces": list(key), "length_mm": 0.0, "at": a})
        entry["length_mm"] += math.dist(a, b)
    return [{"faces": e["faces"], "length_mm": round(e["length_mm"], 2), "at_mm": list(e["at"])}
            for e in sorted(found.values(), key=lambda e: -e["length_mm"])]


# --- with SolidWorks ------------------------------------------------------------


def check_machinability(session, sides: list | None = None, min_tool_mm: float = 4.0, max_reach: float = 5.0,
                        min_wall_mm: float = 1.5) -> dict:
    """Which set-ups mill the current part, and the faces, corners and walls that make trouble."""
    if min_tool_mm <= 0 or max_reach <= 0 or min_wall_mm <= 0:
        raise SolidWorksError("min_tool_mm, max_reach and min_wall_mm must be above 0.")
    session._require_part()
    body = session._solid_body()
    faces, normals, holes, area = {}, {}, {}, {}
    for index, item in enumerate(session._body_faces(body)):
        face = binding.wrap(item, session._mod.IFace2)
        faces[index] = session._face_triangles(face)
        area[index] = face.GetArea() * 1e6
        surface = binding.wrap(face.GetSurface(), session._mod.ISurface)
        if surface is None:
            continue
        if surface.IsPlane():
            normals[index] = tuple(face.Normal)
        elif surface.IsCylinder():
            holes[index] = _inner_cylinder(faces[index], surface.CylinderParams)
    holes = {i: h for i, h in holes.items() if h}
    ways = [tuple(session._parse_direction(s)) if isinstance(s, str) else _unit(s) for s in sides or ()] or _guess_sides(
        normals, holes, area)
    drilled = {i for i, h in holes.items() if h["full"]}
    milled = {i: t for i, t in faces.items() if t and i not in drilled}
    everything = {i: t for i, t in faces.items() if t}
    shared = {}
    reached = plan(everything, ways, shared=shared)
    for i in drilled:  # a drill goes down the axis of its hole, whatever its size
        reached[i] = {w: {"tool_mm": holes[i]["diameter_mm"], "reach_mm": holes[i]["depth_mm"]} for w in ways
                      if abs(dot(w, holes[i]["axis"])) > 1 - 1e-4 and _open_to(faces, everything, i, holes[i], w)}
    area = {i: area[i] for i in everything}
    setups = choose_sides(reached, area, max_reach, normals)

    def best(i):
        used = {w: e for w, e in reached[i].items() if w in setups}
        way = min(used, key=lambda w: used[w]["reach_mm"] / used[w]["tool_mm"])
        return way, used[way]

    listed = {i for i in everything if area[i] >= _TINY_MM2}
    unreached = [i for i in everything if not reached[i]]
    small, slender = [], []
    for i in milled:
        if i in unreached or i not in listed:
            continue
        way, entry = best(i)
        told = {"face": i, "from": label(way), "tool_mm": entry["tool_mm"], "reach_mm": round(entry["reach_mm"], 1)}
        if entry["tool_mm"] < min_tool_mm:
            small.append(told)
        elif entry["reach_mm"] > max_reach * entry["tool_mm"]:
            slender.append(told)
    deep = [{"face": i, "diameter_mm": h["diameter_mm"], "depth_mm": h["depth_mm"],
             "ratio": round(h["depth_mm"] / h["diameter_mm"], 1)} for i, h in holes.items()
            if h["full"] and h["depth_mm"] > max_reach * h["diameter_mm"]]
    triangles = [(i, *t) for i, tris in faces.items() for t in tris]
    return {
        "ok": True, "faces": len(everything),
        "setups": [{"from": label(w), "faces": sum(1 for i in everything if reached[i] and best(i)[0] == w)} for w in setups],
        "unreached_faces": [{"face": i, "area_mm2": round(area[i], 1), "center_mm": _centre(faces[i])}
                            for i in sorted(unreached, key=lambda i: -area[i]) if i in listed and i not in shared],
        "faces_from_several_sides": [{"face": i, "area_mm2": round(area[i], 1), "sides": [label(w) for w in shared[i]]}
                                     for i in sorted(shared, key=lambda i: -area[i]) if i in listed and not reached[i]],
        "sharp_inner_corners": [c for c in sharp_corners(everything, reached, normals) if c["length_mm"] >= 0.5],
        "thin_tool_faces": sorted(small, key=lambda e: e["tool_mm"]),
        "long_tool_faces": sorted(slender, key=lambda e: -e["reach_mm"] / e["tool_mm"]),
        "deep_holes": sorted(deep, key=lambda e: -e["ratio"]),
        "thin_walls": session._thin_walls(body, triangles, min_wall_mm, parallel_only=True),
        "tiny_faces_left_out": len(everything) - len(listed),
        "limits": {"min_tool_mm": min_tool_mm, "max_reach": max_reach, "min_wall_mm": min_wall_mm},
    }


def _unit(v) -> tuple:
    length = math.hypot(*v)
    if len(v) != 3 or length < 1e-9:
        raise SolidWorksError(f"A side is '+z' or [x, y, z] (got {v}).")
    return tuple(c / length for c in v)


def _centre(triangles) -> list:
    points = [p for t in triangles for p in t[:3]]
    return [round((min(p[i] for p in points) + max(p[i] for p in points)) / 2, 2) for i in range(3)]


def _inner_cylinder(triangles, cylinder) -> dict | None:
    """Diameter, depth and axis of a hole or inner radius; None for a shaft."""
    if not triangles:
        return None
    origin, axis, radius = [m_to_mm(c) for c in cylinder[:3]], _unit(cylinder[3:6]), m_to_mm(cylinder[6])
    a, _, _, normal = triangles[0]
    out = [p - o for p, o in zip(a, origin)]
    along = dot(out, axis)
    if dot([o - along * x for o, x in zip(out, axis)], normal) > 0:
        return None
    u, v, _ = frame_along(axis)
    turns, depths = set(), []
    for t in triangles:
        for p in t[:3]:
            rel = [q - o for q, o in zip(p, origin)]
            depths.append(dot(rel, axis))
            turns.add(int(math.degrees(math.atan2(dot(rel, v), dot(rel, u))) % 360 // 45))
    return {"axis": axis, "origin": origin, "diameter_mm": round(2 * radius, 3),
            "depth_mm": round(max(depths) - min(depths), 3), "ends": (min(depths), max(depths)), "full": len(turns) >= 7}


def _open_to(faces, everything, index, hole, way) -> bool:
    """Whether a drill along `way` meets nothing before the hole."""
    columns = _seen(everything, way)
    end = hole["ends"][1] if dot(hole["axis"], way) > 0 else hole["ends"][0]
    mouth = [o + end * a for o, a in zip(hole["origin"], hole["axis"])]
    x, y, z = (dot(mouth, axis) for axis in columns.axes)
    r = hole["diameter_mm"] / 2 * 0.8
    return all(_free(columns, x + s * r * c, y + s * r * w, z + 0.2) for s in (0.0, 1.0) for c, w in _RIM[::2])


_LAST = {}


def _seen(everything, way) -> Columns:
    key = (id(everything), way)
    if key not in _LAST:
        for old in [k for k in _LAST if k[0] != id(everything)]:
            del _LAST[old]
        _LAST[key] = Columns([t for tris in everything.values() for t in tris], frame_along(way))
    return _LAST[key]


def _guess_sides(normals, holes, area) -> list:
    """The six sides, and those the part's slanted flats and holes look at."""
    ways, extra = list(_SIDES), {}
    for i, n in normals.items():
        extra[tuple(round(c, 4) for c in n)] = extra.get(tuple(round(c, 4) for c in n), 0.0) + area[i]
    for i, h in holes.items():
        if h["full"]:
            for sign in (1, -1):
                key = tuple(round(sign * c, 4) for c in h["axis"])
                extra[key] = extra.get(key, 0.0) + area[i]
    for way in sorted(extra, key=lambda w: -extra[w]):
        if len(ways) < 14 and not any(dot(way, w) > 1 - 1e-4 for w in ways):
            ways.append(_unit(way))
    return ways


TOOLS = (check_machinability,)
READ_ONLY = {"check_machinability"}
