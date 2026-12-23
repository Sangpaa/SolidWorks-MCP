"""Integration tests for assembly_tools (need SolidWorks). block_a is 40 x 20 x 10, block_b 20 x 20 x 20."""

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks


def size(session):
    return session.get_assembly_bounding_box()["bounding_box_mm"]["size_mm"]


def test_component_states(assembly, blocks):
    a = assembly.insert_component(blocks["block_a"])["component"]["name"]
    b = assembly.insert_component(blocks["block_b"], x_mm=100)["component"]["name"]
    assert assembly.set_component_state([b], state="suppressed")["components"][0]["suppressed"]
    assert size(assembly) == pytest.approx([40, 20, 10])
    assert not assembly.set_component_state([b], state="resolved")["components"][0]["suppressed"]
    row = assembly.set_component_state([a, b], fixed=True, visible=False)["components"]
    assert all(r["fixed"] and not r["visible"] for r in row)
    row = assembly.set_component_state([b], fixed=False, visible=True)["components"][0]
    assert not row["fixed"] and row["visible"]
    with pytest.raises(SolidWorksError, match="Give state"):
        assembly.set_component_state([a])


def test_a_row_and_a_circle_of_components(assembly, blocks):
    b = assembly.insert_component(blocks["block_b"], x_mm=50)["component"]["name"]
    assert len(assembly.pattern_components([b], 3, "y", spacing_mm=30)["added"]) == 2
    assert size(assembly) == pytest.approx([20, 80, 20])
    ring = assembly.pattern_components([b], 4, "z", angle_deg=90, name="Ring")
    assert ring["feature"] == "Ring" and len(ring["added"]) == 3
    box = assembly.get_assembly_bounding_box()["bounding_box_mm"]
    assert box["min_mm"][0] == pytest.approx(-70) and box["min_mm"][1] == pytest.approx(-70)


def test_mirrored_components(assembly, blocks):
    b = assembly.insert_component(blocks["block_b"], x_mm=50)["component"]["name"]
    assert len(assembly.mirror_components([b], "right")["added"]) == 1
    box = assembly.get_assembly_bounding_box()["bounding_box_mm"]
    assert (box["min_mm"][0], box["max_mm"][0]) == pytest.approx((-70, 70))


def test_an_exploded_view_opens_and_closes(assembly, blocks):
    a = assembly.insert_component(blocks["block_a"])["component"]["name"]
    b = assembly.insert_component(blocks["block_b"], z_mm=10)["component"]["name"]
    closed = size(assembly)
    view = assembly.explode_view([{"components": [b], "axis": "z", "distance_mm": 50}])
    assert view["exploded"] and view["bounding_box_mm"]["size_mm"][2] == pytest.approx(closed[2] + 50, abs=0.1)
    assert assembly.explode_view(show=False)["bounding_box_mm"]["size_mm"] == pytest.approx(closed, abs=0.1)
    with pytest.raises(SolidWorksError, match="Step 0"):
        assembly.explode_view([{"components": [a], "axis": "w", "distance_mm": 5}])


def test_pack_and_go_copies_every_file(assembly, blocks, tmp_path):
    assembly.insert_component(blocks["block_a"])
    assembly.insert_component(blocks["block_b"], x_mm=100)
    with pytest.raises(SolidWorksError, match="Save the document first"):
        assembly.pack_and_go(str(tmp_path / "out"))
    assembly.save_assembly(str(tmp_path / "pair.sldasm"))
    packed = assembly.pack_and_go(str(tmp_path / "out"), prefix="v1_")
    assert [f.lower() for f in packed["files"]] == ["v1_block_a.sldprt", "v1_block_b.sldprt", "v1_pair.sldasm"]
    with pytest.raises(SolidWorksError, match="not empty"):
        assembly.pack_and_go(str(tmp_path / "out"))
