"""Reading the outline of an ASCII DXF file: lines, arcs, circles and polylines
in millimetres. No SolidWorks here."""

import math

from .errors import SolidWorksError

_UNIT_MM = {0: 1.0, 1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 13: 0.001}  # $INSUNITS


def _pairs(text):
    lines = text.splitlines()
    for i in range(0, len(lines) - 1, 2):
        try:
            yield int(lines[i].strip()), lines[i + 1].strip()
        except ValueError:
            raise SolidWorksError(f"Line {i + 1} is no DXF group code: only ASCII DXF files can be read.") from None


def _bulge(start, end, bulge):
    """The arc of a polyline segment: tan of a quarter of its angle."""
    (x1, y1), (x2, y2) = start, end
    chord = math.hypot(x2 - x1, y2 - y1)
    offset = (1 / bulge - bulge) / 4  # centre from the chord's middle, over the chord
    center = (x1 + x2) / 2 - (y2 - y1) * offset, (y1 + y2) / 2 + (x2 - x1) * offset
    return {"arc": True, "center": center, "radius": chord * (1 + bulge * bulge) / (4 * abs(bulge)),
            "start": start if bulge > 0 else end, "end": end if bulge > 0 else start}


def _polyline(points, closed):
    out = []
    for i in range(len(points) if closed else len(points) - 1):
        (x1, y1, bulge), (x2, y2, _) = points[i], points[(i + 1) % len(points)]
        if math.hypot(x2 - x1, y2 - y1) < 1e-9:
            continue
        out.append(_bulge((x1, y1), (x2, y2), bulge) if bulge else {"line": True, "start": (x1, y1), "end": (x2, y2)})
    return out


def read_dxf(text: str, layers=None) -> tuple:
    """(entities in mm, {type: count} left out). An arc runs anticlockwise from
    start to end."""
    records, section, unit, variable, current = [], None, 1.0, None, None
    previous = None
    for code, value in _pairs(text):
        if code == 0:
            current = {"type": value, "groups": []} if section == "ENTITIES" else None
            if value == "ENDSEC":
                section, current = None, None
            if current is not None:
                records.append(current)
        elif code == 2 and previous == (0, "SECTION"):
            section = value
        elif code == 9:
            variable = value
        elif section == "HEADER" and variable == "$INSUNITS" and code == 70:
            unit = _UNIT_MM.get(int(value))
            if unit is None:
                raise SolidWorksError(f"The DXF file's unit ($INSUNITS {value}) is not one this reads.")
        elif current is not None:
            current["groups"].append((code, value))
        previous = code, value

    out, skipped, polyline = [], {}, None
    for record in records:
        kind, groups = record["type"], record["groups"]
        first = {}
        for code, value in groups:
            first.setdefault(code, value)

        def number(code, default=0.0):
            return float(first.get(code, default))

        if kind == "SEQEND" and polyline is not None:
            out += _polyline(polyline["points"], polyline["closed"])
            polyline = None
            continue
        if kind == "VERTEX" and polyline is not None:
            polyline["points"].append((number(10), number(20), number(42)))
            continue
        if layers is not None and first.get(8) not in layers:
            continue
        if number(230, 1.0) < 0:
            skipped[f"{kind} (mirrored)"] = skipped.get(f"{kind} (mirrored)", 0) + 1
        elif kind == "LINE":
            out.append({"line": True, "start": (number(10), number(20)), "end": (number(11), number(21))})
        elif kind == "CIRCLE":
            out.append({"circle": True, "center": (number(10), number(20)), "radius": number(40)})
        elif kind == "ARC":
            center, radius = (number(10), number(20)), number(40)
            start, end = ((center[0] + radius * math.cos(math.radians(a)), center[1] + radius * math.sin(math.radians(a)))
                          for a in (number(50), number(51)))
            out.append({"arc": True, "center": center, "radius": radius, "start": start, "end": end})
        elif kind == "POLYLINE":
            polyline = {"points": [], "closed": bool(int(number(70)) & 1)}
        elif kind == "LWPOLYLINE":
            points = []
            for code, value in groups:
                if code == 10:
                    points.append([float(value), 0.0, 0.0])
                elif code == 20:
                    points[-1][1] = float(value)
                elif code == 42:
                    points[-1][2] = float(value)
            out += _polyline(points, bool(int(number(70)) & 1))
        else:
            skipped[kind] = skipped.get(kind, 0) + 1
    if unit != 1.0:
        for entity in out:
            for key in ("start", "end", "center"):
                if key in entity:
                    entity[key] = tuple(c * unit for c in entity[key])
            if "radius" in entity:
                entity["radius"] *= unit
    return out, skipped
