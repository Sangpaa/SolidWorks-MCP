"""Unit tests: the tool families are described on demand, not on the tool list (no SolidWorks)."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from solidworks_mcp import server

ROOT = Path(__file__).parents[1]
FAMILY_TOOLS = [n for names in server._FAMILIES.values() for n in names]


def _listed(families):
    code = "from solidworks_mcp import server; print(*[t.name for t in server.mcp._tool_manager.list_tools()])"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                          env={**os.environ, "SOLIDWORKS_MCP_LIST": families, "PYTHONPATH": str(ROOT / "src")})


@pytest.mark.skipif(sys.platform != "win32", reason="the session's modules need pywin32")
def test_every_family_tool_has_a_session_method_and_a_server_tool():
    from solidworks_mcp import (
        assembly_order,
        assembly_tools,
        configurations,
        drawings,
        extras,
        fasteners,
        machining,
        robot_export,
        shape_tools,
        sheet_metal,
        tolerances,
    )
    from solidworks_mcp.session import SolidWorksSession
    made = [f.__name__ for m in (configurations, shape_tools, sheet_metal, assembly_tools, drawings, extras,
                                     assembly_order, fasteners, machining, tolerances, robot_export) for f in m.TOOLS]
    assert sorted(made) == sorted(FAMILY_TOOLS)
    assert all(hasattr(SolidWorksSession, n) for n in made)
    assert set(made) <= server._BATCHABLE


def test_every_family_tool_is_in_the_readme():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert [n for n in FAMILY_TOOLS if f"`{n}" not in readme] == []


def test_families_are_off_the_list_unless_asked_for():
    names = _listed("").stdout.split()
    assert "more_tools" in names and "add_box" in names and not set(names) & set(FAMILY_TOOLS)
    names = _listed("drawings, sheet_metal").stdout.split()
    assert "new_drawing" in names and "add_base_flange" in names and "add_helix" not in names
    assert set(FAMILY_TOOLS) <= set(_listed("all").stdout.split())


def test_an_unknown_family_is_named():
    failed = _listed("drawing")
    assert failed.returncode != 0 and "no tool family ['drawing']" in failed.stderr


def test_more_tools_names_every_tool_and_describes_those_asked_for():
    listed = {t.name: t for t in server.mcp._tool_manager.list_tools()}["more_tools"]
    assert [n for n in FAMILY_TOOLS if n not in listed.description] == []
    assert len(listed.description) < 2500, "the index is there to save context"
    told = asyncio.run(server.more_tools("sheet_metal"))["tools"]
    assert len(told) == 5 and any(k.startswith("add_edge_flange(edge: int, length_mm: float") for k in told)
    one = asyncio.run(server.more_tools(["add_dome", "add_dome"]))["tools"]
    assert len(one) == 1 and all(one.values())
    assert "nonsense" in asyncio.run(server.more_tools(["nonsense"]))["error"]


def test_wrong_arguments_in_a_batch_are_answered_with_the_usage():
    failed = asyncio.run(server.batch([{"tool": "add_dome", "args": {"side": "+z"}}], detail="all"))
    assert "Usage: add_dome(face: str, height_mm: float" in failed["results"][0]["error"]
