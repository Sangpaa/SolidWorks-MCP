"""Opt in by selecting this file with a running, licensed SOLIDWORKS.

Only fresh test parts in tmp_path are solved. If the first mesh displays
the education notice, acknowledge it in the interactive SolidWorks session.
"""

import hashlib
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.solidworks


def test_installed_simulation_addin(sw):
    response = sw.get_simulation_status()
    assert response["ok"] and response["version"]
    assert not response["solver_verified"]


def test_static_study_two_meshes_and_images(part, tmp_path):
    """Check actual loads, nonzero native extrema, image files and study persistence."""
    part.add_box(80, 20, 10)
    source = tmp_path / "beam.SLDPRT"
    part.save_part(str(source))
    part.close_part()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    part.open_part(str(source))
    inputs = dict(
        study_name="Beam", output_dir=str(tmp_path), material="6061-T6 (SS)",
        fixed_faces=["-x"], mesh_sizes_mm=[4.0, 2.0], yield_limit_mpa=240.0, check_reaction="all", plots="all",
        loads=[dict(faces=[{"face": "+x", "point_mm": [80, 10, 5]}],
                    point_mm=[80, 10, 5], force_n=[0, 0, -100], torque_nm=[1.0, 0, 0])])
    result = part.run_guarded(part.run_static_study, **inputs)
    assert result["ok"] and len(result["studies"]) == 2
    assert Path(part._model.GetPathName()) == source
    assert Path(result["analysis_part"]) != source
    assert Path(result["summary_csv"]).is_file()
    assert json.loads(Path(result["summary_json"]).read_text(encoding="utf-8")) == result
    coarse, fine = result["studies"]
    assert fine["mesh"]["elements"] > coarse["mesh"]["elements"] > 0
    assert "change_pct_of_fine" in fine
    for run in result["studies"]:
        readback = run["selection"]["loads"][0]["readback"]
        assert readback["point_mm"] == [80, 10, 5]
        # SW 2021 SP4 refuses the force/moment getters; equilibrium is checked instead.
        assert run["reaction_force_n"] == pytest.approx([0, 0, 100], abs=1.0)
        # Hand check, 80x20x10 cantilever, 100 N tip load: sigma = 6PL/(b h^2) = 24 MPa,
        # tip deflection PL^3/(3EI) = 0.148 mm (E 69 GPa). FE adds shear and the root corner.
        assert 18 < run["max_von_mises_mpa"] < 40
        assert 0.13 < run["max_displacement_mm"] < 0.19
        assert run["max_von_mises_mpa"] > 0 and run["min_factor_of_safety"] > 0
        assert run["max_displacement_mm"] > 0
        assert run["fos_basis"] == "user_yield"
        assert len(run["plots"]) == 2
        for path in run["plots"].values():
            assert Path(path).stat().st_size > 1000
            assert Path(path).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    part.close_part()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    # Reopen to verify that both native studies survived, not just the files.
    from solidworks_mcp import simulation as sim
    part.open_part(result["analysis_part"])
    part._require_part()
    cw, _ = sim._connect(part._sw)
    mgr = sim._get(sim._get(cw, "ActiveDoc"), "StudyManager")
    names = [sim._get(sim._call(mgr, "GetStudy", i), "Name") for i in range(sim._get(mgr, "StudyCount"))]
    assert names == ["Beam_M01", "Beam_M02"]
    part.close_part()
    part.open_part(str(source))
    part._require_part()
    mgr = sim._get(sim._get(cw, "ActiveDoc"), "StudyManager")
    assert sim._get(mgr, "StudyCount") == 0
    part.close_part()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    part.open_part(str(source))


def test_pure_torque_on_a_face_and_library_yield(part, tmp_path):
    part.add_box(40, 20, 10)
    part.save_part(str(tmp_path / "twist.SLDPRT"))
    result = part.run_guarded(
        part.run_static_study, "Twist", str(tmp_path), "6061-T6 (SS)", ["-x"],
        [dict(faces=[[40, 10, 5]], point_mm=[40, 10, 5], torque_nm=[-2, 0, 0])], [3.0])
    run, = result["studies"]
    assert run["max_displacement_mm"] > 0 and run["min_factor_of_safety"] > 0
    assert run["fos_basis"] == "library_yield" and run["yield_limit_mpa"] is None
    assert run["reaction_force_n"] == pytest.approx([0, 0, 0], abs=0.5)
