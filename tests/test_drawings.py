"""Integration tests for working drawings (need SolidWorks). The plate is 60 x 40 x 10 with a dia 8 hole at (15, 20)."""

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


@pytest.fixture()
def drawing(part, tmp_path):
    """A drawing of the plate as the current document."""
    part.add_box(60, 40, 10)
    part.add_hole(8, 15, 20)
    part.save_part(str(tmp_path / "plate.sldprt"))
    part.sheet = part.new_drawing()
    yield part
    part.close_part()
    part.activate_document("plate.SLDPRT")


def named(session):
    front, top, side, iso = (v["name"] for v in session.sheet["views"])
    return front, top, side, iso


def middle(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


@pytest.mark.parametrize("projection", ["first", "third"])
def test_views_stand_where_the_projection_puts_them(part, tmp_path, projection):
    part.add_box(60, 40, 10)
    part.save_part(str(tmp_path / "plate.sldprt"))
    made = part.new_drawing(projection=projection)
    front, top, side, _ = (middle(v["outline_mm"]) for v in made["views"])
    assert made["scale"] == "1:1", made
    assert front[0] == pytest.approx(top[0], abs=0.1) and front[1] == pytest.approx(side[1], abs=0.1)
    assert (top[1] < front[1]) == (projection == "first") and side[0] > front[0]
    read = part.read_drawing()
    assert read["problems"] == [] and read["projection"] == projection and read["sheet_mm"] == pytest.approx([420, 297])
    part.close_part()
    part.activate_document("plate.SLDPRT")


def test_dimensions_with_tolerances(drawing):
    front = named(drawing)[0]
    imported = drawing.import_model_dimensions()
    assert {d["value"] for d in imported["dimensions"]} >= {60, 40, 10, 8, 15, 20}
    box = drawing.sheet["views"][0]["outline_mm"]
    width = drawing.add_drawing_dimension(front, [[30, 40, 10]], [middle(box)[0], box[3] + 30])
    assert width["value"] == pytest.approx(60)
    hole = drawing.add_drawing_dimension(front, [[19, 20, 10]], [box[0] - 10, box[3] + 10], "diameter")
    assert hole["value"] == pytest.approx(8)
    gap = drawing.add_drawing_dimension(front, [[0, 5, 10], [60, 5, 10]], [middle(box)[0], box[1] - 15], "horizontal")
    assert gap["value"] == pytest.approx(60)
    assert drawing.set_dimension_tolerance(hole["name"], "fit", hole_fit="H7")["hole_fit"] == "H7"
    drawing.set_dimension_tolerance(width["name"], "bilateral", 0.1, -0.05)
    with pytest.raises(SolidWorksError, match="No dimension"):
        drawing.set_dimension_tolerance("D99@Nothing", "basic")
    with pytest.raises(SolidWorksError, match="no edge"):
        drawing.add_drawing_dimension(front, [[30, 30, 10]], [10, 10])


def test_a_part_dimension_carries_its_tolerance(part):
    width = part.add_box(60, 40, 10)["dimensions"]["width"]
    part.set_dimension_tolerance(width, "symmetric", 0.05)
    assert part.set_dimension_tolerance(width, "none")["value"] == 60


def test_section_and_detail(drawing, tmp_path):
    front = named(drawing)[0]
    section = drawing.add_section_view(front, [[15, -5, 10], [15, 45, 10]], [340, 100])
    assert section["label"] == "A" and section["view"]["type"] == "section"
    box = section["view"]["outline_mm"]
    assert box[3] - box[1] == pytest.approx(40 + 12, abs=1)
    detail = drawing.add_detail_view(front, [15, 20, 10], 6, [340, 60], "4:1")
    assert detail["label"] == "B" and detail["view"]["scale"] == pytest.approx(4)
    # exported whole: an Asian label made SolidWorks 2021 drop the views and the border
    clean = drawing.save_drawing(str(tmp_path / "views.pdf"))
    assert clean["bytes"] > 25000 and "warning" not in clean, clean
    drawing.add_drawing_note(chr(0xD55C) + chr(0xAE00), [30, 30])
    assert "warning" in drawing.save_drawing(str(tmp_path / "noted.pdf"))
    back = drawing.add_drawing_view("back", [100, 60], scale="1:1")
    assert back["view"]["scale"] == 1


def test_annotations(drawing):
    front = named(drawing)[0]
    box = drawing.sheet["views"][0]["outline_mm"]
    assert drawing.add_datum("a", front, [30, 0, 10], [middle(box)[0], box[1] - 12])["datum"] == "A"
    frame = drawing.add_geometric_tolerance("position", 0.1, front, [19, 20, 10], [box[2] + 15, box[3] + 10], ["A"], True)
    assert frame["datums"] == ["A"]
    drawing.add_geometric_tolerance("flatness", 0.05, front, [60, 30, 10], [box[2] + 15, box[3] - 5])
    with pytest.raises(SolidWorksError, match="needs a datum"):
        drawing.add_geometric_tolerance("parallelism", 0.1, front, [60, 30, 10], [10, 10])
    drawing.add_surface_finish("Ra 1.6", front, [0, 30, 10], [box[0] - 15, box[3] - 10])
    drawing.add_drawing_note("BREAK EDGES 0.3", [40, 60])
    drawing.add_drawing_note("DEBURR", [box[0] - 10, box[3] + 12], front, [30, 40, 10])
    assert drawing.add_center_marks(front)["marks"][front] == 1
    assert "BREAK EDGES 0.3" in drawing.read_drawing()["notes"]


def test_sheets_and_files(drawing, tmp_path):
    first = drawing.read_drawing()["sheet"]
    drawing.add_drawing_sheet("Details", "A4", "1:2")
    assert drawing.read_drawing()["sheet_mm"] == pytest.approx([297, 210])
    assert drawing.activate_sheet(first)["sheets"] == [first, "Details"]
    for name in ("plate.pdf", "plate.png", "plate.dxf", "plate.slddrw"):
        assert drawing.save_drawing(str(tmp_path / name))["bytes"] > 1000
    drawing.close_part()
    assert drawing.open_drawing(str(tmp_path / "plate.slddrw"))["sheets"] == [first, "Details"]


def test_a_parts_list_with_balloons(assembly, blocks, tmp_path):
    assembly.insert_component(blocks["block_a"])
    assembly.insert_component(blocks["block_b"], x_mm=100)
    assembly.insert_component(blocks["block_b"], x_mm=150)
    assembly.save_assembly(str(tmp_path / "trio.sldasm"))
    made = assembly.new_drawing()
    parts = assembly.add_parts_list(made["views"][3]["name"], [30, 60])
    assert len(parts["rows"]) == 3 and sorted(parts["balloons"]) == ["1", "2"], parts
    assert [r[-1] for r in parts["rows"] if "block_b" in r] == ["2"]
    assert assembly.save_drawing(str(tmp_path / "trio.pdf"))["bytes"] > 25000, "is part of the sheet missing?"
    assembly.close_part()
    assembly.activate_document("trio.SLDASM")


def test_drawing_tools_need_a_drawing(part):
    part.add_box(10, 10, 10)
    with pytest.raises(SolidWorksError, match="is no drawing"):
        part.read_drawing()
    with pytest.raises(SolidWorksError, match="Save the model first"):
        part.new_drawing()
