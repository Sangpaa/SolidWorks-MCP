"""Unit tests for contacts (which faces touch) and simulation's member stress. No SolidWorks."""

import pytest

from solidworks_mcp import contacts
from solidworks_mcp import simulation as sim
from solidworks_mcp.errors import SolidWorksError


def plane(z, x=(0, 10), y=(0, 10), axis=(0, 0, 1)):
    return {"kind": "plane", "axis": list(axis), "point": [x[0], y[0], z], "radius": 0.0,
            "box": [x[0], y[0], z, x[1], y[1], z]}


def cylinder(r, at=(0, 0), z=(0, 10)):
    return {"kind": "cylinder", "axis": [0, 0, 1], "point": [*at, -50], "radius": r,
            "box": [at[0] - r, at[1] - r, z[0], at[0] + r, at[1] + r, z[1]]}


def test_planes_touch_only_in_one_plane_and_over_an_area():
    assert contacts.touches(plane(5), plane(5.02, axis=(0, 0, -1)))
    assert not contacts.touches(plane(5), plane(5.2))
    assert not contacts.touches(plane(5), plane(5, x=(20, 30)))
    assert not contacts.touches(plane(5), plane(5, x=(10, 20))), "a shared edge is no contact"
    assert not contacts.touches(plane(5), cylinder(5))


def test_cylinders_touch_on_one_axis_with_equal_radii():
    assert contacts.touches(cylinder(10), cylinder(10.1))
    assert not contacts.touches(cylinder(10), cylinder(11))
    assert not contacts.touches(cylinder(10), cylinder(10, at=(0.5, 0)))
    assert not contacts.touches(cylinder(10), cylinder(10, z=(20, 30)))


def test_own_contacts_need_two_bodies():
    records = [plane(0), plane(5), plane(5), None]
    assert contacts.own_contacts(records, ["a", "a", "b", "b"]) == {1, 2}
    assert contacts.own_contacts(records, ["a"] * 4) == set()


def test_loose_bodies_have_no_chain_to_a_held_face():
    records = [plane(0), plane(5), plane(5), plane(9), plane(9), plane(50)]
    owners = ["a", "a", "b", "b", "c", "d"]
    assert contacts.loose_bodies(records, owners, [0]) == ["d"]
    assert contacts.loose_bodies(records, owners, [5]) == ["a", "b", "c"]


@pytest.mark.parametrize("change,match", [
    ({"path": "missing.SLDPRT"}, "no .SLDPRT"), ({"transform": [1, 2]}, "12 numbers"),
    ({"transform": [2, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]}, "not a rotation"), ({"turn": 1}, "unknown fields")])
def test_parts_are_checked_before_solidworks(change, match, tmp_path):
    path = tmp_path / "a.SLDPRT"
    path.touch()
    good = {"path": str(path)}
    assert contacts.validate_parts([good])[0]["name"] == "a"
    with pytest.raises(SolidWorksError, match=match):
        contacts.validate_parts([{**good, **change}])


def test_member_rows_drop_nodes_shared_with_excluded_faces():
    groups = [{"faces": [0], "body": "a", "singular": True, "nodes": {1: 900.0, 2: 800.0}},
              {"faces": [1], "body": "a", "singular": False, "nodes": {2: 800.0, 3: 100.0, 4: 50.0}},
              {"faces": [2], "body": "b", "singular": False, "nodes": {5: 40.0}}]
    rows = sim._member_rows(groups, {"a": 200.0, "b": 80.0})
    assert [(r["body"], r["member_max_mpa"], r["member_safety_factor"]) for r in rows] == [("a", 100.0, 2.0), ("b", 40.0, 2.0)]
    assert rows[0]["peak_node"] == 3 and rows[0]["nodes"] == 2


def test_percentile_is_nearest_rank():
    values = [float(v) for v in range(1, 1001)]
    assert sim._percentile(values, 0.99) == 990.0 and sim._percentile(values, 0.999) == 999.0
    assert sim._percentile([7.0], 0.5) == 7.0
