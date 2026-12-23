"""Integration tests for extras (need SolidWorks)."""

import os

import pytest

from solidworks_mcp.errors import SolidWorksError

pytestmark = pytest.mark.solidworks

DXF = "\n".join(["0", "SECTION", "2", "ENTITIES", *(
    str(v) for x1, y1, x2, y2 in ((0, 0, 30, 0), (30, 0, 30, 20), (30, 20, 0, 20), (0, 20, 0, 0))
    for v in (0, "LINE", 8, 0, 10, x1, 20, y1, 30, 0, 11, x2, 21, y2, 31, 0)), "0", "ENDSEC", "0", "EOF", ""])


def test_the_api_is_searched(sw):
    members = sw.lookup_api("IFeatureManager InsertDwgOrDxfFile2")["members"]
    assert members and members[0].startswith("IFeatureManager.InsertDwgOrDxfFile2(")
    assert any(c.endswith("= 5") for c in sw.lookup_api("swUnitSystem_MMGS")["constants"])
    assert sw.lookup_api("NoSuchThingAnywhere")["matches"] == 0


def test_a_dxf_outline_becomes_a_solid(part, tmp_path):
    (tmp_path / "plate.dxf").write_text(DXF)
    sketch = part.import_dxf_sketch(str(tmp_path / "plate.dxf"), name="Outline")
    assert sketch["segments"] == 4 and sketch["length_mm"] == pytest.approx(100) and sketch["fully_defined"]
    solid = part.extrude_sketch("Outline", 5)
    assert solid["mass_properties"]["volume_mm3"] == pytest.approx(30 * 20 * 5)
    with pytest.raises(SolidWorksError, match="No .dxf file"):
        part.import_dxf_sketch(str(tmp_path / "none.dxf"))


def test_units_change_what_is_shown_only(part):
    part.add_box(10, 20, 30)
    part.set_document_units("ips")
    assert part.get_mass_properties()["mass_properties"]["volume_mm3"] == pytest.approx(6000)
    assert part.set_document_units("mmgs")["units"] == "mmgs"


def test_many_files_are_exported(sw, blocks, tmp_path):
    before = {d["title"] for d in sw.list_documents()["documents"]}
    pattern = os.path.join(os.path.dirname(blocks["block_a"]), "*.sldprt")
    made = sw.export_files(pattern, str(tmp_path / "out"))
    assert made["exported"] == 2 and sorted(os.listdir(tmp_path / "out")) == ["block_a.step", "block_b.step"]
    assert {d["title"] for d in sw.list_documents()["documents"]} == before
    with pytest.raises(SolidWorksError, match="No file matches"):
        sw.export_files(str(tmp_path / "*.sldprt"), str(tmp_path))


def test_a_missing_macro_is_refused(sw, tmp_path):
    with pytest.raises(SolidWorksError, match="No .swp"):
        sw.run_macro(str(tmp_path / "none.swp"), "none1")
