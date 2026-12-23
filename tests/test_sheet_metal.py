"""Integration tests for sheet metal, against bend-allowance hand calculations (need SolidWorks)."""

import math
import re

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def volume(result):
    return result["mass_properties"]["volume_mm3"]


def flat_volume(part):
    part.flatten_sheet()
    try:
        return volume(part.get_mass_properties())
    finally:
        part.flatten_sheet(False)


def test_a_flat_plate(part):
    plate = part.add_base_flange([[0, 0], [60, 0], [60, 40], [0, 40]], 2)
    assert volume(plate) == pytest.approx(60 * 40 * 2)
    assert plate["fully_defined"]


def test_a_bent_line_unfolds_to_its_developed_length(part):
    """An L of 50 and 30 mm along the drawn side, 2 mm thick, inside radius 3, K 0.5."""
    part.add_base_flange([[0, 0], [50, 0], [50, 30]], 2, bend_radius_mm=3, width_mm=20)
    flat = part.flatten_sheet()
    sizes = sorted(flat["bounding_box_mm"]["size_mm"])
    part.flatten_sheet(False)
    assert sizes[0] == pytest.approx(2, abs=1e-3) and sizes[1] == pytest.approx(20, abs=1e-3)
    bend = math.pi / 2 * (3 + 0.5 * 2)
    outside, inside = 80 - 2 * 5 + bend, 80 - 2 * 3 + bend
    assert min(abs(sizes[2] - outside), abs(sizes[2] - inside)) < 1e-2, f"{sizes[2]} is neither {outside} nor {inside}"


def test_an_edge_flange_and_its_dxf(part, tmp_path):
    part.add_base_flange([[0, 0], [60, 0], [60, 40], [0, 40]], 2, bend_radius_mm=2)
    edge = next(e["index"] for e in part.list_edges()["edges"]
                if e["axis"] == "y" and all(abs(p[0] - 60) < 1e-6 for p in e["ends_mm"]))
    flange = part.add_edge_flange(edge, 15)
    size = sorted(part.get_bounding_box()["bounding_box_mm"]["size_mm"])
    assert size[0] == pytest.approx(17, abs=0.01) and volume(flange) > 4800 + 40 * 2 * 10
    with pytest.raises(SolidWorksError, match="Save the part first"):
        part.export_flat_pattern(str(tmp_path / "flat.dxf"))
    part.save_part(str(tmp_path / "flange.sldprt"))
    part.export_flat_pattern(str(tmp_path / "flat.dxf"))
    text = (tmp_path / "flat.dxf").read_text(errors="replace")
    assert len(re.findall(r"^\s*LINE\s*$|^\s*LWPOLYLINE\s*$", text, re.M)) >= 4


def test_sheet_tools_refuse_a_solid(part):
    part.add_box(40, 20, 10)
    with pytest.raises(SolidWorksError, match="no sheet metal"):
        part.add_edge_flange(0, 10)


def test_a_bend_on_a_drawn_line(part):
    part.add_base_flange([[0, 0], [60, 0], [60, 40], [0, 40]], 2, bend_radius_mm=2)
    part.add_sketch("front", [30, 0], [{"line": [30, 40]}], name="BendLine")
    part.add_sketched_bend("BendLine")
    assert min(part.get_bounding_box()["bounding_box_mm"]["size_mm"]) > 25
