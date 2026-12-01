"""Pure unit tests for the speed-ups and the dialog watch -- no SolidWorks needed."""

import asyncio
import concurrent.futures
import types

import pythoncom
import pytest

from solidworks_mcp import binding, com_worker, dialogs
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession, _jsonable


# --- binding: returned objects are wrapped without extra round trips --------

class _Typed:
    def __init__(self, oleobj):
        self.oleobj = oleobj


def _module_with(classes):
    return types.SimpleNamespace(CLSIDToClassMap=classes, Dispatch=None)


def test_typed_results_go_straight_to_their_generated_class(monkeypatch):
    mod = _module_with({"{TYPED}": _Typed})
    monkeypatch.setattr(binding, "_PyIDispatch", object)  # any object counts as a raw dispatch
    binding._speed_up_returns(mod)
    raw = object()
    wrapped = mod.Dispatch(raw, "FirstFeature", "{TYPED}")
    assert isinstance(wrapped, _Typed) and wrapped.oleobj is raw


def test_untyped_results_become_dumb_dispatches_without_asking_for_type_info(monkeypatch):
    made = []
    mod = _module_with({})
    monkeypatch.setattr(binding, "_PyIDispatch", object)
    monkeypatch.setattr(binding.win32com.client.dynamic, "DumbDispatch",
                        lambda ob, name=None: made.append((ob, name)) or "dumb")
    monkeypatch.setattr(binding.win32com.client, "Dispatch",
                        lambda *a, **k: pytest.fail("the slow path asks SolidWorks for type info"))
    binding._speed_up_returns(mod)
    raw = object()
    assert mod.Dispatch(raw, "GetNextFeature", None) == "dumb"
    assert made == [(raw, "GetNextFeature")]


def test_a_stand_in_module_without_class_map_is_left_alone():
    mod = types.SimpleNamespace(Dispatch="original")
    binding._speed_up_returns(mod)
    assert mod.Dispatch == "original"


def test_wrap_returns_an_object_of_the_same_interface_as_is():
    obj = _Typed(object())
    assert binding.wrap(obj, _Typed) is obj


# --- run_guarded: read-only tools skip the history snapshot -----------------

def _guarded_session(monkeypatch):
    s = SolidWorksSession()
    calls = []
    monkeypatch.setattr(s, "_reattach_if_gone", lambda: None)
    monkeypatch.setattr(s, "_command_in_progress", lambda flag: calls.append(("cip", flag)))
    monkeypatch.setattr(s, "_history_snapshot", lambda: calls.append("snapshot") or None)
    return s, calls


def test_read_only_tools_take_no_history_snapshot(monkeypatch):
    s, calls = _guarded_session(monkeypatch)

    def list_faces():
        return {"ok": True}

    assert s.run_guarded(list_faces) == {"ok": True}
    assert "snapshot" not in calls


def test_modelling_tools_snapshot_after_command_in_progress_is_set(monkeypatch):
    s, calls = _guarded_session(monkeypatch)

    def add_box():
        return {"ok": True}

    s.run_guarded(add_box)
    assert calls.index(("cip", True)) < calls.index("snapshot")


# --- run_python -------------------------------------------------------------

def _script_session(monkeypatch):
    s = SolidWorksSession()
    s._sw = types.SimpleNamespace(ActiveDoc=None)
    s._mod = types.SimpleNamespace(IModelDoc2=object)
    monkeypatch.setattr(s, "_ensure", lambda: s._sw)
    return s


def test_run_python_returns_the_last_expression_and_prints(monkeypatch):
    s = _script_session(monkeypatch)
    r = s.run_python("x = 20\nprint('hi')\nx + 1")
    assert r == {"ok": True, "result": 21, "stdout": "hi\n"}


def test_run_python_keeps_its_namespace_between_calls(monkeypatch):
    s = _script_session(monkeypatch)
    s.run_python("cache = {'a': 1}")
    assert s.run_python("cache['a']")["result"] == 1


def test_run_python_adopts_the_active_document(monkeypatch):
    s = _script_session(monkeypatch)
    active = object()
    s._sw.ActiveDoc = active
    monkeypatch.setattr("solidworks_mcp.session.binding.wrap", lambda obj, cls: obj)
    assert s.run_python("model is session._model")["result"] is True
    assert s._model is active


def test_run_python_reports_a_failure_with_its_traceback(monkeypatch):
    s = _script_session(monkeypatch)
    r = s.run_python("1 / 0")
    assert r["ok"] is False and "ZeroDivisionError" in r["error"] and "<run_python>" in r["traceback"]


def test_jsonable_turns_unknown_objects_into_their_repr():
    class Com:
        def __repr__(self):
            return "<COM>"
    assert _jsonable({"a": (1, Com())}) == {"a": [1, "<COM>"]}


# --- the dialog watch -------------------------------------------------------

def test_describe_names_title_text_and_buttons():
    text = dialogs.describe([{"title": "SOLIDWORKS", "text": "Rebuild now?", "buttons": ["Rebuild", "Don't Rebuild"]}])
    assert "Rebuild now?" in text and "Don't Rebuild" in text


class _Worker(com_worker.ComWorker):
    """A worker whose 'SolidWorks' shows the dialogs the test sets."""

    def __init__(self, shown):
        self._shown = shown
        super().__init__(call_timeout_s=30, pid=lambda: 1)

    def _dialogs(self):
        return self._shown


def test_a_call_blocked_by_a_modal_dialog_fails_fast_naming_it(monkeypatch):
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.05)
    monkeypatch.setattr(com_worker, "DIALOG_GRACE_S", 0.2)
    release = concurrent.futures.Future()
    worker = _Worker([{"title": "SOLIDWORKS", "text": "Rebuild?", "buttons": ["OK"], "blocking": True}])
    try:
        with pytest.raises(SolidWorksError, match="waiting on a dialog.*Rebuild"):
            asyncio.run(worker.call(lambda: release.result(5)))
        assert worker.pending is not None and not worker.pending.done()
        with pytest.raises(SolidWorksError, match="still on hold"):
            asyncio.run(worker.call(lambda: 1))
        release.set_result("done")  # the dialog is answered: the held call finishes
        assert asyncio.run(worker.wait(worker.pending, 5)) == "done"
        assert worker.pending is None
    finally:
        release.done() or release.set_result(None)
        worker.shutdown()


def test_a_non_modal_dialog_does_not_stop_a_call(monkeypatch):
    monkeypatch.setattr(com_worker, "DIALOG_POLL_S", 0.05)
    monkeypatch.setattr(com_worker, "DIALOG_GRACE_S", 0.1)
    worker = _Worker([{"title": "Performance", "text": "", "buttons": ["Close"], "blocking": False}])
    try:
        import time
        assert asyncio.run(worker.call(lambda: time.sleep(0.4) or "ok")) == "ok"
    finally:
        worker.shutdown()


# --- measure_distance: pairs of parts, nearest boxes first ------------------

def test_box_gap_is_zero_for_overlapping_boxes_and_euclidean_apart():
    a = {"min_mm": [0, 0, 0], "max_mm": [10, 10, 10]}
    assert SolidWorksSession._box_gap_mm(a, {"min_mm": [5, 5, 5], "max_mm": [20, 20, 20]}) == 0.0
    gap = SolidWorksSession._box_gap_mm(a, {"min_mm": [13, 14, 0], "max_mm": [20, 20, 10]})
    assert gap == pytest.approx(5.0, abs=2e-3)


def test_distance_between_stops_once_no_pair_can_come_closer(monkeypatch):
    s = SolidWorksSession()
    boxes = {"a1": ([0, 0, 0], [1, 1, 1]), "b1": ([2, 0, 0], [3, 1, 1]), "b2": ([50, 0, 0], [51, 1, 1])}
    measured = []
    monkeypatch.setattr(s, "_solid_parts", lambda comp: comp.parts)
    monkeypatch.setattr(s, "_part_box", lambda p: {"min_mm": boxes[p][0], "max_mm": boxes[p][1]})
    monkeypatch.setattr(s, "_measured_apart", lambda a, b: measured.append(b) or {"b1": 0.001, "b2": 0.049}[b])
    first = types.SimpleNamespace(Name2="A", parts=["a1"])
    second = types.SimpleNamespace(Name2="B", parts=["b2", "b1"])
    r = s._distance_between(first, second)
    assert r["distance_mm"] == pytest.approx(1.0) and measured == ["b1"]


# --- tight boxes: extreme points only where a body can reach the side -------

class _Body:
    """A box-shaped body whose extreme point is a corner; counts the calls."""

    calls = 0

    def __init__(self, lo, hi):
        self.lo, self.hi = lo, hi

    def GetBodyBox(self):
        return (*self.lo, *self.hi)

    def GetExtremePoint(self, x, y, z):
        _Body.calls += 1
        return tuple(h if d > 0 else l for l, h, d in zip(self.lo, self.hi, (x, y, z)))


def test_tight_box_matches_every_body_and_measures_few(monkeypatch):
    import random
    rng = random.Random(1)
    bodies = []
    for _ in range(200):
        lo = [rng.uniform(-1, 1) for _ in range(3)]
        bodies.append(_Body(lo, [c + rng.uniform(0.01, 0.2) for c in lo]))
    s = SolidWorksSession()
    identity = ([[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0.5, -0.25, 2.0], 1.0)
    monkeypatch.setattr(s, "_solid_bodies", lambda part: [part])
    monkeypatch.setattr(s, "_frame", lambda part: identity)
    _Body.calls = 0
    box = s._tight_box(bodies)
    shift = identity[1]
    want_lo = [min(b.lo[a] for b in bodies) + shift[a] for a in range(3)]
    want_hi = [max(b.hi[a] for b in bodies) + shift[a] for a in range(3)]
    assert box["min_mm"] == pytest.approx([1000 * v for v in want_lo], abs=1e-3)
    assert box["max_mm"] == pytest.approx([1000 * v for v in want_hi], abs=1e-3)
    assert _Body.calls < 60  # not 6 per body (1200)


def test_tight_box_of_nothing_is_none(monkeypatch):
    s = SolidWorksSession()
    monkeypatch.setattr(s, "_solid_bodies", lambda part: [])
    assert s._tight_box(["empty"]) is None


# --- no QueryInterface for objects that answer every call on their IDispatch --

class IComponent2:  # named like the generated class it stands in for
    def __init__(self, oleobj):
        raise AssertionError("QueryInterface path taken")


class IAssemblyDoc:
    def __init__(self, oleobj):
        self.queried = oleobj


def test_a_component_is_wrapped_without_query_interface(monkeypatch):
    monkeypatch.setattr(binding, "_PyIDispatch", object)
    monkeypatch.setattr(binding, "_ALWAYS_QI", False)
    raw = object()
    wrapped = binding.wrap(raw, IComponent2)
    assert type(wrapped) is IComponent2 and wrapped._oleobj_ is raw


def test_a_document_is_always_query_interfaced(monkeypatch):
    """IModelDoc2 / IPartDoc / IAssemblyDoc share dispids with different meanings."""
    monkeypatch.setattr(binding, "_PyIDispatch", object)
    monkeypatch.setattr(binding, "_ALWAYS_QI", False)
    raw = object()
    assert binding.wrap(raw, IAssemblyDoc).queried is raw
    assert not {"IModelDoc2", "IPartDoc", "IAssemblyDoc", "IDrawingDoc"} & binding.NO_QI_INTERFACES


def test_always_qi_switch_restores_query_interface(monkeypatch):
    monkeypatch.setattr(binding, "_PyIDispatch", object)
    monkeypatch.setattr(binding, "_ALWAYS_QI", True)
    with pytest.raises(AssertionError, match="QueryInterface path taken"):
        binding.wrap(object(), IComponent2)


def test_properties_and_arrays_wrap_their_results_the_fast_way(monkeypatch):
    """Transform2-like properties and GetFaces-like arrays go through
    _get_good_object_; it must not reach win32com's slow Dispatch."""
    import win32com.client

    class Generated(win32com.client.DispatchBaseClass):
        CLSID = "{G}"

    mod = types.SimpleNamespace(CLSIDToClassMap={"{G}": Generated, "{T}": _Typed}, Dispatch=None)
    class Raw:
        pass

    monkeypatch.setattr(binding, "_PyIDispatch", Raw)
    monkeypatch.setattr(binding.win32com.client, "Dispatch",
                        lambda *a, **k: pytest.fail("slow Dispatch reached"))
    monkeypatch.setattr(binding.win32com.client.dynamic, "DumbDispatch", lambda ob, name=None: ("dumb", ob))
    binding._speed_up_returns(mod)
    inst = Generated.__new__(Generated)
    a, b = Raw(), Raw()
    out = inst._get_good_object_((a, b), "GetFaces", None)
    assert out == (("dumb", a), ("dumb", b))
    typed = inst._get_good_object_(a, "Transform2", "{T}")
    assert isinstance(typed, _Typed) and typed.oleobj is a
    assert inst._get_good_object_(None) is None and inst._get_good_object_(5) == 5


# --- helper processes (Simulation solver) -----------------------------------

def test_a_helper_message_box_blocks_but_its_status_window_does_not():
    # STAR.exe's "no load applied" box vs. its solver progress window
    assert dialogs.is_message_box({"Static", "Edit", "Button"}, ["확인"])
    assert not dialogs.is_message_box({"Static", "Button", "msctls_progress32"}, ["일시 정지", "취소"])
    assert not dialogs.is_message_box({"Static"}, [])


def test_helper_pids_finds_descendants_and_processes_from_the_install_folder():
    table = [(10, 1, "SLDWORKS.exe"), (20, 10, "cwanalysisproc.exe"), (30, 20, "conhost.exe"),
             (40, 777, "STAR.exe"), (50, 1, "chrome.exe")]
    paths = {10: r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe",
             40: r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\Simulation\STAR.exe",
             50: r"C:\Program Files\Google\Chrome\chrome.exe"}
    from solidworks_mcp import procinfo
    assert procinfo.helper_pids(10, table, paths.get) == [20, 30, 40]
    assert procinfo.helper_pids(None, table, paths.get) == []


def test_describe_names_the_helper_process():
    text = dialogs.describe([{"title": "Simulation", "text": "No load applied", "buttons": ["OK"],
                              "process": "STAR.exe"}])
    assert text.startswith("STAR.exe 'Simulation'") and "No load applied" in text
