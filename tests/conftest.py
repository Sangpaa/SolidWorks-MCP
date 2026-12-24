"""Shared pytest fixtures.

Two layers of tests live under tests/:
- pure unit tests (no SolidWorks) -- always run, CI-friendly;
- integration tests marked `solidworks` -- they use the `part` fixture below,
  which connects to a running SolidWorks and SKIPS the whole suite if it can't.

Run only the fast layer with:  pytest -m "not solidworks"
For an everyday change:        pytest -m smoke   (SMOKE below), plus the test
file of what changed. The whole suite holds SolidWorks for about 50 minutes:
keep it for a release or a change that reaches every tool.
"""

import pytest

from solidworks_mcp.constants import SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession

# One test per tool family
SMOKE = {
    "test_active_document.py::test_a_tool_that_writes_gives_the_front_back",
    "test_assembly.py::test_distance_mate_moves_the_component",
    "test_assembly.py::test_overlap_is_reported_with_its_volume",
    "test_assembly.py::test_save_and_open_assembly_round_trip",
    "test_bodies.py::test_split_body_along_a_plane",
    "test_documents.py::test_a_mate_whose_face_is_gone_says_so",
    "test_drawing.py::test_a_drawing_shows_every_model_dimension_once",
    "test_equations.py::test_a_list_of_equations_goes_in_at_once",
    "test_features.py::test_a_screenshot_shows_the_part",
    "test_features.py::test_fillet_one_axis",
    "test_features.py::test_hole_on_x_face",
    "test_features.py::test_loft_two_squares",
    "test_features.py::test_revolve_ring",
    "test_features.py::test_save_open_roundtrip",
    "test_features.py::test_set_dimension",
    "test_guard.py::test_a_failed_tool_call_through_the_server_leaves_the_part_as_it_was",
    "test_history.py::test_delete_feature_takes_its_sketch_along",
    "test_import.py::test_an_imported_part_can_be_built_on",
    "test_joints.py::test_a_refused_mate_leaves_the_assembly_as_it_was",
    "test_joints.py::test_check_motion_steps_the_knee_and_finds_the_clash",
    "test_configurations.py::test_a_configuration_has_its_own_size_and_features",
    "test_more_shapes.py::test_a_spring",
    "test_sheet_metal.py::test_an_edge_flange_and_its_dxf",
    "test_assembly_tools.py::test_pack_and_go_copies_every_file",
    "test_drawings.py::test_section_and_detail",
    "test_fasteners.py::test_a_bolted_cover",
    "test_extras.py::test_a_dxf_outline_becomes_a_solid",
}


def pytest_collection_modifyitems(items):
    for item in items:
        if f"{item.path.name}::{item.name.split('[')[0]}" in SMOKE:
            item.add_marker(pytest.mark.smoke)


@pytest.fixture(scope="session")
def sw():
    """A connected SolidWorksSession shared across integration tests.

    Skips the integration suite when SolidWorks is not reachable.
    """
    session = SolidWorksSession()
    try:
        session.connect()
    except SolidWorksError as exc:
        pytest.skip(f"SolidWorks not reachable: {exc}")
    before = session._command_in_progress(True)  # as within every tool call the server makes
    # The tests call tools directly, not through run_guarded: keep SolidWorks'
    # "input dimension value" popup off for the whole run, then put it back.
    dimension_input = bool(session._sw.GetUserPreferenceToggle(SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE))
    session._sw.SetUserPreferenceToggle(SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE, False)
    yield session
    session._sw.SetUserPreferenceToggle(SW_TOGGLE_INPUT_DIM_VAL_ON_CREATE, dimension_input)
    session._command_in_progress(before)


@pytest.fixture(autouse=True)
def _quiet_solidworks(request):
    """Each SolidWorks test runs with SolidWorks' window kept still, as every
    tool call of the server does (SP4.0 crashed while sketching otherwise)."""
    if "sw" not in request.fixturenames:
        yield
        return
    with request.getfixturevalue("sw")._quiet_ui():
        yield


@pytest.fixture
def part(sw):
    """A fresh empty part for one test; closed afterwards.

    Every tool must leave its sketches fully defined, so a stray drag in
    SolidWorks cannot move the geometry. Checking that here holds every part
    test to it, whatever the test itself asserts.
    """
    sw.new_part()
    yield sw
    under_defined = []
    try:
        if sw._model is not None:
            under_defined = sw._under_defined_sketches()
    finally:
        try:
            sw.close_part()
        except SolidWorksError:
            pass
    assert not under_defined, f"a tool left under-defined sketches (shown with (-) in SolidWorks): {under_defined}"


# --- assemblies ---------------------------------------------------------------

BLOCK_A = (40.0, 20.0, 10.0)   # saved as block_a.sldprt
BLOCK_B = (20.0, 20.0, 20.0)   # saved as block_b.sldprt


@pytest.fixture(scope="session")
def blocks(sw, tmp_path_factory):
    """Two saved .sldprt blocks to assemble, built with the part tools.

    Assembly tests need components on disk. Building them here keeps the suite
    self-contained (no machine-specific sample files) and hand-calculable.
    """
    directory = tmp_path_factory.mktemp("blocks")
    paths = {}
    for name, size in (("block_a", BLOCK_A), ("block_b", BLOCK_B)):
        sw.new_part()
        sw.add_box(*size)
        paths[name] = sw.save_part(str(directory / f"{name}.sldprt"))["path"]
        sw.close_part()
    return paths


@pytest.fixture
def assembly(sw, blocks):
    """A fresh empty assembly for one test; it and its components close afterwards."""
    sw.new_assembly()
    yield sw
    _close_documents(sw, blocks.values())


def _close_documents(sw, component_paths):
    """Close the current assembly plus the component windows it opened.

    Inserting a component opens its part document, so without this the suite
    would accumulate open documents across tests. By full path: a person's own
    document may carry the same title.
    """
    try:
        sw.close_part()
    except SolidWorksError:
        pass
    for path in component_paths:
        sw._sw.CloseDoc(path)
