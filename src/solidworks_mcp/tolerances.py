"""Tolerance stacks: what a chain of toleranced dimensions leaves for a gap.

Pure Python except for reading a dimension of the open model. The limits of fits
are those of ISO 286-1 and -2, computed from its tables of standard tolerances
and fundamental deviations; the unit tests compare them with printed limits.
"""

import math
import re

from . import binding
from .errors import SolidWorksError
from .units import m_to_mm

_SIZES = (3, 6, 10, 18, 30, 50, 80, 120, 180, 250)  # mm, upper end of each range
_IT = {  # um
    5: (4, 5, 6, 8, 9, 11, 13, 15, 18, 20), 6: (6, 8, 9, 11, 13, 16, 19, 22, 25, 29),
    7: (10, 12, 15, 18, 21, 25, 30, 35, 40, 46), 8: (14, 18, 22, 27, 33, 39, 46, 54, 63, 72),
    9: (25, 30, 36, 43, 52, 62, 74, 87, 100, 115), 10: (40, 48, 58, 70, 84, 100, 120, 140, 160, 185),
    11: (60, 75, 90, 110, 130, 160, 190, 220, 250, 290)}
_UPPER = {  # es of shafts, um
    "d": (-20, -30, -40, -50, -65, -80, -100, -120, -145, -170), "e": (-14, -20, -25, -32, -40, -50, -60, -72, -85, -100),
    "f": (-6, -10, -13, -16, -20, -25, -30, -36, -43, -50), "g": (-2, -4, -5, -6, -7, -9, -10, -12, -14, -15), "h": (0,) * 10}
_LOWER = {  # ei of shafts, um; k for grades 4 to 7
    "k": (0, 1, 1, 1, 2, 2, 2, 3, 3, 4), "m": (2, 4, 6, 7, 8, 9, 11, 13, 15, 17), "n": (4, 8, 10, 12, 15, 17, 20, 23, 27, 31),
    "p": (6, 12, 15, 18, 22, 26, 32, 37, 43, 50)}


def fit_limits(size_mm: float, zone: str) -> tuple:
    """(lower, upper) deviation in mm of e.g. 'H7' or 'g6' at a size up to 250 mm."""
    match = re.fullmatch(r"([A-Za-z]{1,2})(\d{1,2})", zone.strip())
    letter, grade = (match[1], int(match[2])) if match else ("", 0)
    if grade not in _IT or not 0 < size_mm <= 250:
        raise SolidWorksError(f"No limits for {zone} at {size_mm:g} mm: grades 5 to 11, up to 250 mm. Give plus_mm and minus_mm.")
    k = next(i for i, top in enumerate(_SIZES) if size_mm <= top)
    width, low = _IT[grade][k], letter.lower()
    if low == "js":
        return -width / 2000, width / 2000
    hole = letter.isupper()
    if low in _UPPER:
        near = _UPPER[low][k]
        limits = (-near, -near + width) if hole else (near - width, near)
    elif low in _LOWER and (low != "k" or grade <= 7) and (not hole or grade <= (7 if low == "p" else 8)):
        near = _LOWER[low][k]
        if hole:  # ES = -ei + (IT n - IT n-1), ISO 286-1, for tight fits of equal clearance either way round
            near = -near + (width - _IT[grade - 1][k] if k and grade > 5 else 0)
            limits = (near - width, near)
        else:
            limits = (near, near + width)
    else:
        raise SolidWorksError(f"No limits for {zone}: letters d e f g h js k m n p (capitals for holes). Give plus_mm and minus_mm.")
    return limits[0] / 1000, limits[1] / 1000


def stack(chain: list, low_mm: float | None = None, high_mm: float | None = None) -> dict:
    """Worst case and root-sum-square of a chain of {'name', 'nominal_mm', 'sign',
    'lower_mm', 'upper_mm', 'factor'}; limits are what the gap may be."""
    middle = nominal = worst = squares = 0.0
    for link in chain:
        k = link["sign"] * link["factor"]
        nominal += k * link["nominal_mm"]
        middle += k * (link["nominal_mm"] + (link["lower_mm"] + link["upper_mm"]) / 2)
        half = abs(k) * (link["upper_mm"] - link["lower_mm"]) / 2
        worst, squares = worst + half, squares + half * half
    root = math.sqrt(squares)
    out = {"nominal_mm": round(nominal, 4), "middle_mm": round(middle, 4),
           "worst_case_mm": [round(middle - worst, 4), round(middle + worst, 4)],
           "rss_mm": [round(middle - root, 4), round(middle + root, 4)],
           "contributions": [{"name": c["name"], "tolerance_mm": [round(c["lower_mm"], 4), round(c["upper_mm"], 4)],
                              "share_percent": round(100 * (c["factor"] * (c["upper_mm"] - c["lower_mm"]) / 2) ** 2 / squares, 1)
                              if squares else 0.0} for c in chain]}
    out["contributions"].sort(key=lambda c: -c["share_percent"])
    if low_mm is not None or high_mm is not None:
        low, high = -math.inf if low_mm is None else low_mm, math.inf if high_mm is None else high_mm
        out["worst_case_ok"] = low - 1e-9 <= middle - worst and middle + worst <= high + 1e-9
        out["rss_ok"] = low - 1e-9 <= middle - root and middle + root <= high + 1e-9
        if root:  # the tolerances taken as 3 sigma of normal, centred, independent processes
            sigma = root / 3
            below = 0.5 * math.erfc((middle - low) / sigma / math.sqrt(2)) if math.isfinite(low) else 0.0
            above = 0.5 * math.erfc((high - middle) / sigma / math.sqrt(2)) if math.isfinite(high) else 0.0
            out["outside_ppm"] = round((below + above) * 1e6, 1)
    return out


def _link(session, given: dict, number: int) -> dict:
    """One link of the chain, filled in from the model where it names a dimension."""
    unknown = set(given) - {"name", "nominal_mm", "dimension", "sign", "plus_mm", "minus_mm", "fit", "factor"}
    if unknown:
        raise SolidWorksError(f"Link {number}: unknown {sorted(unknown)}.")
    link = {"name": given.get("name") or given.get("dimension") or f"link {number}", "sign": given.get("sign", 1),
            "factor": float(given.get("factor", 1.0))}
    if link["sign"] not in (1, -1) or link["factor"] <= 0:
        raise SolidWorksError(f"Link {number}: sign is 1 (opens the gap) or -1 (closes it), factor above 0.")
    limits = None
    if given.get("dimension"):
        value, limits = _read(session, given["dimension"])
        link["nominal_mm"] = value
    elif given.get("nominal_mm") is None:
        raise SolidWorksError(f"Link {number} needs nominal_mm or dimension.")
    else:
        link["nominal_mm"] = float(given["nominal_mm"])
    if given.get("fit"):
        limits = fit_limits(link["nominal_mm"], given["fit"])
    elif "plus_mm" in given or "minus_mm" in given:
        plus = float(given.get("plus_mm", 0.0))
        limits = -float(given.get("minus_mm", plus)), plus
    if limits is None:
        raise SolidWorksError(f"Link {number} ('{link['name']}') has no tolerance: give fit, or plus_mm and minus_mm"
                              " (both as amounts, 0.02 and 0.01 for +0.02 -0.01).")
    if limits[0] > limits[1]:
        raise SolidWorksError(f"Link {number}: the lower limit lies above the upper one ({limits}).")
    return {**link, "lower_mm": limits[0], "upper_mm": limits[1]}


def _read(session, name: str) -> tuple:
    """(value in mm, (lower, upper) in mm or None) of a dimension of the current model."""
    dimension = binding.wrap(session._require_model().Parameter(name), session._mod.IDimension)
    if dimension is None:
        raise SolidWorksError(f"No dimension '{name}' (list_dimensions shows them).")
    if dimension.GetType() == 1:
        raise SolidWorksError(f"'{name}' is an angle: give the length it causes as nominal_mm with plus_mm and minus_mm.")
    value = m_to_mm(dimension.SystemValue)
    tolerance = binding.wrap(dimension.Tolerance, session._mod.IDimensionTolerance)
    kind = tolerance.Type
    if kind in (2, 3, 4):  # bilateral, limit, symmetric
        high = m_to_mm(tolerance.GetMaxValue())
        return value, (-high if kind == 4 else m_to_mm(tolerance.GetMinValue()), high)
    if kind in (7, 8, 9):  # a fit, with or without its limits shown
        zone = tolerance.GetHoleFitValue() or tolerance.GetShaftFitValue()
        return value, fit_limits(value, zone) if zone else None
    return value, None


def tolerance_stack(session, chain: list, min_mm: float | None = None, max_mm: float | None = None) -> dict:
    """Worst-case and statistical range of the gap a chain of toleranced dimensions leaves."""
    if not chain:
        raise SolidWorksError("Give the chain: the dimensions passed on the way round the gap.")
    if min_mm is not None and max_mm is not None and min_mm > max_mm:
        raise SolidWorksError("min_mm lies above max_mm.")
    links = [_link(session, dict(given), i + 1) for i, given in enumerate(chain)]
    return {"ok": True, **stack(links, min_mm, max_mm)}


TOOLS = (tolerance_stack,)
READ_ONLY = {"tolerance_stack"}
