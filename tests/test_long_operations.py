"""Long drawing and Simulation jobs use the same single-flight COM handoff as sketches."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from solidworks_mcp import com_worker, server


@pytest.mark.parametrize("tool,arguments", [
    ("make_drawing", {"path": "gear.slddrw", "include_dimensions": False}),
    ("get_simulation_status", {}),
    ("run_static_study", dict(study_name="Beam", output_dir="fea", fixed_faces=["-x"],
                              loads=[dict(faces=["+x"], point_mm=[80, 10, 5], torque_nm=[1, 0, 0])],
                              material="6061-T6 (SS)", mesh_sizes_mm=[4, 2])),
])
def test_long_tool_yields_once_and_pauses_batch(monkeypatch, tool, arguments):
    gate, calls = threading.Event(), []
    worker = com_worker.ComWorker(call_timeout_s=0.05)
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.01)
    monkeypatch.setattr(worker, "_dialogs", lambda: [])
    monkeypatch.setattr(server, "_worker", worker)

    def run(*args):
        session._operation_stage = "native method in progress"
        calls.append(args)
        assert gate.wait(5)
        return {"ok": True, "tool": tool}

    session = SimpleNamespace(run_guarded=lambda fn, *args: fn(*args), memory_reading=lambda: (None, False),
                              list_documents=lambda: {"documents": []}, **{tool: run})
    monkeypatch.setattr(server, "_session", session)

    async def check():
        step = {"tool": tool, "args": arguments}
        response = await server.batch([step, step], stop_on_error=False)
        assert response.get("pending_step") == 0 and response["ok"] is None
        held = await server.answer_dialog(wait_s=0.02)
        assert held["pending"] and held["stage"] == "native method in progress"
        gate.set()
        result = await server.answer_dialog(wait_s=1)
        assert result["held_call_result"] == {"ok": True, "tool": tool}
        assert len(calls) == 1
        if tool == "make_drawing":
            assert calls == [("gear.slddrw", False)]

    try:
        asyncio.run(check())
    finally:
        gate.set()
        worker.shutdown()
