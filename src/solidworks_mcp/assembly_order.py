"""Can the parts of an assembly be put together: which way each comes out, in
what order, and what is locked in.

Every pair of components is compared along straight lines: moved along a
direction, does one run into the other? From these answers the parts are taken
off one after another. Where no single part comes off, the smallest group that
leaves together is taken off and then taken apart by itself (the directional
blocking graph of Wilson and Latombe, 1994). The answers of a pair do not
depend on what else is there, so each is worked out once.

Only straight paths count. The first half needs no SolidWorks and is unit-tested.
"""

import math
import re

from . import binding
from .columns import Columns, cross, dot, frame_along
from .errors import SolidWorksError
from .units import m_to_mm

_GRID = 24  # samples across the smaller of two parts, besides those along its edges
_CONTACT_MM = 0.1  # overlap along the path up to this is a contact, rounded by the mesh
_MAX_SAMPLES = 6000
_RING = re.compile(r"(?i)(^|[^a-z])(stw|rtw|etw|c-?ring|e-?ring|circlip|snap ?ring|retaining ?ring|스냅링|멈춤링)([^a-z]|$)")
_GROOVE_MM = 1.0  # a snap ring stopped sooner than this is in its groove, and is opened to come out
_SCREW = re.compile(r"(?i)(^|[^a-z])(shcs|lhcs|bhcs|fhcs|hcs|cbs?|screw|bolt|볼트|나사)([^a-z]|$)")


class Parts:
    """Components as meshes ({name: triangles} in assembly mm) and the answers to
    'what stops this one going that way'."""

    def __init__(self, meshes: dict, tolerance_mm: float = 0.2, sag_mm: dict | None = None,
                 travel_mm: dict | None = None, rings: dict | None = None):
        self.meshes = meshes
        self.tolerance = tolerance_mm
        self.sag = sag_mm or {}
        self.travel = travel_mm or {}
        self.rings = rings or {}  # snap rings with their axes: opened, they leave their groove along it
        self.box = {name: (tuple(min(p[i] for t in tris for p in t[:3]) for i in range(3)),
                           tuple(max(p[i] for t in tris for p in t[:3]) for i in range(3)))
                    for name, tris in meshes.items()}
        self.size = {name: math.prod(max(h - l, 0.01) for l, h in zip(*box)) for name, box in self.box.items()}
        self.overlaps = {}  # (a, b) -> deepest overlap found where they sit
        self._seen, self._gaps = {}, {}

    def seen(self, name, axis) -> Columns:
        key = (name, axis)
        if key not in self._seen:
            self._seen[key] = Columns(self.meshes[name], frame_along(axis))
        return self._seen[key]

    def gap(self, a, b, direction) -> float | None:
        """How far `a` moves along `direction` before it runs into `b` (0 =
        they touch), or None if it passes. Distances of the first contact found,
        not always the smallest."""
        axis, sign = _axis_and_sense(direction)
        pair = (a, b, axis) if a < b else (b, a, axis)
        if pair not in self._gaps:
            self._gaps[pair] = self._compare(*pair)
        ahead, behind = self._gaps[pair]
        # a moving one way meets b as b moving the other way meets a
        found = (ahead if sign > 0 else behind) if a < b else (behind if sign > 0 else ahead)
        if a in self.rings:
            if abs(dot(self.rings[a], direction)) < 1 - 1e-6:
                return 0.0
            return None if found is not None and found < _GROOVE_MM else found
        limit = self.travel.get(a)
        return None if found is not None and limit is not None and found > limit else found

    def _compare(self, a, b, axis) -> tuple:
        """(gap of a moving along +axis to b, gap along -axis)."""
        first, second = self.seen(a, axis), self.seen(b, axis)
        low = [max(p, q) for p, q in zip(first.low[:2], second.low[:2])]
        high = [min(p, q) for p, q in zip(first.high[:2], second.high[:2])]
        margin = max(self.tolerance, 1.5 * (self.sag.get(a, 0.0) + self.sag.get(b, 0.0)))
        if any(h - l < 2 * margin for l, h in zip(low, high)):
            return None, None
        found = [None, None]
        want = [second.high[2] > first.low[2], second.low[2] < first.high[2]]
        limits = [self._limit(a, b, second.low[2] - first.high[2]), self._limit(a, b, first.low[2] - second.high[2])]
        for x, y in self._samples(first, second, low, high, margin):
            hits = self._hits(first, second, x, y, (a, b))
            for way in (0, 1):
                gap = hits[way]
                if gap is None or (found[way] is not None and gap >= found[way] - 1e-6):
                    continue
                # a wall both parts share is no obstacle: it must reach the margin either side
                beside = ((x + margin, y), (x - margin, y), (x, y + margin), (x, y - margin))
                if all(self._hits(first, second, *q, None)[way] is not None for q in beside):
                    found[way] = gap
            if all(found[w] is not None and found[w] <= max(limits[w], _CONTACT_MM) or not want[w] for w in (0, 1)):
                break
        return tuple(found)

    def _limit(self, a, b, box_gap) -> float:
        """A gap no larger than this cannot be bettered in a way that matters."""
        return max(0.0, box_gap) if self.travel.get(a) or self.travel.get(b) else math.inf

    @staticmethod
    def _samples(first, second, low, high, margin):
        yield_x, yield_y = high[0] - low[0], high[1] - low[1]
        order = sorted(range(_GRID * _GRID), key=lambda k: (k * 197) % (_GRID * _GRID))  # spread out: hits come early
        for k in order:
            yield (low[0] + yield_x * (k % _GRID + 0.4871) / _GRID, low[1] + yield_y * (k // _GRID + 0.5237) / _GRID)
        inside = [q for columns in (first, second) for q in columns.outline_points(1.6 * margin)
                  if low[0] < q[0] < high[0] and low[1] < q[1] < high[1]]
        step = max(1, len(inside) // _MAX_SAMPLES + 1)
        yield from inside[::step]

    def _hits(self, first, second, x, y, names) -> tuple:
        mine = first.at(x, y)
        if not mine:
            return None, None
        others = second.at(x, y)
        if not others:
            return None, None
        ahead = behind = None
        for low, high in mine:
            for other_low, other_high in others:
                overlap = min(high, other_high) - max(low, other_low)
                if overlap > _CONTACT_MM:
                    if names is not None:
                        self.overlaps[names] = max(self.overlaps.get(names, 0.0), overlap)
                    continue  # they share material here already (a thread, a press fit)
                if other_low + other_high > low + high:
                    gap = max(0.0, other_low - high)
                    ahead = gap if ahead is None else min(ahead, gap)
                else:
                    gap = max(0.0, low - other_high)
                    behind = gap if behind is None else min(behind, gap)
        return ahead, behind


def _axis_and_sense(direction) -> tuple:
    """A direction as (axis, +1 or -1), so that both senses share one answer."""
    d = tuple(round(c, 6) + 0.0 for c in direction)
    first = next(c for c in d if abs(c) > 1e-6)
    return (d, 1) if first > 0 else (tuple(-c + 0.0 for c in d), -1)


def take_apart(parts: Parts, directions: list, names: list | None = None) -> dict:
    """{'steps': [{'remove': [names], 'direction': (x, y, z)}, ...], 'stuck':
    [{'parts': [...], 'held_by': {part: {direction: [parts]}}}]}, the parts that
    come off first first. A group that leaves together is taken apart after it."""
    steps, stuck = [], []
    todo = [list(names if names is not None else parts.meshes)]
    while todo:
        left = todo.pop()
        while len(left) > 1:
            single = _single(parts, left, directions)
            if single:
                name, direction = single
                steps.append({"remove": [name], "direction": direction})
                left.remove(name)
                continue
            group = _smallest_group(parts, left, directions)
            if group is None:
                stuck.append({"parts": left, "held_by": {
                    n: {_label(d): held for d in directions if (held := _blockers(parts, n, left, d))} for n in left}})
                break
            members, direction = group
            steps.append({"remove": members, "direction": direction})
            left = [n for n in left if n not in members]
            todo.append(list(members))
    return {"steps": steps, "stuck": stuck}


def _blockers(parts, name, others, direction) -> list:
    return [o for o in others if o != name and parts.gap(name, o, direction) is not None]


def _single(parts, left, directions):
    """The smallest part that comes off by itself, with its direction."""
    for name in sorted(left, key=lambda n: parts.size[n])[:-1] or left:
        for direction in directions:
            if not any(parts.gap(name, o, direction) is not None for o in left if o != name):
                return name, direction
    return None


def _smallest_group(parts, left, directions):
    """The fewest parts that leave together: a strongly connected group of 'is
    stopped by' that nothing outside it stops."""
    best = None
    for direction in directions:
        stopped_by = {n: _blockers(parts, n, left, direction) for n in left}
        for group in _strong_groups(stopped_by):
            if len(group) < len(left) and all(o in group for n in group for o in stopped_by[n]):
                size = len(group), sum(parts.size[n] for n in group)
                if best is None or size < best[0]:
                    best = size, sorted(group), direction
    return None if best is None else best[1:]


def _strong_groups(graph) -> list:
    """Strongly connected components (Tarjan, without recursion)."""
    index, low, on_stack, stack, groups = {}, {}, set(), [], []
    for root in graph:
        if root in index:
            continue
        work = [(root, iter(graph[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, edges = work[-1]
            for target in edges:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    on_stack.add(target)
                    work.append((target, iter(graph[target])))
                    break
                if target in on_stack:
                    low[node] = min(low[node], index[target])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = set()
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        group.add(member)
                        if member == node:
                            break
                    groups.append(group)
    return groups


def _room(parts, name, others, axis) -> float:
    """How far a screw that is held can come out along its axis, the better way, mm."""
    ways = [axis, tuple(-c for c in axis)]
    return round(max(min((g for o in others if o != name and (g := parts.gap(name, o, d)) is not None), default=math.inf)
                     for d in ways), 1)


def _label(direction) -> str:
    for i, axis in enumerate("xyz"):
        if abs(abs(direction[i]) - 1.0) < 1e-4:
            return ("+" if direction[i] > 0 else "-") + axis
    return "[" + ", ".join(f"{c:.4g}" for c in direction) + "]"


# --- with SolidWorks ------------------------------------------------------------


def _mesh(session, comp) -> tuple:
    """(triangles in assembly mm, greatest mesh sag on its cylinders in mm,
    {axis: cylinder area}) of a component."""
    triangles, sag, axes = [], 0.0, {}
    for part in session._solid_parts(comp):
        rotation, shift, scale = session._frame(part)

        def turn(v, r=rotation):
            return tuple(sum(r[row][i] * v[i] for i in range(3)) for row in range(3))

        def place(p, t=shift, k=scale):
            return tuple(k * c + m_to_mm(s) for c, s in zip(turn(p), t))

        for body in session._solid_bodies(part):
            for item in body.GetFaces() or ():
                face = binding.wrap(item, session._mod.IFace2)
                own = session._face_triangles(face)
                triangles.extend((place(a), place(b), place(c), turn(n)) for a, b, c, n in own)
                surface = binding.wrap(face.GetSurface(), session._mod.ISurface)
                if surface is not None and surface.IsCylinder():
                    sag = max(sag, _sag(own, surface.CylinderParams))
                    axis, _ = _axis_and_sense(turn(surface.CylinderParams[3:6]))
                    axes[axis] = axes.get(axis, 0.0) + face.GetArea() * 1e6
    return triangles, sag, axes


def _sag(triangles, cylinder) -> float:
    """How far the mesh of a cylinder falls inside it, mm."""
    origin, axis = [m_to_mm(c) for c in cylinder[:3]], cylinder[3:6]
    radius, worst = m_to_mm(cylinder[6]), 0.0
    for a, b, c, _ in triangles[:200]:
        for p, q in ((a, b), (b, c), (c, a)):
            middle = [(i + j) / 2 - o for i, j, o in zip(p, q, origin)]
            worst = max(worst, radius - math.hypot(*cross(middle, axis)))
    return worst


def _parse(session, direction) -> tuple:
    if isinstance(direction, str):
        return tuple(session._parse_direction(direction))
    if len(direction) != 3 or not any(direction):
        raise SolidWorksError(f"A direction is '+z' or [x, y, z] (got {direction}).")
    length = math.hypot(*direction)
    return tuple(c / length for c in direction)


def check_assembly_order(session, components: list | None = None, inside: str | None = None, directions: list | None = None,
                         screws: list | None = None, tool_mm: float = 60.0, tolerance_mm: float = 0.2) -> dict:
    """Which way the components come out along straight lines, in what order, and what is locked in."""
    asm = session._require_assembly()
    if inside:
        comps = [binding.wrap(c, session._mod.IComponent2)
                 for c in session._component_by_name(asm, inside).GetChildren() or ()]
    else:
        comps = session._components(asm)
    if components:
        wanted = [str(n).lower() for n in components]
        named = [c for c in comps if any(_is_named(c.Name2, w) for w in wanted)]
        missing = [w for w in wanted if not any(_is_named(c.Name2, w) for c in comps)]
        if missing:
            raise SolidWorksError(f"No component {', '.join(missing)} here. Present: {[c.Name2 for c in comps]}.")
        comps = named
    if tolerance_mm <= 0 or tool_mm < 0:
        raise SolidWorksError("tolerance_mm must be above 0 and tool_mm not below 0.")
    meshes, sag, axes, travel = {}, {}, {}, {}
    for comp in comps:
        triangles, own_sag, own_axes = _mesh(session, comp)
        if not triangles:
            continue  # suppressed, or without a solid
        meshes[comp.Name2], sag[comp.Name2] = triangles, own_sag
        if own_axes:
            axes[comp.Name2] = max(own_axes, key=own_axes.get)
    if len(meshes) < 2:
        raise SolidWorksError("check_assembly_order needs at least two components with solids.")
    is_screw = [n for n in meshes if (any(_is_named(n, str(w).lower()) for w in screws) if screws is not None
                                      else _SCREW.search(n.split("/")[-1]))]
    for name in is_screw:  # out by its own length and the tool behind it, not to the far wall
        along = [dot(p, axes.get(name, (0.0, 0.0, 1.0))) for t in meshes[name] for p in t[:3]]
        travel[name] = max(along) - min(along) + tool_mm
    if directions:
        ways = [_parse(session, d) for d in directions]
    else:
        ways = [(0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)]
        for axis in axes.values():  # and along the pins, screws and bearings that lie askew
            if not any(abs(dot(axis, w)) > 1 - 1e-6 for w in ways):
                ways += [axis, tuple(-c for c in axis)]
    rings = {n: axes[n] for n in meshes if n in axes and n not in is_screw and _RING.search(n.split("/")[-1])}
    parts = Parts(meshes, tolerance_mm, sag, travel, rings)
    found = take_apart(parts, ways)
    for group in found["stuck"]:  # what a shorter screw or key would have to do with
        room = {n: _room(parts, n, group["parts"], axes[n]) for n in group["parts"] if n in is_screw and n in axes}
        if room:
            group["screw_room_mm"] = room
    return {
        "ok": True, "components": len(meshes), "can_be_taken_apart": not found["stuck"],
        "take_apart": [{"step": i + 1, "remove": s["remove"], "direction": _label(s["direction"])}
                       for i, s in enumerate(found["steps"])],
        "stuck": found["stuck"],
        "overlapping": [{"components": list(pair), "depth_mm": round(depth, 3)}
                        for pair, depth in sorted(parts.overlaps.items(), key=lambda o: -o[1])],
        "screws": len(is_screw), "snap_rings": len(rings), "directions": [_label(d) for d in ways],
        "mesh_sag_mm": round(max(sag.values()), 3),
    }


def _is_named(name, wanted) -> bool:
    """'Leg-1/Pin-2' by its path, 'Pin-2', 'Pin' or the start of a name ending in *."""
    own = name.lower()
    last = own.split("/")[-1]
    if wanted.endswith("*"):
        return last.startswith(wanted[:-1])
    return wanted in (own, last, last.rsplit("-", 1)[0])


TOOLS = (check_assembly_order,)
READ_ONLY = {"check_assembly_order"}
