"""Unit tests of the milling checks on hand-made meshes (no SolidWorks)."""

import pytest

try:
    from solidworks_mcp.machining import _SIDES, choose_sides, plan, sharp_corners
except ImportError:
    pytest.skip("needs pywin32", allow_module_level=True)

UP, DOWN = _SIDES[0], _SIDES[1]


def rect(a, b, c, d, normal):
    return [(a, b, c, normal), (a, c, d, normal)]


def pocketed(width, depth):
    """A 60 x 40 x 30 block with a 40 x width pocket, `depth` deep, square corners."""
    x0, x1, y0, y1, z = -20, 20, -width / 2, width / 2, 30 - depth
    X, Y, Z = 30, 20, 30
    faces = {
        "bottom": rect((-X, -Y, 0), (-X, Y, 0), (X, Y, 0), (X, -Y, 0), (0, 0, -1.0)),
        "+x": rect((X, -Y, 0), (X, Y, 0), (X, Y, Z), (X, -Y, Z), (1.0, 0, 0)),
        "-x": rect((-X, -Y, 0), (-X, -Y, Z), (-X, Y, Z), (-X, Y, 0), (-1.0, 0, 0)),
        "+y": rect((-X, Y, 0), (-X, Y, Z), (X, Y, Z), (X, Y, 0), (0, 1.0, 0)),
        "-y": rect((-X, -Y, 0), (X, -Y, 0), (X, -Y, Z), (-X, -Y, Z), (0, -1.0, 0)),
        "floor": rect((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z), (0, 0, 1.0)),
        "wall+x": rect((x1, y0, z), (x1, y0, Z), (x1, y1, Z), (x1, y1, z), (-1.0, 0, 0)),
        "wall-x": rect((x0, y0, z), (x0, y1, z), (x0, y1, Z), (x0, y0, Z), (1.0, 0, 0)),
        "wall+y": rect((x0, y1, z), (x1, y1, z), (x1, y1, Z), (x0, y1, Z), (0, -1.0, 0)),
        "wall-y": rect((x0, y0, z), (x0, y0, Z), (x1, y0, Z), (x1, y0, z), (0, 1.0, 0)),
        "top": [t for quad in (((-X, -Y), (X, -Y), (x1, y0), (x0, y0)), ((X, -Y), (X, Y), (x1, y1), (x1, y0)),
                               ((X, Y), (-X, Y), (x0, y1), (x1, y1)), ((-X, Y), (-X, -Y), (x0, y0), (x0, y1)))
                for t in rect(*((*p, Z) for p in quad), (0, 0, 1.0))]}
    return faces


def test_a_pocket_takes_the_tool_that_fits_it():
    reached = plan(pocketed(12.5, 20), _SIDES)
    assert set(reached["floor"]) == {UP} and set(reached["wall+y"]) == {UP}
    assert reached["wall+y"][UP]["tool_mm"] == 12 and reached["wall+y"][UP]["reach_mm"] == pytest.approx(20)
    assert reached["floor"][UP]["tool_mm"] == 12 and reached["floor"][UP]["reach_mm"] == pytest.approx(20)
    assert DOWN in reached["bottom"] and UP not in reached["bottom"] and reached["+x"][UP]["tool_mm"] == 20
    assert plan(pocketed(3.5, 20), _SIDES)["wall+y"][UP]["tool_mm"] == 3


def test_two_set_ups_do_a_pocketed_block():
    faces = pocketed(20, 10)
    assert choose_sides(plan(faces, _SIDES), dict.fromkeys(faces, 1.0), 5,
                        {name: tris[0][3] for name, tris in faces.items()}) == [UP, DOWN]


def test_the_corners_of_a_pocket_keep_a_radius():
    faces = pocketed(20, 10)
    flat = {name: tris[0][3] for name, tris in faces.items()}
    corners = sharp_corners(faces, plan(faces, _SIDES), flat)
    assert sorted(c["length_mm"] for c in corners) == [10, 10, 10, 10]  # upright ones; along the floor the mill is sharp
    assert all("floor" not in c["faces"] for c in corners)


def test_an_undercut_is_not_reached():
    """A slot with a roof over it, closed all round."""
    faces = pocketed(20, 20)
    lid = {"lid": rect((-20, -10, 25), (20, -10, 25), (20, 10, 25), (-20, 10, 25), (0, 0, 1.0)),
           "ceiling": rect((-20, -10, 22), (-20, 10, 22), (20, 10, 22), (20, -10, 22), (0, 0, -1.0))}
    reached = plan({**faces, **lid}, _SIDES)
    assert reached["floor"] == {} and reached["ceiling"] == {} and UP in reached["lid"]


def test_a_floor_round_a_post_under_a_roof_needs_several_sides():
    """The ledge between two plates round a post: each side mills its own part of it."""
    ledge = rect((-30, -30, 10), (30, -30, 10), (30, 30, 10), (-30, 30, 10), (0, 0, 1.0))[:0]
    for (ax, ay), (bx, by) in (((-30, -30), (30, -30)), ((30, -30), (30, 30)), ((30, 30), (-30, 30)), ((-30, 30), (-30, -30))):
        ledge += rect((ax, ay, 10), (bx, by, 10), (bx / 3, by / 3, 10), (ax / 3, ay / 3, 10), (0, 0, 1.0))
    roof = rect((-30, -30, 40), (-30, 30, 40), (30, 30, 40), (30, -30, 40), (0, 0, -1.0)) + rect(
        (-30, -30, 50), (30, -30, 50), (30, 30, 50), (-30, 30, 50), (0, 0, 1.0))
    floor = rect((-30, -30, 0), (-30, 30, 0), (30, 30, 0), (30, -30, 0), (0, 0, -1.0))
    post = [t for (a, b), n in (((((-10, -10), (10, -10))), (0, -1.0, 0)), (((10, -10), (10, 10)), (1.0, 0, 0)),
                                (((10, 10), (-10, 10)), (0, 1.0, 0)), (((-10, 10), (-10, -10)), (-1.0, 0, 0)))
            for t in rect((*a, 10), (*b, 10), (*b, 40), (*a, 40), n)]
    shared = {}
    reached = plan({"ledge": ledge, "roof": roof, "floor": floor, "post": post}, _SIDES, shared=shared)
    assert reached["ledge"] == {} and len(shared["ledge"]) >= 2 and UP not in shared["ledge"]


@pytest.mark.solidworks
def test_a_real_pocketed_block(part):
    """60 x 40 x 30 with a 40 x 20 pocket 20 deep, corners R3, and a 3 mm hole through 30 mm."""
    part.add_box(60, 40, 30)
    part.cut_profile_on_face([[10, 10, 30], [50, 10, 30], [50, 30, 30], [10, 30, 30]], "+z", 20, corner_radii_mm=3)
    part.add_hole(3, 5, 20)
    found = part.check_machinability(max_reach=5, min_wall_mm=6)
    assert [s["from"] for s in found["setups"]] == ["+z", "-z"] and not found["unreached_faces"]
    assert not found["sharp_inner_corners"] and [h["diameter_mm"] for h in found["deep_holes"]] == [3]
    assert found["deep_holes"][0]["ratio"] == 10
    corners = [f for f in found["thin_tool_faces"] + found["long_tool_faces"] if f["tool_mm"] <= 6]
    assert len(corners) >= 4 or found["thin_tool_faces"] == []


@pytest.mark.solidworks
def test_a_real_square_pocket(part):
    part.add_box(60, 40, 30)
    part.cut_profile_on_face([[10, 10, 30], [50, 10, 30], [50, 30, 30], [10, 30, 30]], "+z", 20)
    assert [c["length_mm"] for c in part.check_machinability()["sharp_inner_corners"]] == [20, 20, 20, 20]
