"""batch: several tools in one call -- pure unit tests, no SolidWorks needed."""

import asyncio

from solidworks_mcp import server


def _run(coro):
    return asyncio.run(coro)


def _fake_tools(monkeypatch, calls, fail_at=None):
    async def set_dimension(dimension_name, value_mm):
        calls.append(("set_dimension", dimension_name, value_mm))
        if fail_at == "set_dimension":
            return {"ok": False, "error": "no such dimension"}
        return {"ok": True, "dimension": dimension_name, "points_mm": [[0, 0]],
                "mass_properties": {"volume_mm3": 10.0, "mass_kg": 1.0,
                                    "bounding_box_mm": {"min_mm": [0, 0, 0], "max_mm": [1, 1, 1]}}}

    async def save_part(path=None):
        calls.append(("save_part", path))
        return {"ok": True, "path": path}

    async def list_documents():
        return {"ok": True, "documents": ["A.SLDPRT"]}

    monkeypatch.setattr(server, "set_dimension", set_dimension)
    monkeypatch.setattr(server, "save_part", save_part)
    monkeypatch.setattr(server, "_call", lambda fn: list_documents())


def test_runs_steps_in_order_and_compacts_all_but_the_last(monkeypatch):
    calls = []
    _fake_tools(monkeypatch, calls)
    out = _run(server.batch([
        {"tool": "set_dimension", "args": {"dimension_name": "D1@A", "value_mm": 5}},
        {"tool": "set_dimension", "args": {"dimension_name": "D1@B", "value_mm": 6}},
    ]))
    assert out["ok"] and out["steps_run"] == 2
    assert [c[1] for c in calls] == ["D1@A", "D1@B"]
    first, last = out["results"]
    assert first["mass_properties"] == {"volume_mm3": 10.0, "bbox_mm": [[0, 0, 0], [1, 1, 1]]}
    assert "points_mm" not in first
    assert last["mass_properties"]["mass_kg"] == 1.0 and "points_mm" in last


def test_detail_all_keeps_every_result_whole(monkeypatch):
    _fake_tools(monkeypatch, [])
    out = _run(server.batch([{"tool": "set_dimension", "args": {"dimension_name": "D1@A", "value_mm": 5}},
                             {"tool": "save_part"}], detail="all"))
    assert out["results"][0]["mass_properties"]["mass_kg"] == 1.0


def test_stops_at_the_first_failure_and_lists_open_documents(monkeypatch):
    calls = []
    _fake_tools(monkeypatch, calls, fail_at="set_dimension")
    out = _run(server.batch([
        {"tool": "set_dimension", "args": {"dimension_name": "D1@A", "value_mm": 5}},
        {"tool": "save_part", "args": {}},
    ]))
    assert not out["ok"] and out["failed_step"] == 0 and out["steps_run"] == 1
    assert out["error"] == "no such dimension"
    assert out["documents_open"] == ["A.SLDPRT"]
    assert all(c[0] != "save_part" for c in calls)


def test_can_go_on_after_a_failure(monkeypatch):
    calls = []
    _fake_tools(monkeypatch, calls, fail_at="set_dimension")
    out = _run(server.batch([
        {"tool": "set_dimension", "args": {"dimension_name": "D1@A", "value_mm": 5}},
        {"tool": "save_part", "args": {}},
    ], stop_on_error=False))
    assert out["steps_run"] == 2 and out["failed_step"] == 0
    assert calls[-1][0] == "save_part"


def test_refuses_unknown_nested_and_dialog_tools_and_bad_arguments(monkeypatch):
    _fake_tools(monkeypatch, [])
    for name in ("batch", "answer_dialog", "stop_python", "list_dialogs", "no_such_tool", "_call", "main"):
        out = _run(server.batch([{"tool": name}]))
        assert not out["ok"] and "non-batchable" in out["error"], name
    out = _run(server.batch([{"tool": "set_dimension", "args": {"wrong": 1}}]))
    assert not out["ok"] and "set_dimension" in out["error"]
    assert not _run(server.batch([]))["ok"]


def test_every_other_tool_is_batchable():
    tools = {t.name for t in server.mcp._tool_manager.list_tools()}
    assert server._BATCHABLE == (tools | server._FAMILY_TOOLS) - server._NOT_IN_BATCH
    assert "batch" in tools


def test_a_step_held_by_a_dialog_says_so_and_does_not_query_the_busy_worker(monkeypatch):
    import concurrent.futures
    calls = []
    _fake_tools(monkeypatch, calls, fail_at="set_dimension")
    held = concurrent.futures.Future()  # not done: SolidWorks still waits on the dialog
    monkeypatch.setattr(server, "_worker", type("W", (), {"pending": held})())
    monkeypatch.setattr(server, "_call", lambda fn: (_ for _ in ()).throw(AssertionError("queried a busy worker")))
    out = _run(server.batch([
        {"tool": "set_dimension", "args": {"dimension_name": "D1@A", "value_mm": 5}},
        {"tool": "save_part", "args": {}},
    ]))
    assert out["call_on_hold"] and out["failed_step"] == 0 and "steps 1.." in out["next"]
    assert "documents_open" not in out and all(c[0] != "save_part" for c in calls)
