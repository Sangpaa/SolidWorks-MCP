"""Unit tests of taking assemblies apart on hand-made meshes (no SolidWorks)."""

import math

import pytest

from solidworks_mcp.columns import Columns, frame_along

try:
    from solidworks_mcp.assembly_order import Parts, _strong_groups, take_apart
except ImportError:
    pytest.skip("needs pywin32", allow_module_level=True)

WAYS = [(0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)]


def quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def prism(outline, z0, z1, hole=None):
    """A prism over a convex anticlockwise outline, with a hole of as many corners."""
    out, n = [], len(outline)
    inner = hole or [(sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n)] * n
    for i in range(n):
        a, b, c, d = outline[i], outline[(i + 1) % n], inner[(i + 1) % n], inner[i]
        out += quad((*a, z0), (*b, z0), (*b, z1), (*a, z1))
        if hole:
            out += quad((*c, z0), (*d, z0), (*d, z1), (*c, z1))
        out += quad((*a, z1), (*b, z1), (*c, z1), (*d, z1)) + quad((*b, z0), (*a, z0), (*d, z0), (*c, z0))
    return [t for t in out if len(set(t)) == 3]


def ring(radius, n=48):
    return [(radius * math.cos(2 * math.pi * i / n), radius * math.sin(2 * math.pi * i / n)) for i in range(n)]


def box(x0, y0, z0, x1, y1, z1):
    return prism([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], z0, z1)


def order(found):
    return [s["remove"] for s in found["steps"]]


def test_columns_give_the_material_along_a_line():
    tube = Columns(prism(ring(10), 0, 30, ring(6)), frame_along((0, 0, 1)))
    assert tube.at(0.1, 0.2) == []
    assert tube.at(8.03, 0.31) == [pytest.approx((0, 30))]
    across = Columns(prism(ring(10), 0, 30, ring(6)), frame_along((1, 0, 0)))
    spans = across.at(*[sum(c * a for c, a in zip((0, 0.13, 15.2), axis)) for axis in across.axes[:2]])
    assert len(spans) == 2 and spans[0][0] == pytest.approx(-10, abs=0.05) and spans[1][0] == pytest.approx(6, abs=0.05)


def test_a_pin_leaves_a_blind_hole_upwards_only():
    parts = Parts({"plate": prism(ring(20), 0, 20, ring(5)) + [], "floor": box(-20, -20, -5, 20, 20, 0),
                   "pin": prism(ring(5), 0, 30)})
    assert parts.gap("pin", "plate", (0, 0, 1)) is None and parts.gap("pin", "plate", (0, 0, -1)) is None
    assert parts.gap("pin", "floor", (0, 0, -1)) == pytest.approx(0)
    assert parts.gap("floor", "pin", (0.0, 0.0, 1.0)) == pytest.approx(0)  # the same answer seen from the other part
    assert parts.gap("pin", "plate", (1.0, 0.0, 0.0)) == pytest.approx(0, abs=0.1)
    assert parts.overlaps == {}


def test_a_narrow_shoulder_is_found():
    """A 0.6 mm lip on a 100 mm bore, far narrower than the sampling grid."""
    housing = prism(ring(60, 96), 0, 30, ring(50, 96)) + prism(ring(60, 96), 30, 33, ring(49.4, 96))
    parts = Parts({"housing": housing, "bearing": prism(ring(50, 96), 10, 29.5, ring(40, 96))})
    assert parts.gap("bearing", "housing", (0.0, 0.0, 1.0)) == pytest.approx(0.5)
    assert parts.gap("bearing", "housing", (0.0, 0.0, -1.0)) is None


def test_the_cover_comes_off_after_its_screws():
    meshes = {"case": box(-30, -30, 0, 30, 30, 20), "cover": prism(ring(25), 20, 25, ring(3))}
    meshes["screw"] = prism(ring(3), 10, 25) + prism(ring(6), 25, 31)
    found = take_apart(Parts(meshes), WAYS)
    assert not found["stuck"] and order(found)[0] == ["screw"]
    parts = Parts(meshes)
    take_apart(parts, WAYS)
    assert parts.overlaps == {("case", "screw"): pytest.approx(10)}  # the thread, and no obstacle


def test_a_part_in_a_closed_box_is_stuck():
    shell = [t for spec in ((-20, -20, 0, 20, 20, 2), (-20, -20, 28, 20, 20, 30), (-20, -20, 2, -18, 20, 28),
                            (18, -20, 2, 20, 20, 28), (-18, -20, 2, 18, -18, 28), (-18, 18, 2, 18, 20, 28)) for t in box(*spec)]
    found = take_apart(Parts({"shell": shell, "ball": box(-5, -5, 5, 5, 5, 15)}), WAYS)
    assert found["steps"] == [] and sorted(found["stuck"][0]["parts"]) == ["ball", "shell"]
    assert found["stuck"][0]["held_by"]["ball"]["+z"] == ["shell"]


def test_parts_that_only_leave_together_are_a_group():
    """Two hooks holding each other in x and z, that slide apart in y only as
    long as nothing stands beside them; in a slot they leave upwards together."""
    slot = box(-30, -12, -5, 30, 12, 0) + box(-30, -12, 0, 30, -10, 20) + box(-30, 10, 0, 30, 12, 20)
    left = box(-20, -10, 0, 0, 10, 5) + box(-5, -10, 5, 0, 10, 10) + box(-5, -10, 10, 5, 10, 15)
    right = box(0.0, -10, 0, 20, 10, 5) + box(1, -10, 5, 20, 10, 9.5) + box(6, -10, 9.5, 20, 10, 20) + box(-5, -10, 15.5, 6, 10, 20)
    found = take_apart(Parts({"slot": slot, "left": left, "right": right}), WAYS)
    assert not found["stuck"] and len(found["steps"]) == 2


def test_a_screw_needs_room_for_itself_and_the_key_only():
    meshes = {"base": box(-20, -20, 0, 20, 20, 10), "screw": prism(ring(3), 2, 10) + prism(ring(5), 10, 14),
              "roof": box(-20, -20, 60, 20, 20, 70)}
    assert Parts(meshes).gap("screw", "roof", (0.0, 0.0, 1.0)) == pytest.approx(46)
    assert Parts(meshes, travel_mm={"screw": 12 + 20}).gap("screw", "roof", (0.0, 0.0, 1.0)) is None
    assert Parts(meshes, travel_mm={"screw": 12 + 60}).gap("screw", "roof", (0.0, 0.0, 1.0)) == pytest.approx(46)


def test_a_snap_ring_is_opened_and_then_the_pin_comes_out():
    pin = prism(ring(6), 0, 20) + prism(ring(5), 20, 21) + prism(ring(6), 21, 23)
    meshes = {"block": prism(ring(20), 0, 19.8, ring(6)) + prism(ring(20), -5, -0.1), "pin": pin, "STW-12-1": prism(ring(8), 20, 21, ring(5))}
    assert take_apart(Parts(meshes), WAYS)["stuck"]
    parts = Parts(meshes, rings={"STW-12-1": (0.0, 0.0, 1.0)})
    assert parts.gap("pin", "STW-12-1", (0.0, 0.0, 1.0)) is not None  # still holds the pin
    assert order(take_apart(parts, WAYS))[0] == ["STW-12-1"]


def test_strong_groups():
    groups = _strong_groups({"a": ["b"], "b": ["c"], "c": ["a"], "d": ["a"], "e": []})
    assert sorted(map(sorted, groups)) == [["a", "b", "c"], ["d"], ["e"]]
