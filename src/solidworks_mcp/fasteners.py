"""Bolted joints of an assembly: does each screw reach far enough into its thread,
does it bottom out, do its holes line up, and does its head press the part below
it too hard.

Holes and shanks are found by their cylinders, whatever made them. The sums need
no SolidWorks and are unit-tested.
"""

import math
import re

from . import binding
from .assembly_order import _SCREW, _is_named
from .columns import cross, dot
from .errors import SolidWorksError
from .units import m_to_mm

_PITCH = {1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25, 10: 1.5, 12: 1.75, 14: 2.0, 16: 2.0,
          20: 2.5, 24: 3.0}  # ISO coarse thread, mm

_NUT = re.compile(r"(?<![a-z])nut(?![a-z])", re.IGNORECASE)


def thread_of(diameter_mm: float, name: str = "") -> tuple | None:
    """(size, pitch) of the ISO coarse thread of a screw: the size in its name
    ('SHCS_M6x20') when the shank measures anything from that thread's core to its
    major diameter, else the size whose major diameter the shank has (6 % under at
    most), else the size drawn at its tap drill."""
    named = re.search(r"(?<![a-z0-9])m(\d+(?:[.,]\d+)?)(?![0-9])", name, re.IGNORECASE)
    size = float(named.group(1).replace(",", ".")) if named else None
    if size in _PITCH and size - 1.3 * _PITCH[size] <= diameter_mm <= 1.01 * size:
        return size, _PITCH[size]
    fits = [d for d in _PITCH if 0.94 * d <= diameter_mm <= 1.01 * d] or [
        d for d in _PITCH if abs(d - _PITCH[d] - diameter_mm) < 0.03 * d]
    return (max(fits), _PITCH[max(fits)]) if fits else None


def stress_area(size: float, pitch: float) -> float:
    """Tensile stress area of an ISO metric thread, mm2 (ISO 898-1)."""
    return math.pi / 4 * (size - 0.9382 * pitch) ** 2


def preload(size: float, pitch: float, torque_nm: float | None, nut_factor: float, use: float, yield_mpa: float) -> float:
    """Preload in N: from the torque (T = K d F), or as a share of the screw's yield load."""
    return 1000 * torque_nm / (nut_factor * size) if torque_nm else use * yield_mpa * stress_area(size, pitch)


def judge(screw: dict, holes: list) -> dict:
    """What a screw meets. screw: {'point', 'axis' (from the tip to the head),
    'shank_mm', 'head_mm', 'under_head', 'tip', 'thread'} with under_head and
    tip as positions along the axis; holes: [{'part', 'diameter_mm', 'low',
    'high', 'offset_mm', 'tilt_deg', 'open_below'}] along the same axis."""
    size, pitch = screw["thread"]
    tapped = [h for h in holes if 0.72 * size <= h["diameter_mm"] < 0.985 * size or
              abs(h["diameter_mm"] - size) < 0.015 * size and h["low"] < screw["under_head"] - 0.5 and not h["is_first"]]
    clearance = [h for h in holes if h not in tapped and h["diameter_mm"] < screw["head_mm"] - 0.05]
    grip = {}
    for h in tapped:
        length = min(h["high"], screw["under_head"]) - max(h["low"], screw["tip"])
        if length > 0:
            grip.setdefault(h["part"], []).append((max(h["low"], screw["tip"]), min(h["high"], screw["under_head"])))
    engaged = {part: _joined(spans) for part, spans in grip.items()}
    out = {"thread": f"M{size:g}", "length_mm": round(screw["under_head"] - screw["tip"], 2)}
    if engaged:
        part = max(engaged, key=engaged.get)
        own = [h for h in tapped if h["part"] == part]
        out.update({"threaded_into": part, "engagement_mm": round(engaged[part], 2),
                    "engagement_per_d": round(engaged[part] / size, 2)})
        bottom = min(h["low"] for h in own)
        if not any(h["open_below"] for h in own if h["low"] < bottom + 1e-6):
            out["room_below_tip_mm"] = round(screw["tip"] - bottom, 2)
    through = [h for h in clearance if h["high"] > screw["tip"] and h["low"] < screw["under_head"]]
    out["passes_through"] = sorted({h["part"] for h in through})
    # only what the shank can touch counts as out of line: screws and threads have play of their own
    play = [(h["part"], round(h["offset_mm"] - (h["diameter_mm"] - max(size, screw["shank_mm"])) / 2, 3)) for h in through]
    out["out_of_line"] = [{"part": h["part"], "offset_mm": round(h["offset_mm"], 3), "tilt_deg": round(h["tilt_deg"], 3)}
                          for h in tapped if h["part"] in engaged and (h["offset_mm"] > 0.05 or h["tilt_deg"] > 0.2)]
    out["hits_hole"] = [{"part": part, "by_mm": by} for part, by in play if by > 0.01]
    seat = [h for h in clearance if abs(h["high"] - screw["under_head"]) < 0.3]
    if seat:
        hole = max(seat, key=lambda h: h["diameter_mm"])
        out["seat"] = {"part": hole["part"], "hole_mm": round(hole["diameter_mm"], 3),
                       "area_mm2": round(math.pi / 4 * (screw["head_mm"] ** 2 - hole["diameter_mm"] ** 2), 2)}
    return out


def _joined(spans) -> float:
    """Total length of overlapping spans."""
    total, end = 0.0, -math.inf
    for low, high in sorted(spans):
        total += max(0.0, high - max(low, end))
        end = max(end, high)
    return total


def shape_of(cylinders) -> dict | None:
    """The screw a part's outer cylinders make: [(point, axis, radius, low, high)]
    -> point, axis from tip to head, shank, head, where the head sits, the tip."""
    if not cylinders:
        return None
    longest = max(cylinders, key=lambda c: c[4] - c[3])
    point, axis = longest[0], longest[1]
    same = []
    for p, a, r, low, high in cylinders:
        if abs(dot(a, axis)) < 1 - 1e-6 or math.hypot(*cross([q - o for q, o in zip(p, point)], axis)) > 0.01:
            continue
        shift, sense = dot([q - o for q, o in zip(p, point)], axis), 1 if dot(a, axis) > 0 else -1
        ends = sorted((shift + sense * low, shift + sense * high))
        same.append((r, *ends))
    head = max(same)
    shank = [c for c in same if c[0] < 0.9 * head[0]]
    if not shank:
        return None
    radius = max(c[0] for c in shank if c[2] - c[1] > 0.3 * (max(s[2] for s in shank) - min(s[1] for s in shank)))
    low, high = min(c[1] for c in shank), max(c[2] for c in shank)
    up = head[1] + head[2] > low + high
    sign = 1 if up else -1
    return {"point": point, "axis": tuple(sign * c for c in axis), "shank_mm": 2 * radius, "head_mm": 2 * head[0],
            "under_head": head[1] if up else -head[2], "tip": low if up else -high}


# --- with SolidWorks ------------------------------------------------------------


def _cylinders(session, part, known: dict) -> tuple:
    """(outer, inner) cylinders of a part in assembly mm: (point, axis, radius, low, high, open at low, open at high).
    known keeps those of each model, for its other copies."""
    rotation, shift, _ = session._frame(part)

    def turn(v):
        return tuple(sum(rotation[row][i] * v[i] for i in range(3)) for row in range(3))

    model = (part.GetPathName(), part.ReferencedConfiguration)
    if model not in known:
        known[model] = _own_cylinders(session, part)
    return tuple([(tuple(c + m_to_mm(s) for c, s in zip(turn(p), shift)), turn(a), *rest) for p, a, *rest in group]
                 for group in known[model])


def _own_cylinders(session, part) -> tuple:
    """The same in the part's own coordinates."""
    outer, inner = [], []
    for body in session._solid_bodies(part):
        flats = []
        found = []
        for item in body.GetFaces() or ():
            face = binding.wrap(item, session._mod.IFace2)
            surface = binding.wrap(face.GetSurface(), session._mod.ISurface)
            if surface is None:
                continue
            if surface.IsCylinder():
                found.append((face, surface.CylinderParams))
            elif surface.IsPlane():
                flats.append(face)
        for face, params in found:
            triangles = session._face_triangles(face)
            if not triangles:
                continue
            origin, length = [m_to_mm(c) for c in params[:3]], math.hypot(*params[3:6])
            axis, radius = tuple(c / length for c in params[3:6]), m_to_mm(params[6])
            along = [dot([q - o for q, o in zip(p, origin)], axis) for t in triangles for p in t[:3]]
            first = [q - o for q, o in zip(triangles[0][0], origin)]
            radial = [q - dot(first, axis) * a for q, a in zip(first, axis)]
            inward = dot(radial, triangles[0][3]) < 0
            entry = (tuple(origin), axis, radius, min(along), max(along))
            if not inward:
                outer.append(entry)
                continue
            closed = [any(_closes(flat, [o + end * a for o, a in zip(origin, axis)], axis, radius) for flat in flats)
                      for end in (min(along), max(along))]
            inner.append((*entry, not closed[0], not closed[1]))
    return outer, inner


def _closes(flat, centre, axis, radius) -> bool:
    """Whether a flat face is the bottom of a hole ending at `centre`."""
    if abs(dot(flat.Normal, axis)) < 0.99:
        return False
    near = flat.GetClosestPointOn(*[c / 1000 for c in centre])
    return bool(near) and math.dist([m_to_mm(c) for c in near[:3]], centre) < 0.05 and radius > 0


def check_fasteners(session, components: list | None = None, min_engagement: float = 1.5, min_room_mm: float = 1.0,
                    torques_nm: dict | None = None, nut_factor: float = 0.2, screw_yield_mpa: float = 1100.0,
                    preload_share: float = 0.6, seat_limit_mpa: float | None = None) -> dict:
    """Thread engagement, room below the tip, alignment and head pressure of every screw."""
    if not 0 < preload_share <= 1 or nut_factor <= 0 or screw_yield_mpa <= 0 or min_engagement < 0:
        raise SolidWorksError("preload_share is above 0 and at most 1; nut_factor and screw_yield_mpa are above 0.")
    asm = session._require_assembly()
    parts = [p for c in session._components(asm) for p in session._solid_parts(c)]
    is_screw = [bool(any(_is_named(p.Name2, str(w).lower()) for w in components) if components
                     else _SCREW.search(p.Name2.split("/")[-1])) for p in parts]
    if not any(is_screw):
        raise SolidWorksError("No screws found by name: give components, such as ['SHCS_M6x20', 'Bolt*'].")
    boxes = [session._part_box(p) for p in parts]
    cache, known, rows, skipped = {}, {}, [], []

    def cylinders(i):
        if i not in cache:
            cache[i] = _cylinders(session, parts[i], known)
        return cache[i]

    for i in [i for i, s in enumerate(is_screw) if s]:
        screw = shape_of([c[:5] for c in cylinders(i)[0]])
        thread = thread_of(screw["shank_mm"], parts[i].Name2.split("/")[-1]) if screw else None
        if thread is None:
            skipped.append(parts[i].Name2)
            continue
        screw["thread"] = thread
        near = [k for k in range(len(parts)) if not is_screw[k] and boxes[k] and session._box_gap_mm(boxes[i], boxes[k]) <= 0.0]
        row = judge(screw, _holes_along(screw, near, parts, cylinders))
        rows.append((parts[i].Name2, row, thread, screw))
    out = []
    for name, row, (size, pitch), screw in rows:
        torque = _torque(torques_nm, size, name)
        force = preload(size, pitch, torque, nut_factor, preload_share, screw_yield_mpa)
        row["preload_n"] = round(force)
        if "seat" in row and row["seat"]["area_mm2"] > 0:
            row["seat"]["pressure_mpa"] = round(force / row["seat"]["area_mm2"], 1)
        row["problems"] = _problems(row, min_engagement, min_room_mm, seat_limit_mpa)
        out.append((name, row))
    return {"ok": True, "screws": len(out), "with_problems": sum(bool(r["problems"]) for _, r in out),
            "groups": _grouped(out), "not_understood": skipped,
            "assumed": {"nut_factor": nut_factor, "screw_yield_mpa": screw_yield_mpa, "preload_share": preload_share,
                        "torques_nm": torques_nm or {}, "seat_limit_mpa": seat_limit_mpa}}


def _holes_along(screw, near, parts, cylinders) -> list:
    """The holes of the parts around a screw that it runs through, along its axis."""
    point, axis, found = screw["point"], screw["axis"], []
    for k in near:
        for p, a, r, low, high, open_low, open_high in cylinders(k)[1]:
            away = [q - o for q, o in zip(p, point)]
            cosine = dot(a, axis)
            if abs(cosine) < 0.9995 or 2 * r > 4 * screw["head_mm"]:
                continue
            offset = math.hypot(*cross(away, axis))
            if offset > max(1.0, screw["shank_mm"] / 4):
                continue
            shift = dot(away, axis)
            ends = (shift + low, shift + high) if cosine > 0 else (shift - high, shift - low)
            if ends[1] < screw["tip"] or ends[0] > screw["under_head"] + 0.05:
                continue
            found.append({"part": parts[k].Name2, "diameter_mm": 2 * r, "low": ends[0], "high": ends[1], "offset_mm": offset,
                          "tilt_deg": math.degrees(math.acos(min(1.0, abs(cosine)))),
                          "open_below": open_low if cosine > 0 else open_high})
    top = max((h["high"] for h in found if h["high"] <= screw["under_head"] + 0.3), default=0.0)
    for h in found:
        h["is_first"] = abs(h["high"] - top) < 0.3
    return found


def _torque(torques, size, name) -> float | None:
    """The torque given for a screw: by its name, or for its size ('M6')."""
    for key, value in (torques or {}).items():
        if _is_named(name, str(key).lower()) or str(key).lower() == f"m{size:g}":
            return float(value)
    return None


def _problems(row, min_engagement, min_room_mm, seat_limit) -> list:
    out = []
    if "threaded_into" not in row:
        out.append("no threaded hole found")
    elif row["engagement_per_d"] < (min(min_engagement, 0.7) if _NUT.search(row["threaded_into"].split("/")[-1])
                                    else min_engagement):  # a nut is made to hold at its own height
        out.append(f"engagement {row['engagement_per_d']:g} d, below {min_engagement:g} d")
    if row.get("room_below_tip_mm", min_room_mm) < min_room_mm:
        out.append(f"tip {row['room_below_tip_mm']:g} mm above the bottom of the hole")
    out += [f"thread out of line in {h['part']} by {h['offset_mm']:g} mm" for h in row["out_of_line"]]
    out += [f"shank {h['by_mm']:g} mm into the wall of its hole in {h['part']}" for h in row["hits_hole"]]
    if "seat" not in row:
        out.append("no hole under the head: it clamps nothing, or holds a part by its edge")
    elif seat_limit and row["seat"].get("pressure_mpa", 0.0) > seat_limit:
        out.append(f"head pressure {row['seat']['pressure_mpa']:g} MPa, above {seat_limit:g} MPa")
    return out


def _grouped(rows) -> list:
    """Alike screws in one entry; those with problems first."""
    def plain(value):
        if isinstance(value, dict):
            return tuple((k, plain(v)) for k, v in sorted(value.items()))
        if isinstance(value, list):
            return tuple(map(plain, value))
        return value.rsplit("-", 1)[0] if isinstance(value, str) and value.rsplit("-", 1)[-1].isdigit() else value

    groups = {}
    for name, row in rows:
        key = (name.split("/")[-1].rsplit("-", 1)[0], plain({k: v for k, v in row.items() if k != "problems"}))
        groups.setdefault(key, {"screw": key[0], "count": 0, "names": [], **row})
        groups[key]["count"] += 1
        groups[key]["names"].append(name)
    for group in groups.values():
        group["names"] = group["names"][:4] + (["..."] if len(group["names"]) > 4 else [])
    return sorted(groups.values(), key=lambda g: (not g["problems"], -g["count"]))


TOOLS = (check_fasteners,)
READ_ONLY = {"check_fasteners"}
