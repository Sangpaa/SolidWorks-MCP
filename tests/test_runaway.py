"""run_python watch, stale links after a restart, and the timeout diagnosis -- no SolidWorks needed."""

import asyncio
import threading
import time
import types

import pytest

from solidworks_mcp import com_worker, session as session_mod
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession


def _script_session(monkeypatch):
    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(ActiveDoc=None)
    s._mod = types.SimpleNamespace(IModelDoc2=object)
    monkeypatch.setattr(s, "_ensure", lambda: s._sw)
    return s


# --- the watch ----------------------------------------------------------------

def test_a_script_that_never_ends_is_stopped_at_its_line(monkeypatch):
    s = _script_session(monkeypatch)
    r = s.run_python("x = 0\nwhile True:\n    x += 1", time_limit_s=0.3)
    assert r["ok"] is False and "ScriptStopped" in r["error"] and "0.3 s" in r["error"]
    assert "line 2" in r["error"] or "line 3" in r["error"]
    assert "_trace_line" not in r["traceback"]


def test_a_script_that_eats_memory_is_stopped(monkeypatch):
    s = _script_session(monkeypatch)
    grown = iter(range(0, 10**12, 50 * 2**20))  # +50 MB at every check
    monkeypatch.setattr(session_mod.procinfo, "private_bytes", lambda: next(grown))
    r = s.run_python("junk = []\nwhile True:\n    junk.append(1)", memory_limit_mb=100)
    assert r["ok"] is False and "memory" in r["error"]


def test_stop_python_stops_a_running_script_from_another_thread(monkeypatch):
    s = _script_session(monkeypatch)
    threading.Timer(0.2, s.stop_python).start()
    began = time.monotonic()
    r = s.run_python("while True:\n    pass", time_limit_s=30)
    assert r["ok"] is False and "stop_python" in r["error"] and time.monotonic() - began < 5


def test_a_stop_left_over_does_not_stop_the_next_script(monkeypatch):
    s = _script_session(monkeypatch)
    s.stop_python()
    assert s.run_python("sum(range(10000))")["result"] == 49995000


def test_the_watch_restores_the_trace_function(monkeypatch):
    import sys
    s = _script_session(monkeypatch)
    before = sys.gettrace()
    s.run_python("1 + 1")
    s.run_python("1 / 0")
    assert sys.gettrace() is before


def test_library_code_is_not_traced(monkeypatch):
    """Only the script's own lines count: a long call into a library is one line."""
    s = _script_session(monkeypatch)
    r = s.run_python("sorted(range(200000), key=lambda v: -v)[0]", time_limit_s=60)
    assert r["ok"] and r["result"] == 199999


# --- a restarted SolidWorks ---------------------------------------------------

def test_the_namespace_is_cleared_when_solidworks_was_reconnected(monkeypatch):
    s = _script_session(monkeypatch)
    s.run_python("cache = {'old': 1}")
    old = s._sw
    s._sw = types.SimpleNamespace(ActiveDoc=None)  # what _reattach_if_gone leaves behind
    r = s.run_python("(sw is session._sw, 'cache' in globals())")
    assert r["result"] == [True, False] and "cleared" in r["notes"][0]
    assert s._py_ns["sw"] is not old


def test_sw_is_refreshed_without_clearing_when_the_link_is_the_same(monkeypatch):
    s = _script_session(monkeypatch)
    s.run_python("cache = 1")
    r = s.run_python("cache")
    assert r["result"] == 1 and "notes" not in r


# --- tools adopt the active document ------------------------------------------

def test_require_model_adopts_the_active_document(monkeypatch):
    s = SolidWorksSession()
    doc = types.SimpleNamespace(GetTitle=lambda: "A.SLDASM", GetType=lambda: 1, IsEditingSelf=lambda: True)
    s._sw = types.SimpleNamespace(ActiveDoc=doc, ActivateDoc3=lambda *a: None)
    s._mod = types.SimpleNamespace(IModelDoc2=object)
    monkeypatch.setattr("solidworks_mcp.session.binding.wrap", lambda obj, cls: obj)
    assert s._require_model() is doc and s._model is doc


def test_require_model_without_any_document_still_says_so(monkeypatch):
    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(ActiveDoc=None)
    s._mod = types.SimpleNamespace(IModelDoc2=object)
    monkeypatch.setattr("solidworks_mcp.session.binding.wrap", lambda obj, cls: obj)
    with pytest.raises(SolidWorksError, match="No active document"):
        s._require_model()


# --- the timeout says who is working ------------------------------------------

class _Worker(com_worker.ComWorker):
    def __init__(self, sw_cpu):
        self._cpu = iter(sw_cpu)
        super().__init__(call_timeout_s=0.6, pid=lambda: 1)

    def _dialogs(self):
        return []

    def _sw_cpu(self):
        return next(self._cpu)


def _timeout_error(worker, fn):
    with pytest.raises(SolidWorksError) as err:
        asyncio.run(worker.call(fn))
    return str(err.value)


def test_a_timeout_in_a_script_loop_blames_the_script_not_solidworks(monkeypatch):
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.05)
    s = _script_session(monkeypatch)
    worker = _Worker([100.0, 100.0])  # SolidWorks idle
    try:
        msg = _timeout_error(worker, lambda: s.run_python("while True:\n    pass", time_limit_s=3))
        assert "not the one working" in msg and "run_python script" in msg and "line" in msg
        assert "0.0 s of CPU" in msg
    finally:
        s.stop_python()
        worker.shutdown()


def test_a_timeout_in_a_com_call_with_solidworks_busy_says_it_is_working(monkeypatch):
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.05)
    release = threading.Event()
    worker = _Worker([100.0, 101.0])  # 1 s of CPU in 0.6 s: working
    monkeypatch.setattr(worker, "where", lambda: ("com", None))
    try:
        msg = _timeout_error(worker, lambda: release.wait(5))
        assert "still working" in msg
    finally:
        release.set()
        worker.shutdown()


def test_a_timeout_in_a_com_call_with_solidworks_idle_says_it_may_hang(monkeypatch):
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.05)
    release = threading.Event()
    worker = _Worker([100.0, 100.0])
    monkeypatch.setattr(worker, "where", lambda: ("com", 7))
    try:
        msg = _timeout_error(worker, lambda: release.wait(5))
        assert "idle" in msg and "may be hung" in msg and "line 7" in msg
    finally:
        release.set()
        worker.shutdown()


def test_where_is_none_for_an_idle_worker():
    worker = _Worker([0.0])
    try:
        time.sleep(0.05)
        assert worker.where() is None
    finally:
        worker.shutdown()


# --- a document closed behind the server's back --------------------------------

def test_a_closed_current_document_is_forgotten(monkeypatch):
    import pythoncom

    class Closed:
        def GetTitle(self):
            raise pythoncom.com_error(-2147417848, "The object invoked has disconnected from its clients.", None, None)

    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(CommandInProgress=False)
    s._model = Closed()
    s._reattach_if_gone()
    assert s._model is None


def test_a_current_document_answering_unknown_interface_is_forgotten():
    import pythoncom

    class Stale:
        def GetTitle(self):
            raise pythoncom.com_error(-2147023179, "The interface is unknown.", None, None)

    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(CommandInProgress=False)
    s._model = Stale()
    s._reattach_if_gone()
    assert s._model is None


def test_a_link_answering_unknown_interface_is_reconnected(monkeypatch):
    import pythoncom

    class StaleSw:
        @property
        def CommandInProgress(self):
            raise pythoncom.com_error(-2147023179, "The interface is unknown.", None, None)

    s = SolidWorksSession()
    s._sw = StaleSw()
    s._model = object()
    calls = []
    monkeypatch.setattr(s, "connect", lambda: calls.append(1))
    s._reattach_if_gone()
    assert calls == [1] and s._model is None


def test_an_open_current_document_is_kept():
    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(CommandInProgress=False)
    doc = types.SimpleNamespace(GetTitle=lambda: "A.SLDPRT")
    s._model = doc
    s._reattach_if_gone()
    assert s._model is doc
