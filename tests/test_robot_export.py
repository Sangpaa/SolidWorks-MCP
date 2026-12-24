"""Joints from mates and the simulation files (no SolidWorks), and a hinged pair in it."""

import math
import xml.etree.ElementTree as ET

import pytest

try:
    from solidworks_mcp.errors import SolidWorksError
    from solidworks_mcp.kinematics import GROUND, find_joints, freedom, mate_rows, null_space
    from solidworks_mcp.robot_export import join_masses, to_mjcf, to_urdf
except ImportError:
    pytest.skip("needs pywin32", allow_module_level=True)

X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def line(point, way):
    return "line", point, way


def plane(point, way):
    return "plane", point, way


def point(at):
    return "point", at, None


def hinge(name, a, b, at, way):
    return [{"name": name + "_ax", "a": a, "b": b, "rows": mate_rows("concentric", line(at, way), line(at, way))},
            {"name": name + "_p", "a": a, "b": b, "rows": mate_rows("coincident", plane(at, way), plane(at, way))}]


def ball(name, a, b, at):
    return [{"name": name, "a": a, "b": b, "rows": mate_rows("coincident", point(at), point(at))}]


def kind_of(*rows):
    return freedom(null_space([r for group in rows for r in group], 6))


def test_what_mates_leave_free():
    axis = mate_rows("concentric", line((0.1, 0.2, 0.0), Z), line((0.1, 0.2, 0.5), Z))
    assert kind_of(axis)["kind"] == "cylinder"
    found = kind_of(axis, mate_rows("coincident", plane((0, 0, 0.3), Z), plane((0, 0, 0.3), Z)))
    assert found["kind"] == "hinge" and found["axis"] == [0, 0, 1] and found["point"][:2] == pytest.approx([0.1, 0.2])
    assert kind_of(axis, mate_rows("parallel", plane((0, 0, 0), X), plane((0, 0, 0), X)))["kind"] == "slide"
    held = kind_of(mate_rows("coincident", point((0.1, 0.2, 0.3)), point((0.1, 0.2, 0.3))))
    assert held["kind"] == "ball" and held["point"] == pytest.approx([0.1, 0.2, 0.3])
    # the point on an axis and on a plane across it: also a ball
    both = kind_of(mate_rows("coincident", line((0.1, 0.2, 0), Z), point((0.1, 0.2, 0.3))),
                   mate_rows("coincident", plane((0, 0, 0.3), Z), point((0.1, 0.2, 0.3))))
    assert both["kind"] == "ball" and both["point"] == pytest.approx([0.1, 0.2, 0.3])
    assert kind_of(mate_rows("lock", None, None))["kind"] == "fixed"
    three = [mate_rows("coincident", plane((0, 0, 0), w), plane((0, 0, 0), w)) for w in (X, Y, Z)]
    assert kind_of(*three)["kind"] == "fixed"


def test_a_leg_and_its_bolted_cover():
    mates = [*hinge("hip", "trunk", "thigh", (0, 0, 1.0), Y), *hinge("knee", "thigh", "shank", (0, 0, 0.5), Y),
             {"name": "bolt", "a": "shank", "b": "cover", "rows": mate_rows("lock", None, None)}]
    found = find_joints(["trunk", "thigh", "shank", "cover"], {"trunk"}, mates)
    assert found["links"] == [["trunk"], ["thigh"], ["shank", "cover"]] and found["freedom"] == 2 and not found["loops"]
    assert [(j["parent"], j["child"], j["kind"]) for j in found["tree"]] == [(0, 1, "hinge"), (1, 2, "hinge")]


def test_a_four_bar_with_ball_ended_rod_closes_a_loop():
    """Crank and rocker on hinges, joined by a rod with a ball at each end."""
    mates = [*hinge("crank", GROUND, "crank", (0, 0, 0), Y), *hinge("rocker", GROUND, "rocker", (1.0, 0, 0), Y),
             *ball("near", "crank", "rod", (0, 0, 0.2)), *ball("far", "rocker", "rod", (1.0, 0, 0.2))]
    found = find_joints(["crank", "rocker", "rod"], set(), mates)
    assert found["freedom"] == 2  # the crank, and the rod about itself
    assert [j["kind"] for j in found["tree"]] == ["hinge", "hinge", "ball"]
    assert [(e["kind"], e["mates"]) for e in found["loops"]] == [("ball", ["far"])]


def test_a_rod_in_its_cylinder_only_slides():
    """A linear actuator between two hinged ends: its concentric mate alone would also let it turn."""
    slope = (0.6, 0.0, 0.8)
    mates = [*hinge("body", GROUND, "body", (0, 0, 0), Y), *hinge("lever", GROUND, "lever", (1.0, 0, 0), Y),
             {"name": "bore", "a": "body", "b": "rod", "rows": mate_rows("concentric", line((0, 0, 0), slope), line((0, 0, 0), slope))},
             {"name": "eye", "a": "lever", "b": "rod", "rows": mate_rows("concentric", line((0.6, 0, 0.8), Y), line((0.6, 0, 0.8), Y))}]
    found = find_joints(["body", "lever", "rod"], set(), mates)
    assert "bore" in [e["mates"][0] for e in found["tree"]] and [e["kind"] for e in found["loops"]] == ["hinge"]
    driven = find_joints(["body", "lever", "rod"], set(), mates, [frozenset((GROUND, "lever"))])
    assert "lever_ax" in [e["mates"][0] for e in driven["tree"]]
    kinds = {e["mates"][0]: e["kind"] for e in found["tree"] + found["loops"]}
    assert found["freedom"] == 1 and kinds == {"body_ax": "hinge", "lever_ax": "hinge", "bore": "slide", "eye": "hinge"}


def test_masses_join_about_their_common_centre():
    none = [[0.0] * 3 for _ in range(3)]
    mass, centre, tensor = join_masses([(1.0, (0, 0, 0), none), (3.0, (0.4, 0, 0), none)])
    assert mass == 4 and centre == pytest.approx((0.3, 0, 0))
    assert [tensor[k][k] for k in range(3)] == pytest.approx([0, 0.12, 0.12])  # m1 m2 / (m1 + m2) d^2


def model():
    tensor = [[0.01, 0.001, 0], [0.001, 0.02, 0], [0, 0, 0.03]]
    link = {"mass": 2.0, "tensor": tensor, "meshes": []}
    return {"name": "leg", "gravity": (0, 0, -9.81), "floating": False,
            "links": [{**link, "name": "base", "origin": (0, 0, 0), "centre": (0, 0, 0.1)},
                      {**link, "name": "arm", "origin": (0, 0, 1.0), "centre": (0, 0, 1.25)},
                      {**link, "name": "rod", "origin": (0, 0, 1.5), "centre": (0, 0, 1.6)}],
            "joints": [{"name": "hip", "parent": 0, "child": 1, "kind": "hinge", "axis": Y, "point": (0, 0, 1.0), "range": (-1.0, 0.5), "driven": True},
                       {"name": "end", "parent": 1, "child": 2, "kind": "ball", "axis": None, "point": (0, 0, 1.5), "range": None, "driven": False}],
            "loops": [{"name": "tie", "parent": 0, "child": 2, "points": [(0, 0, 1.7)]}]}


def test_the_mujoco_file():
    root = ET.fromstring(to_mjcf(model()))
    arm = root.find("./worldbody/body/body")
    assert arm.get("pos") == "0 0 1" and arm.find("joint").get("range") == "-1 0.5" and arm.find("joint").get("pos") == "0 0 0"
    assert arm.find("inertial").get("fullinertia") == "0.01 0.02 0.03 0.001 0 0" and arm.find("inertial").get("pos") == "0 0 0.25"
    assert root.find("./equality/connect").get("anchor") == "0 0 1.7" and root.find("./actuator/motor").get("joint") == "hip"
    assert arm.find("body/joint").get("type") == "ball"


def test_the_urdf_file():
    root = ET.fromstring(to_urdf(model()))
    joints = {j.get("name"): j for j in root.findall("joint")}
    assert joints["hip"].get("type") == "revolute" and joints["hip"].find("limit").get("lower") == "-1"
    assert set(joints) == {"hip", "end_x", "end_y", "end"}
    links = {k.get("name") for k in root.findall("link")}
    assert all(j.find(end).get("link") in links for j in joints.values() for end in ("parent", "child"))


@pytest.mark.solidworks
def test_a_hinged_arm_exports_its_joint(sw, blocks, tmp_path):
    """block_b hangs from block_a's side by two planes and a line: a hinge about y."""
    sw.new_part()
    sw.add_disc(10, 60)
    pin = sw.save_part(str(tmp_path / "pin.sldprt"))["path"]
    sw.close_part()
    sw.new_part()
    sw.add_box(80, 20, 10)
    sw.add_hole(10, 10, 10)
    arm = sw.save_part(str(tmp_path / "arm.sldprt"))["path"]
    sw.close_part()
    sw.new_assembly()
    try:
        sw.insert_component(pin)
        name = sw.insert_component(arm, 30, 0, 20)["component"]["name"]
        faces = sw.list_faces(name)["faces"]
        bore = next(f["index"] for f in faces if "cylinder" in f)
        shaft = next(f["index"] for f in sw.list_faces("pin-1")["faces"] if "cylinder" in f)
        sw.add_mate("pin-1", f"#{shaft}", name, f"#{bore}", "concentric")
        sw.add_mate("pin-1", "+z", name, "+z", "coincident", flip=True)
        out = sw.export_robot_model(str(tmp_path / "arm.xml"))
        assert [(j["kind"], j["axis"]) for j in out["joints"]] == [("hinge", [0, 0, 1])] and out["freedom"] == 1
        assert out["joints"][0]["point_mm"][:2] == pytest.approx([0, 0], abs=1e-3)
        volume = 80 * 20 * 10 - math.pi * 25 * 10
        assert out["links"][1]["mass_kg"] == pytest.approx(sw.get_mass_properties()["mass_properties"]["mass_kg"]
                                                          * volume / (volume + math.pi * 25 * 60), rel=1e-3)
        root = ET.parse(tmp_path / "arm.xml").getroot()
        assert root.find("./worldbody/body/body/joint").get("type") == "hinge"
        assert sorted(p.name for p in (tmp_path / "meshes").iterdir()) == ["arm_1.stl", "pin_1.stl"]
        assert sw.export_robot_model(str(tmp_path / "arm.urdf"), meshes=False)["joints"][0]["kind"] == "hinge"
        with pytest.raises(SolidWorksError, match="ending in"):
            sw.export_robot_model(str(tmp_path / "arm.sdf"))
    finally:
        sw.close_part()
