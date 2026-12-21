"""The automatic restart after a tool call (no SolidWorks needed: fakes stand in)."""

import asyncio
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the server wires the session on Windows only")


class _Worker:
    async def call(self, fn):
        return fn()


class _Session:
    def __init__(self, note, helps, unsaved=False):
        self.note, self.helps, self.unsaved, self.restarts = note, helps, unsaved, 0

    def memory_reading(self):
        return self.note, self.helps

    def restart_solidworks(self, discard_unsaved=False):
        from solidworks_mcp.errors import SolidWorksError
        if self.unsaved:
            raise SolidWorksError("These documents have unsaved changes: a.SLDPRT")
        self.restarts += 1
        return {"ok": True, "reopened": ["C:/a.SLDASM"], "failed": [], "memory_before": {}, "memory_after": {}}


def _run(monkeypatch, session, tool="set_dimension"):
    from solidworks_mcp import server
    monkeypatch.setattr(server, "_worker", _Worker())
    monkeypatch.setattr(server, "_session", session)
    monkeypatch.setattr(server, "_last_auto_restart", [-float("inf")])
    monkeypatch.delenv("SOLIDWORKS_MCP_AUTO_RESTART", raising=False)

    def fn():
        return None
    fn.__name__ = tool
    return asyncio.run(server._after_call({"ok": True}, fn))


def test_low_memory_held_by_solidworks_restarts_it(monkeypatch):
    s = _Session("low", True)
    out = _run(monkeypatch, s)
    assert s.restarts == 1 and out["auto_restart"]["restarted"] is True and "memory_warning" not in out


def test_unsaved_documents_turn_it_into_a_warning(monkeypatch):
    s = _Session("low", True, unsaved=True)
    out = _run(monkeypatch, s)
    assert s.restarts == 0 and out["memory_warning"] == "low"
    assert out["auto_restart"]["restarted"] is False and "a.SLDPRT" in out["auto_restart"]["reason"]


def test_no_restart_when_another_program_holds_the_memory(monkeypatch):
    s = _Session("low", False)
    out = _run(monkeypatch, s)
    assert s.restarts == 0 and out == {"ok": True, "memory_warning": "low"}


def test_no_restart_after_the_status_and_dialog_tools(monkeypatch):
    for tool in ("get_status", "answer_dialog", "list_dialogs", "restart_solidworks"):
        s = _Session("low", True)
        _run(monkeypatch, s, tool)
        assert s.restarts == 0


def test_at_most_one_restart_per_cooldown(monkeypatch):
    from solidworks_mcp import server
    s = _Session("low", True)
    _run(monkeypatch, s)
    second = asyncio.run(server._after_call({"ok": True}, lambda: None))
    assert s.restarts == 1 and second["memory_warning"] == "low"


def test_turned_off_by_the_environment(monkeypatch):
    from solidworks_mcp import server
    s = _Session("low", True)
    monkeypatch.setattr(server, "_worker", _Worker())
    monkeypatch.setattr(server, "_session", s)
    monkeypatch.setattr(server, "_last_auto_restart", [-float("inf")])
    monkeypatch.setenv("SOLIDWORKS_MCP_AUTO_RESTART", "0")
    out = asyncio.run(server._after_call({"ok": True}, lambda: None))
    assert s.restarts == 0 and out["memory_warning"] == "low"


def test_plenty_of_memory_leaves_the_result_alone(monkeypatch):
    s = _Session(None, False)
    assert _run(monkeypatch, s) == {"ok": True}
