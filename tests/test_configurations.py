"""Integration tests: custom properties, configurations, tree edits (need SolidWorks)."""

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def test_properties_are_written_read_and_deleted(part):
    part.add_box(10, 20, 30)
    part.set_properties({"Material": "6061-T6", "Rev": 3})
    assert part.get_properties()["properties"]["Rev"] == {"value": "3", "resolved": "3"}
    left = part.set_properties({"Rev": None, "Material": "7075"})["properties"]
    assert list(left) == ["Material"] and left["Material"]["value"] == "7075"
    with pytest.raises(SolidWorksError, match="No such properties"):
        part.set_properties({"Nothing": None})


def test_a_configuration_has_its_own_size_and_features(part):
    box = part.add_box(10, 20, 30)
    part.add_hole(4, 5, 10)
    depth = box["dimensions"]["depth"]
    hole = part.list_features()["features"][-1]["name"]
    made = part.add_configuration("Long", description="60 deep", dimensions={depth: 60}, suppress=[hole])
    assert made["mass_properties"]["volume_mm3"] == pytest.approx(10 * 20 * 60)
    assert made["active"] != "Long"
    assert part.get_mass_properties()["mass_properties"]["volume_mm3"] == pytest.approx(6000 - 3.14159265 * 4 * 30, abs=0.1), \
        "the first configuration changed too"
    part.activate_configuration("Long")
    assert part.get_mass_properties()["mass_properties"]["volume_mm3"] == pytest.approx(12000)
    listed = part.list_configurations()
    assert listed["active"] == "Long" and {c["name"]: c["description"] for c in listed["configurations"]}["Long"] == "60 deep"
    with pytest.raises(SolidWorksError, match="active configuration"):
        part.delete_configuration("Long")
    part.activate_configuration(made["configurations"][0])
    assert part.delete_configuration("Long")["configurations"] == made["configurations"][:1]


def test_a_configuration_that_cannot_be_made_is_gone_again(part):
    part.add_box(10, 20, 30)
    before = part.list_configurations()
    with pytest.raises(SolidWorksError):
        part.add_configuration("Bad", dimensions={"D9@Nothing": 5})
    assert part.list_configurations() == before


def test_rename_group_and_roll_back(part):
    box = part.add_box(40, 20, 10)["feature"]
    first, second = part.add_hole(4, 10, 10)["feature"], part.add_hole(4, 30, 10)["feature"]
    assert part.rename_feature(box, "Plate")["feature"] == "Plate"
    assert any(d["name"].endswith("@Plate") for d in part.list_dimensions()["dimensions"])
    with pytest.raises(SolidWorksError, match="taken"):
        part.rename_feature(first, second)
    rolled = part.roll_back("Plate")["rolled_back"]
    assert first in rolled and second in rolled
    assert part.get_mass_properties()["mass_properties"]["volume_mm3"] == pytest.approx(8000)
    assert part.roll_back()["rolled_back"] == []
    grouped = part.group_features([second, first], "Holes")
    assert grouped["folder"] == "Holes" and grouped["features"] == [first, second]
