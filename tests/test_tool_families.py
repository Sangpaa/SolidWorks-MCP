"""Unit tests: the tool families are registered, documented and can be left out (no SolidWorks)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from solidworks_mcp import server

ROOT = Path(__file__).parents[1]
FAMILY_TOOLS = [n for names in server._FAMILIES.values() for n in names]


def _listed(leave_out):
    code = "from solidworks_mcp import server; print(*[t.name for t in server.mcp._tool_manager.list_tools()])"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                          env={**os.environ, "SOLIDWORKS_MCP_LEAVE_OUT": leave_out, "PYTHONPATH": str(ROOT / "src")})


@pytest.mark.skipif(sys.platform != "win32", reason="the session's modules need pywin32")
def test_every_family_tool_has_a_session_method_and_a_server_tool():
    from solidworks_mcp import assembly_tools, configurations, drawings, extras, shape_tools, sheet_metal
    from solidworks_mcp.session import SolidWorksSession
    made = [f.__name__ for m in (configurations, shape_tools, sheet_metal, assembly_tools, drawings, extras) for f in m.TOOLS]
    assert sorted(made) == sorted(FAMILY_TOOLS)
    assert all(hasattr(SolidWorksSession, n) for n in made)
    assert set(made) <= {t.name for t in server.mcp._tool_manager.list_tools()}
    assert set(made) <= server._BATCHABLE


def test_every_family_tool_is_in_the_readme():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert [n for n in FAMILY_TOOLS if f"`{n}" not in readme] == []


def test_families_can_be_left_out():
    names = _listed("drawings, sheet_metal").stdout.split()
    assert "new_drawing" not in names and "add_base_flange" not in names and "add_helix" in names


def test_an_unknown_family_is_named():
    failed = _listed("drawing")
    assert failed.returncode != 0 and "no tool family ['drawing']" in failed.stderr
