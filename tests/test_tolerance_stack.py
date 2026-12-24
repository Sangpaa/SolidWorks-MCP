"""Unit tests of ISO 286 limits and tolerance stacks (no SolidWorks)."""

import pytest

try:
    from solidworks_mcp.errors import SolidWorksError
    from solidworks_mcp.tolerances import fit_limits, stack, tolerance_stack
except ImportError:
    pytest.skip("needs pywin32", allow_module_level=True)


@pytest.mark.parametrize("size, zone, lower, upper", [
    (10, "H7", 0, 15), (25, "H7", 0, 21), (150, "H7", 0, 40), (10, "g6", -14, -5), (25, "g6", -20, -7), (25, "h6", -13, 0),
    (25, "f7", -41, -20), (25, "k6", 2, 15), (25, "m6", 8, 21), (25, "n6", 15, 28), (25, "p6", 22, 35), (25, "js6", -6.5, 6.5),
    (25, "K7", -15, 6), (25, "M7", -21, 0), (25, "N7", -28, -7), (25, "P7", -35, -14), (25, "F8", 20, 53), (55, "N7", -39, -9),
    (3, "N7", -14, -4), (100, "K7", -25, 10)])
def test_limits_of_fits_as_printed_in_the_tables(size, zone, lower, upper):
    assert [1000 * v for v in fit_limits(size, zone)] == pytest.approx([lower, upper])


@pytest.mark.parametrize("size, zone", [(25, "z6"), (25, "H4"), (300, "H7"), (25, "7H"), (25, "P8")])
def test_unknown_zones_are_refused(size, zone):
    with pytest.raises(SolidWorksError, match="No limits"):
        fit_limits(size, zone)


def test_a_stack_by_hand():
    """Bearing seat 30 +0.1/0, bearing 12 0/-0.12 twice, ring 5.8 +-0.05: gap 0.2."""
    found = tolerance_stack(None, [
        {"name": "seat", "nominal_mm": 30, "plus_mm": 0.1, "minus_mm": 0}, {"name": "bearing 1", "nominal_mm": 12, "sign": -1,
        "plus_mm": 0, "minus_mm": 0.12}, {"name": "bearing 2", "nominal_mm": 12, "sign": -1, "plus_mm": 0, "minus_mm": 0.12},
        {"name": "ring", "nominal_mm": 5.8, "sign": -1, "plus_mm": 0.05}], min_mm=0.1, max_mm=0.6)
    assert found["nominal_mm"] == pytest.approx(0.2) and found["middle_mm"] == pytest.approx(0.37)
    assert found["worst_case_mm"] == pytest.approx([0.15, 0.59]) and found["worst_case_ok"]
    root = (0.05 ** 2 + 2 * 0.06 ** 2 + 0.05 ** 2) ** 0.5
    assert found["rss_mm"] == pytest.approx([0.37 - root, 0.37 + root], abs=1e-4)
    assert sum(c["share_percent"] for c in found["contributions"]) == pytest.approx(100, abs=0.2)


def test_share_outside_the_limits():
    link = {"name": "a", "nominal_mm": 1.0, "sign": 1, "factor": 1.0, "lower_mm": -0.3, "upper_mm": 0.3}
    found = stack([link], low_mm=0.7)
    assert found["outside_ppm"] == pytest.approx(1349.9, abs=0.2)  # one tail beyond 3 sigma
    assert stack([link], low_mm=0.8)["worst_case_ok"] is False


def test_a_link_without_a_tolerance_is_refused():
    with pytest.raises(SolidWorksError, match="has no tolerance"):
        tolerance_stack(None, [{"nominal_mm": 5}])
    with pytest.raises(SolidWorksError, match="unknown"):
        tolerance_stack(None, [{"nominal_mm": 5, "plus": 1}])
