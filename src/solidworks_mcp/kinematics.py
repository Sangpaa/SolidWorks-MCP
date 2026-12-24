"""Joints from mates: which components move as one, about which axes the others
turn or slide, and which joints close loops. Pure Python, no SolidWorks.

Each mate forbids some small motions between two components. Written as linear
equations in the velocities of all components (a turn rate w and the velocity v
of the point at the origin, for each), what is left to move is their null space.
"""

import math

from .columns import cross, dot, frame_along

GROUND = ""
_SMALL = 1e-7


def null_space(rows: list, size: int) -> list:
    """Basis of the x with row . x = 0 for every row (Gauss-Jordan, full rows)."""
    reduced = []  # (pivot column, row)
    for row in rows:
        row = list(row)
        for pivot, other in reduced:
            f = row[pivot]
            if f:
                row = [a - f * b for a, b in zip(row, other)]
        pivot = max(range(size), key=lambda k: abs(row[k]))
        if abs(row[pivot]) < _SMALL:
            continue
        lead = row[pivot]
        row = [a / lead for a in row]
        reduced = [(p, [a - o[pivot] * b for a, b in zip(o, row)] if o[pivot] else o) for p, o in reduced]
        reduced.append((pivot, row))
    pivots = {p for p, _ in reduced}
    basis = []
    for free in (k for k in range(size) if k not in pivots):
        x = [0.0] * size
        x[free] = 1.0
        for pivot, row in reduced:
            x[pivot] = -row[free]
        basis.append(x)
    return basis


def mate_rows(kind: str, first: tuple, second: tuple) -> list | None:
    """The equations of a mate on the relative motion (wx, wy, wz, vx, vy, vz)
    of its second component against the first, or None for a kind not known.
    first, second: ('point' | 'line' | 'plane', point in m, direction or None)."""
    def at(p, along):  # velocity of the point p along a direction: v.a + (w x p).a
        return [*cross(p, along), *along]

    def turn(about):
        return [*about, 0.0, 0.0, 0.0]

    if kind == "lock":
        return [[float(i == k) for i in range(6)] for k in range(6)]
    (one, p, d), (two, q, e) = first, second
    if one == "point" or (one == "line" and two == "plane"):
        if (one, two) != ("point", "point"):
            (one, p, d), (two, q, e) = (two, q, e), (one, p, d)  # plane, then line, then point
    flat = [a for a in (d, e) if a is not None]
    if kind in ("parallel", "perpendicular", "angle") and len(flat) < 2:
        return None
    aligned = (one == two) == (kind != "perpendicular")  # the two directions run along each other
    if kind == "angle":
        axis = cross(d, e)
        return [turn(axis)] if math.hypot(*axis) > 1e-6 else []
    if kind in ("parallel", "perpendicular"):
        if aligned:
            u, v, _ = frame_along(d)
            return [turn(u), turn(v)]
        return [turn(cross(d, e))]
    if kind not in ("coincident", "concentric", "distance"):
        return None
    if two == "point":
        if one == "point":
            return [at(q, a) for a in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))] if kind != "distance" else None
        if one == "plane":
            return [at(q, d)]
        u, v, _ = frame_along(d)
        return [at(q, u), at(q, v)]
    if one == "plane" and two == "line":
        return [at(q, d), turn(cross(d, e))]
    u, v, _ = frame_along(d)
    turns = [turn(u), turn(v)]
    if one == "plane":
        return [*turns, at(q, d)]
    if kind == "distance":
        apart = [b - a for a, b in zip(p, q)]
        apart = [c - dot(apart, d) * k for c, k in zip(apart, d)]
        length = math.hypot(*apart)
        return [*turns, at(q, [c / length for c in apart])] if length > 1e-9 else None
    return [*turns, at(q, u), at(q, v)]


def freedom(basis: list) -> dict:
    """What a set of relative motions is: {'kind': 'fixed' | 'hinge' | 'slide' |
    'cylinder' | 'ball' | 'free', 'axis', 'point' (m)}."""
    turning = _independent([b[:3] for b in basis])
    if not basis:
        return {"kind": "fixed"}
    if not turning:
        slides = _independent([b[3:] for b in basis])
        return {"kind": "slide", "axis": _forward(slides[0])} if len(slides) == 1 else {"kind": "free"}
    if len(turning) == 1:
        axis = _forward(turning[0])
        slides = _independent([_without(b, basis, axis) for b in basis])
        lead = max(basis, key=lambda b: abs(dot(b[:3], axis)))
        rate = dot(lead[:3], axis)
        v = [c / rate for c in lead[3:]]
        point = cross(axis, v)  # the point of the axis nearest the origin
        pitch = dot(v, axis)
        if not slides and abs(pitch) < 1e-6:
            return {"kind": "hinge", "axis": axis, "point": point}
        if len(slides) == 1 and abs(dot(_unit(slides[0]), axis)) > 1 - 1e-6:
            return {"kind": "cylinder", "axis": axis, "point": point}
        return {"kind": "free"}
    if len(turning) == 3 and len(basis) == 3:
        # a point c that stays: v + w x c = 0 for all three
        rows, right = [], []
        for b in basis:
            w, v = b[:3], b[3:]
            rows += [[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]]
            right += [-c for c in v]
        centre = _least_squares(rows, right)
        if centre and all(abs(dot(r, centre) - s) < 1e-6 for r, s in zip(rows, right)):
            return {"kind": "ball", "point": centre}
    return {"kind": "free"}


def _without(b, basis, axis) -> list:
    """Motion b less its turning, borrowed from the motion that turns most."""
    lead = max(basis, key=lambda x: abs(dot(x[:3], axis)))
    f = dot(b[:3], axis) / dot(lead[:3], axis)
    return [p - f * q for p, q in zip(b[3:], lead[3:])]


def _independent(vectors) -> list:
    out = []
    for v in vectors:
        for u in out:
            k = dot(u, v)
            v = [a - k * b for a, b in zip(v, u)]
        length = math.hypot(*v)
        if length > 1e-6:
            out.append([c / length for c in v])
    return out


def _unit(v) -> list:
    length = math.hypot(*v)
    return [c / length for c in v]


def _forward(v) -> list:
    """The same axis with its largest part positive."""
    lead = max(v, key=abs)
    return [round(c * (1 if lead > 0 else -1), 9) + 0.0 for c in v]


def _least_squares(rows, right) -> list | None:
    a = [[sum(r[i] * r[j] for r in rows) for j in range(3)] + [sum(r[i] * s for r, s in zip(rows, right))] for i in range(3)]
    for i in range(3):
        k = max(range(i, 3), key=lambda n: abs(a[n][i]))
        if abs(a[k][i]) < 1e-12:
            return None
        a[i], a[k] = a[k], a[i]
        a[i] = [c / a[i][i] for c in a[i]]
        for n in range(3):
            if n != i:
                a[n] = [p - a[n][i] * q for p, q in zip(a[n], a[i])]
    return [a[i][3] for i in range(3)]


def find_joints(names: list, fixed: set, mates: list, driven: list = ()) -> dict:
    """Links and joints of a mated assembly. mates: {'name', 'a', 'b' (component
    or GROUND), 'rows' (b against a)}; driven: pairs of components a drive sits
    between, which stay joints where a loop has to be cut. Returns {'links': [[components]], first
    the fixed one, 'tree': [{'parent', 'child', 'mates', ...freedom()}],
    'loops': [the joints that close a loop], 'loose': [links nothing holds]}."""
    slot = {n: k for k, n in enumerate(n for n in names if n not in fixed)}
    size = 6 * len(slot)

    def spread(mate):
        for row in mate["rows"]:
            full = [0.0] * size
            for name, sign in ((mate["b"], 1.0), (mate["a"], -1.0)):
                if name in slot:
                    full[6 * slot[name]:6 * slot[name] + 6] = [sign * c for c in row]
            yield full

    motions = null_space([r for m in mates for r in spread(m)], size) if size else []

    def motion(name, x):
        return x[6 * slot[name]:6 * slot[name] + 6] if name in slot else [0.0] * 6

    # components that never move against each other are one link
    links = [[n for n in names if n in fixed]]
    of = {GROUND: 0, **{n: 0 for n in links[0]}}
    patterns = [[motion(link[0], x) if link else [0.0] * 6 for x in motions] for link in links]
    for name in (n for n in names if n not in fixed):
        own = [motion(name, x) for x in motions]
        same = next((k for k, p in enumerate(patterns)
                     if all(abs(a - b) < 1e-6 for q, r in zip(own, p) for a, b in zip(q, r))), None)
        if same is None:
            links.append([])
            patterns.append(own)
            same = len(links) - 1
        links[same].append(name)
        of[name] = same
    between = {}
    for mate in mates:
        a, b = of[mate["a"]], of[mate["b"]]
        if a != b:
            key = (min(a, b), max(a, b))
            between.setdefault(key, []).append((mate, 1.0 if a < b else -1.0))
    edges = []
    for (a, b), held in between.items():
        basis = null_space([[s * c for c in row] for mate, s in held for row in mate["rows"]], 6)
        joint = freedom(basis)
        relative = [[q - p for p, q in zip(patterns[a][k], patterns[b][k])] for k in range(len(motions))]
        joint = _used(joint, relative)
        edges.append({"parent": a, "child": b, "mates": [mate["name"] for mate, _ in held], **joint})
    # the joints of the tree, cheapest first; what closes a loop is kept apart. Simulators
    # close loops at points, so slides and driven hinges go into the tree before others
    driven = [{of[n] for n in pair} for pair in driven]
    cost = {"slide": 0, "cylinder": 2, "ball": 3}
    group = list(range(len(links)))
    chosen, loops = [], []
    for edge in sorted((e for e in edges if e["kind"] != "free"), key=lambda e: cost.get(
            e["kind"], 0.5 if {e["parent"], e["child"]} in driven else 1)):
        a, b = group[edge["parent"]], group[edge["child"]]
        if a == b:
            loops.append(edge)
            continue
        group = [a if g == b else g for g in group]
        chosen.append(edge)
    tree, inside = [], [0]
    for link in inside:  # grows while it runs: outwards from the fixed link
        for edge in [e for e in chosen if link in (e["parent"], e["child"])]:
            chosen.remove(edge)
            if edge["child"] == link:
                edge = {**edge, "parent": link, "child": edge["parent"]}
            tree.append(edge)
            inside.append(edge["child"])
    loops += [e for e in edges if e["kind"] == "free"]
    return {"links": links, "tree": tree, "loops": [e for e in loops if e["parent"] in inside and e["child"] in inside],
            "loose": [k for k in range(len(links)) if k not in inside], "freedom": len(motions)}


def _used(joint, relative) -> dict:
    """A cylinder joint that the rest of the mechanism only lets turn or only
    lets slide is a hinge or a slide."""
    if joint["kind"] != "cylinder":
        return joint
    axis, point = joint["axis"], joint["point"]
    turns = any(abs(dot(r[:3], axis)) > 1e-6 for r in relative)
    slides = any(abs(dot([v + c for v, c in zip(r[3:], cross(r[:3], point))], axis)) > 1e-6 for r in relative)
    if turns and not slides:
        return {**joint, "kind": "hinge"}
    if slides and not turns:
        return {"kind": "slide", "axis": axis}
    return joint
