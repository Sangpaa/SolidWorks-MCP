"""A long sketch stays a single guarded job until its result is collected."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from solidworks_mcp import com_worker, server


@pytest.fixture
def slow_sketch(monkeypatch):
    gate = threading.Event()
    calls = []
    worker = com_worker.ComWorker(call_timeout_s=0.05)
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.01)
    monkeypatch.setattr(worker, "_dialogs", lambda: [])
    monkeypatch.setattr(server, "_worker", worker)

    def add_sketch(plane, start, segments, name):
        calls.append(name)
        assert gate.wait(5)
        if name == "Refused":
            raise server.SolidWorksError("bad geometry")
        return {"ok": True, "sketch": name, "fully_defined": True}

    session = SimpleNamespace(add_sketch=add_sketch,
                              run_guarded=lambda fn, *args: fn(*args),
                              memory_reading=lambda: (None, False))
    monkeypatch.setattr(server, "_session", session)
    try:
        yield worker, gate, calls
    finally:
        gate.set()
        worker.shutdown()


def _sketch(name, count=618):
    return dict(plane="top", start_mm=[1, 1], name=name,
                segments=[{"spline": [[i + 2, 1] for i in range(count)]}])


def test_long_sketch_can_be_collected_once_without_repeating_it(slow_sketch):
    worker, gate, calls = slow_sketch

    async def run():
        result = await server.add_sketch(**_sketch("Large"))
        assert result["pending"] and result["ok"] is None
        first = worker.pending
        result = await server.answer_dialog(wait_s=0.03)
        assert result["pending"] and worker.pending is first
        gate.set()
        await asyncio.wrap_future(first)
        # Even after the job finishes, a new call must not discard the uncollected result.
        refused = await server.add_sketch(**_sketch("Duplicate"))
        assert refused["ok"] is False and "answer_dialog" in refused["error"]
        finished = await server.answer_dialog(wait_s=1)
        assert finished["held_call_result"] == {"ok": True, "sketch": "Large", "fully_defined": True}
        assert worker.pending is None and calls == ["Large"]
        assert not (await server.answer_dialog())["call_on_hold"]

    asyncio.run(run())


def test_pending_sketch_pauses_batch_and_propagates_its_failure(slow_sketch):
    worker, gate, calls = slow_sketch

    async def run():
        result = await server.batch([{"tool": "add_sketch", "args": _sketch(name)}
                                     for name in ("Refused", "Later")], stop_on_error=False)
        assert result["pending_step"] == 0 and result["pending"] and result["ok"] is None
        assert calls == ["Refused"]
        gate.set()
        result = await server.answer_dialog(wait_s=1)
        assert result["ok"] is False and result["error"] == "bad geometry"
        assert worker.pending is None

    asyncio.run(run())


def test_short_sketch_keeps_the_normal_timeout(slow_sketch):
    worker, gate, calls = slow_sketch

    async def run():
        result = await server.add_sketch(**_sketch("Short", 2))
        assert result["ok"] is False and "error" in result
        gate.set()
        assert (await server.answer_dialog(wait_s=1))["held_call_result"]["sketch"] == "Short"

    asyncio.run(run())


def test_large_sketch_still_reports_a_modal_then_resumes(slow_sketch, monkeypatch):
    worker, gate, calls = slow_sketch
    shown = [{"title": "CAD", "text": "Rebuild?", "buttons": ["OK"], "blocking": True}]
    monkeypatch.setattr(worker, "_dialogs", lambda: shown)
    monkeypatch.setattr(com_worker, "DIALOG_GRACE_S", 0)

    async def run():
        result = await server.add_sketch(**_sketch("Large"))
        assert result["ok"] is False and "Rebuild?" in result["error"]
        shown.clear()
        assert (await server.answer_dialog(wait_s=0.03))["pending"]
        gate.set()
        result = await server.answer_dialog(wait_s=1)
        assert result["held_call_result"]["sketch"] == "Large" and calls == ["Large"]

    asyncio.run(run())


def test_a_long_dialog_wait_yields_before_the_transport_timeout(slow_sketch, monkeypatch):
    worker, gate, calls = slow_sketch
    monkeypatch.setattr(com_worker, "DEFAULT_CALL_TIMEOUT_S", 0.05)

    async def run():
        worker.pending = worker.submit(lambda: gate.wait(5) and {"ok": True})
        result = await asyncio.wait_for(server.answer_dialog(wait_s=480), timeout=1)
        assert result["pending"] and result["ok"] is None
        gate.set()
        assert (await server.answer_dialog(wait_s=1))["held_call_result"] == {"ok": True}

    asyncio.run(run())
