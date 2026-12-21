"""Circular patterns on cylindrical faces interrupted by slots."""

import math
from types import SimpleNamespace

import pytest

from solidworks_mcp import binding
from solidworks_mcp.session import SolidWorksSession


def test_pattern_uses_axis_point_for_trimmed_y_cylinder(monkeypatch):
    session = SolidWorksSession()
    session._mod = SimpleNamespace(IFace2=None, ISurface=None)
    monkeypatch.setattr(binding, "wrap", lambda obj, interface: obj)
    # A quarter of a bore. The box centre is far from the axis, and the
    # parametric origin need not be at mid-height either. COM uses metres.
    surface = SimpleNamespace(IsCylinder=lambda: True,
                              CylinderParams=(0, .029, 0, 0, -1, 0, .066))
    face = SimpleNamespace(GetSurface=lambda: surface,
                           GetBox=lambda: (.006, 0, .006, .0657, .029, .0657))
    body = SimpleNamespace(GetFaces=lambda: [face])

    assert session._cylindrical_face_near(body, 0, 14.5) is face
    assert session._cylindrical_face_near(body, 1, 14.5) is face
    assert session._cylindrical_face_near(body, 1.01, 14.5) is None
    assert session._cylindrical_face_near(body, 35.85, 14.5) is None


@pytest.mark.solidworks
def test_pattern_around_slotted_bore(part):
    part.add_box(80, 80, 10)
    part.add_hole(20, 40, 40, name="Bore")
    # The slot leaves two cylindrical patches with displaced box centres.
    part.cut_profile_through_plane([[38, 28], [42, 28], [42, 52], [38, 52]], "front")
    seed = part.add_hole(4, 65, 40, name="Bolt")
    result = part.add_circular_pattern(4, 40, 40, feature_name="Bolt")
    removed = seed["mass_properties"]["volume_mm3"] - result["mass_properties"]["volume_mm3"]
    assert result["rebuild_ok"]
    assert removed == pytest.approx(3 * math.pi * 2**2 * 10, abs=0.01)
    holes = [f["cylinder"]["point_mm"][:2] for f in part.list_faces()["faces"]
             if f.get("cylinder", {}).get("radius_mm") == 2]
    assert sorted(holes) == [[15, 40], [40, 15], [40, 65], [65, 40]]
