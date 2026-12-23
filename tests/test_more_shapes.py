"""Integration tests for shape_tools, each against a hand calculation (need SolidWorks)."""

import math

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def volume(result):
    return result["mass_properties"]["volume_mm3"]


def test_draft_slopes_a_wall_either_way(part):
    part.add_box(40, 20, 10)
    wedge = 10 * 10 * math.tan(math.radians(3)) / 2 * 20
    assert volume(part.add_draft("-z", ["+x"], 3)) == pytest.approx(8000 - wedge, rel=1e-6)
    assert volume(part.add_draft("-z", ["-x"], 3, add_material=True)) == pytest.approx(8000, rel=1e-6)


def test_dome_on_a_disc(part):
    part.add_disc(40, 10)
    solid = math.pi * 400 * 10
    cap = math.pi * 5 * (3 * 400 + 25) / 6
    assert volume(part.add_dome("+z", 5)) == pytest.approx(solid + cap, rel=1e-3)
    assert volume(part.add_dome("-z", 5, concave=True)) == pytest.approx(solid, rel=1e-3)


def test_a_turned_groove(part):
    part.add_cylinder(40, 30)
    before = volume(part.get_mass_properties())
    groove = part.cut_revolved_profile([[18, 10], [21, 10], [21, 13], [18, 13]])
    assert before - volume(groove) == pytest.approx(math.pi * (400 - 324) * 3, rel=1e-6)
    with pytest.raises(SolidWorksError, match="cut"):
        part.cut_revolved_profile([[30, 10], [31, 10], [31, 13], [30, 13]])


def test_a_spring(part):
    helix = part.add_helix("top", 20, 5, 4)
    length = 4 * math.hypot(math.pi * 20, 5)
    assert helix["length_mm"] == pytest.approx(length, abs=1e-3) and helix["height_mm"] == 20
    assert math.hypot(helix["start_mm"][0], helix["start_mm"][2]) == pytest.approx(10, abs=1e-3)
    assert volume(part.sweep_along("Helix", diameter_mm=2)) == pytest.approx(math.pi * length, rel=2e-3)


def test_a_sweep_can_cut(part):
    part.add_cylinder(20, 30)
    before = volume(part.get_mass_properties())
    part.add_helix("top", 20, 6, 2)
    assert volume(part.sweep_along("Helix", diameter_mm=2, cut=True)) < before - 50


def test_scale_and_move_bodies(part):
    part.add_box(10, 10, 10)
    assert volume(part.scale_bodies([2, 1, 1])) == pytest.approx(2000)
    moved = part.move_bodies(translate_mm=[0, 50, 0], copies=2)
    assert volume(moved) == pytest.approx(6000) and len(moved["bodies"]) == 3
    assert part.get_bounding_box()["bounding_box_mm"]["max_mm"][1] == pytest.approx(110)
    names = [b["name"] for b in moved["bodies"]]
    assert len(part.delete_bodies(names[:1], keep=True)["bodies"]) == 1


@pytest.mark.parametrize("axis,size", [(0, [10, 30, 20]), (1, [30, 20, 10]), (2, [20, 10, 30])])
def test_bodies_turn_about_the_axis_asked_for(part, axis, size):
    part.add_box(10, 20, 30)
    turn = [0, 0, 0]
    turn[axis] = 90
    part.move_bodies(rotate_deg=turn)
    assert part.get_bounding_box()["bounding_box_mm"]["size_mm"] == pytest.approx(size, abs=1e-3)


def test_a_hole_is_removed_by_its_face(part):
    part.add_box(40, 20, 10)
    part.add_hole(6, 20, 10)
    hole = next(f for f in part.list_faces()["faces"] if "cylinder" in f)
    assert volume(part.delete_faces([f"#{hole['index']}"])) == pytest.approx(8000)


def test_a_body_saved_as_a_part(part, tmp_path):
    part.add_box(10, 10, 10)
    part.move_bodies(translate_mm=[30, 0, 0], copies=1)
    part.save_part(str(tmp_path / "two.sldprt"))
    saved = part.save_body(part.list_bodies()["bodies"][0]["name"], str(tmp_path / "one.sldprt"))
    assert saved["bytes"] > 1000
    assert [d["title"].lower() for d in part.list_documents()["documents"] if d["current"]] == ["two.sldprt"]


def test_cosmetic_thread_marks_a_hole(part):
    part.add_box(40, 20, 10)
    part.add_hole(5, 20, 10)
    before = volume(part.get_mass_properties())
    edge = next(e["index"] for e in part.list_edges()["edges"] if e["type"] == "circle")
    thread = part.add_cosmetic_thread(edge, "M6x1", 8)
    assert thread["thread"] == "internal" and thread["edge_diameter_mm"] == pytest.approx(5)
    assert volume(part.get_mass_properties()) == pytest.approx(before)


def test_coordinate_system_at_a_corner(part):
    part.add_box(40, 20, 10)
    edges = part.list_edges()["edges"]
    along = {a: next(e["index"] for e in edges if e["axis"] == a and all(p[2] == 10 for p in e["ends_mm"]))
             for a in ("x", "y")}
    frame = part.add_coordinate_system([40, 20, 10], along["x"], along["y"], name="Tool")
    assert frame["feature"] == "Tool" and frame["origin_mm"] == pytest.approx([40, 20, 10])
    assert abs(frame["x_axis"][0]) == pytest.approx(1) and abs(frame["y_axis"][1]) == pytest.approx(1)
    with pytest.raises(SolidWorksError, match="No corner"):
        part.add_coordinate_system([1, 1, 1])


def test_section_properties_of_a_face(part):
    part.add_box(40, 20, 10)
    section = part.section_properties(["+z"])
    assert section["area_mm2"] == pytest.approx(800)
    assert section["centroid_mm"] == pytest.approx([20, 10, 10])
    assert section["second_moments_mm4"] == pytest.approx({"x": 40 * 20 ** 3 / 12, "y": 20 * 40 ** 3 / 12, "z": 400000 / 3})
    assert section["principal_mm4"] == pytest.approx([80000 / 3, 320000 / 3])
    side = part.section_properties(["+x"])  # 20 along y, 10 along z: the axes stay the part's
    assert side["second_moments_mm4"] == pytest.approx({"x": 25000 / 3, "y": 5000 / 3, "z": 20000 / 3})
    assert side["polar_mm4"] == pytest.approx(25000 / 3)


def test_checks(part):
    part.add_box(40, 20, 10)
    assert part.check_geometry()["sound"]
    draft = part.analyze_draft("+z")
    assert len(draft["needs_draft"]) == 4
    part.add_draft("-z", ["+x"], 3)
    assert len(part.analyze_draft("+z")["needs_draft"]) == 3
