"""Unit tests for reading DXF outlines (no SolidWorks)."""

import math

import pytest

from solidworks_mcp.dxf import read_dxf
from solidworks_mcp.errors import SolidWorksError


def dxf(*entities, unit=None):
    header = ("0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", str(unit), "0", "ENDSEC") if unit is not None else ()
    body = [str(v) for entity in entities for v in entity]
    return "\n".join([*header, "0", "SECTION", "2", "ENTITIES", *body, "0", "ENDSEC", "0", "EOF", ""])


LINE = (0, "LINE", 8, "CUT", 10, 0, 20, 0, 11, 1, 21, 2)


def test_lines_circles_and_units():
    found, skipped = read_dxf(dxf(LINE, (0, "CIRCLE", 8, "0", 10, 1, 20, 1, 40, 0.5), unit=1))
    assert found[0]["end"] == pytest.approx((25.4, 50.8)) and found[1]["radius"] == pytest.approx(12.7)
    assert skipped == {}


def test_an_arc_runs_from_its_start_angle():
    (arc,), _ = read_dxf(dxf((0, "ARC", 8, "0", 10, 0, 20, 0, 40, 5, 50, 0, 51, 90)))
    assert arc["start"] == pytest.approx((5, 0)) and arc["end"] == pytest.approx((0, 5))


def test_a_polyline_with_a_half_round_end():
    slot = (0, "LWPOLYLINE", 8, "0", 90, 4, 70, 1, 10, 0, 20, 0, 10, 10, 20, 0, 42, 1, 10, 10, 20, 4, 10, 0, 20, 4)
    found, _ = read_dxf(dxf(slot))
    assert len(found) == 4
    assert found[1]["radius"] == pytest.approx(2) and found[1]["center"] == pytest.approx((10, 2))
    assert found[1]["start"] == pytest.approx((10, 0))


@pytest.mark.parametrize("bulge", [0.2, 1.7, -0.6])
def test_a_bulge_keeps_its_ends_on_the_circle(bulge):
    found, _ = read_dxf(dxf((0, "LWPOLYLINE", 8, "0", 90, 2, 70, 0, 10, 1, 20, 2, 42, bulge, 10, 6, 20, 5)))
    arc = found[0]
    for end in (arc["start"], arc["end"]):
        assert math.dist(end, arc["center"]) == pytest.approx(arc["radius"])
    angle = [math.atan2(p[1] - arc["center"][1], p[0] - arc["center"][0]) for p in (arc["start"], arc["end"])]
    assert (angle[1] - angle[0]) % (2 * math.pi) == pytest.approx(4 * math.atan(abs(bulge)))


def test_old_polylines_layers_and_what_is_left_out():
    old = ((0, "POLYLINE", 8, "CUT", 70, 1), *((0, "VERTEX", 8, "CUT", 10, x, 20, y) for x, y in ((0, 0), (4, 0), (0, 3))),
           (0, "SEQEND"))
    found, skipped = read_dxf(dxf(*old, LINE, (0, "TEXT", 8, "CUT", 1, "hello"), (0, "LINE", 8, "NOTES", 10, 0, 20, 0, 11, 9, 21, 9)),
                              ["CUT"])
    assert len(found) == 4 and skipped == {"TEXT": 1}


def test_a_binary_or_strange_file_is_refused():
    with pytest.raises(SolidWorksError, match="ASCII"):
        read_dxf("AutoCAD Binary DXF\nx\n")
    with pytest.raises(SolidWorksError, match="INSUNITS"):
        read_dxf(dxf(LINE, unit=20))
