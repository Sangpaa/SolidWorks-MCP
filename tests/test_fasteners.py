"""Bolted joints: the sums (no SolidWorks), and a bolted pair of plates in it."""

import pytest

try:
    from conftest import _close_documents
    from solidworks_mcp.errors import SolidWorksError
    from solidworks_mcp.fasteners import judge, preload, shape_of, stress_area, thread_of
except ImportError:
    pytest.skip("needs pywin32", allow_module_level=True)

UP = (0.0, 0.0, 1.0)


def hole(part, diameter, low, high, offset=0.0, open_below=True, is_first=False):
    return {"part": part, "diameter_mm": diameter, "low": low, "high": high, "offset_mm": offset, "tilt_deg": 0.0,
            "open_below": open_below, "is_first": is_first}


def test_threads_and_their_stress_areas():
    assert thread_of(6.0) == (6, 1.0) and thread_of(5.8) == (6, 1.0) and thread_of(7.0) is None
    # drawn at its tap drill: the name decides, without one the drill
    assert thread_of(5.0, "SHCS_M6x20-3") == (6, 1.0) and thread_of(5.0, "Bolt") == (5, 0.8)
    assert thread_of(6.8, "Bolt") == (8, 1.25) and thread_of(5.0, "SHCS_M10x25") == (5, 0.8)
    assert stress_area(6, 1.0) == pytest.approx(20.1, abs=0.05) and stress_area(10, 1.5) == pytest.approx(58.0, abs=0.05)
    assert preload(6, 1.0, 12.0, 0.2, 0.6, 1100) == pytest.approx(10000)
    assert preload(6, 1.0, None, 0.2, 0.6, 1100) == pytest.approx(0.6 * 1100 * 20.12, rel=1e-3)


def test_the_shape_of_a_cap_screw_either_way_up():
    screw = shape_of([((0, 0, 0), UP, 3.0, 0.0, 20.0), ((0, 0, 5), (0.0, 0.0, -1.0), 5.0, -21.0, -15.0)])
    assert screw["axis"] == UP and (screw["shank_mm"], screw["head_mm"]) == (6, 10)
    assert (screw["tip"], screw["under_head"]) == (0, 20)
    turned = shape_of([((0, 0, 0), UP, 3.0, 0.0, 20.0), ((0, 0, 0), UP, 5.0, -6.0, 0.0)])
    assert turned["axis"] == (0, 0, -1) and (turned["tip"], turned["under_head"]) == (-20, 0)


def test_judging_an_m6_by_hand():
    screw = {"point": (0, 0, 0), "axis": UP, "shank_mm": 6.0, "head_mm": 10.0, "under_head": 20.0, "tip": 0.0, "thread": (6, 1.0)}
    row = judge(screw, [hole("cover", 6.6, 10, 20, is_first=True), hole("base", 5.0, -3, 10, open_below=False),
                        hole("cover", 11, 20, 30, is_first=True)])
    assert row["engagement_mm"] == 10 and row["engagement_per_d"] == 1.67 and row["room_below_tip_mm"] == 3
    assert row["passes_through"] == ["cover"] and row["seat"]["area_mm2"] == pytest.approx(44.33, abs=0.01)
    assert not row["hits_hole"] and not row["out_of_line"]
    off = judge(screw, [hole("cover", 6.6, 10, 20, offset=0.5, is_first=True), hole("base", 5.0, -3, 10, offset=0.1)])
    assert off["hits_hole"] == [{"part": "cover", "by_mm": 0.2}] and off["out_of_line"][0]["part"] == "base"
    assert "room_below_tip_mm" not in off


@pytest.fixture
def bolted(sw, tmp_path):
    """A 60 x 40 x 10 cover on a 60 x 40 x 20 base with two M6 x 20: one good, one over a hole 9 mm deep."""
    sw.new_part()
    sw.add_box(60, 40, 20)
    sw.add_hole_on_face(5, "+z", 15, 20, 20, depth_mm=14)
    sw.add_hole_on_face(5, "+z", 45, 20, 20, depth_mm=9)
    base = sw.save_part(str(tmp_path / "base.sldprt"))["path"]
    sw.close_part()
    sw.new_part()
    sw.add_box(60, 40, 10)
    sw.add_hole(6.6, 15, 20)
    sw.add_hole(6.6, 45, 20)
    cover = sw.save_part(str(tmp_path / "cover.sldprt"))["path"]
    sw.close_part()
    sw.new_part()
    sw.add_disc(6, 20)
    sw.add_boss_on_face(10, "+z", 0, 0, 20, 6)
    screw = sw.save_part(str(tmp_path / "shcs_m6x20.sldprt"))["path"]
    sw.close_part()
    sw.new_assembly()
    sw.insert_component(base)
    sw.insert_component(cover, 0, 0, 20)
    sw.insert_component(screw, 15, 20, 10)
    sw.insert_component(screw, 45, 20, 10)
    yield sw
    _close_documents(sw, (base, cover, screw))


@pytest.mark.solidworks
def test_a_bolted_cover(bolted):
    found = bolted.check_fasteners(min_engagement=1.5, seat_limit_mpa=200, torques_nm={"M6": 6})
    assert found["screws"] == 2 and found["not_understood"] == []
    rows = {g["names"][0]: g for g in found["groups"]}
    good, short = rows["shcs_m6x20-1"], rows["shcs_m6x20-2"]
    assert good["engagement_mm"] == pytest.approx(10) and good["room_below_tip_mm"] == pytest.approx(4)
    assert short["room_below_tip_mm"] == pytest.approx(-1) and any("bottom" in p for p in short["problems"])
    assert good["preload_n"] == 5000 and good["seat"]["pressure_mpa"] == pytest.approx(5000 / 44.33, abs=0.1)
    assert good["problems"] == []


@pytest.mark.solidworks
def test_the_bolted_cover_comes_apart(bolted):
    found = bolted.check_assembly_order(tool_mm=30)
    assert found["can_be_taken_apart"] and found["screws"] == 2
    first = [s["remove"][0] for s in found["take_apart"][:2]]
    assert sorted(first) == ["shcs_m6x20-1", "shcs_m6x20-2"] and {s["direction"] for s in found["take_apart"][:2]} == {"+z"}
    assert all(o["depth_mm"] == pytest.approx(10, abs=1.1) for o in found["overlapping"])
    with pytest.raises(SolidWorksError, match="No component"):
        bolted.check_assembly_order(components=["nothing"])
