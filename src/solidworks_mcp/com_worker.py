"""Single-threaded COM execution for SolidWorks.

COM is single-threaded-apartment (STA) and thread-affine: every call must run on
the same thread that CoInitialized the apartment and connected to SolidWorks.
The MCP server runs on an asyncio event loop, and tool handlers may be scheduled
in ways that make "just call it inline" unsafe over time. So we pin ALL COM work
to one dedicated thread and have handlers submit callables to it.

This is how the kickoff principle "one COM session, single-threaded" is actively
enforced inside an async server -- it does not happen by itself.

The worker blocks on a queue (event-driven, no polling) and runs one job at a
time, which also serialises calls exactly as the stateful SolidWorks API wants.

Design constraints to be aware of:
- Non-pumping STA: the loop only blocks on the queue; it never calls
  PumpWaitingMessages. That is fine for a purely outbound, out-of-process client
  that registers NO COM event sinks (the current usage). Do not register event
  sinks on this thread without adding a message pump.
- No in-flight cancellation: a COM call cannot be force-aborted once started, so
  `call` enforces a timeout on the *await* (surfacing a readable error) but the
  worker thread itself stays on the blocked call until SolidWorks returns.
"""

import asyncio
import concurrent.futures
import os
import queue
import sys
import threading

import pythoncom

from . import dialogs, procinfo
from .errors import SolidWorksError

# Most SolidWorks API calls finish in well under a second; a generous ceiling
# turns an unattended hang (e.g. an unsuppressed modal dialog) into a readable
# error instead of an infinite wait that wedges the whole server.
DEFAULT_CALL_TIMEOUT_S = 120.0
# While a call runs, SolidWorks' windows are checked this often; a modal dialog
# that stays up DIALOG_GRACE_S fails the call with the dialog's text and buttons.
DIALOG_POLL_S = 0.5
DIALOG_GRACE_S = 2.0
# SolidWorks counts as working on a call when it used at least this share of
# one core while the call waited; below it, it sat idle.
SW_BUSY_CPU_SHARE = 0.05
SCRIPT_FILENAME = "<run_python>"


class ComWorker:
    """Runs submitted callables on one dedicated STA thread, one at a time."""

    _STOP = object()
    PENDING = object()  # the caller must collect this job with answer_dialog

    def __init__(self, call_timeout_s: float = DEFAULT_CALL_TIMEOUT_S, pid=None) -> None:
        self._call_timeout_s = call_timeout_s
        self._pid = pid  # () -> SolidWorks' process id, for the dialog watch
        self.pending = None  # a job left running when its call returned early
        self._collect = None  # a pending result promised to the caller, even once done
        self.pending_dialogs = []
        self._queue: "queue.Queue" = queue.Queue()
        self._ready = threading.Event()
        self._shutting_down = False
        self._busy = False  # running a job (not waiting on the queue)
        self._thread = threading.Thread(target=self._run, name="solidworks-com", daemon=True)
        self._thread.start()
        self._ready.wait()  # block until the apartment is initialised

    def _run(self) -> None:
        pythoncom.CoInitialize()  # STA for this thread
        self._ready.set()
        try:
            while True:
                job = self._queue.get()
                if job is self._STOP:
                    break
                fn, fut = job
                if not fut.set_running_or_notify_cancel():
                    continue  # awaiter timed out / gave up before we started this job
                self._busy = True
                try:
                    fut.set_result(fn())
                except BaseException as exc:  # noqa: BLE001 - relay to the caller
                    fut.set_exception(exc)
                finally:
                    self._busy = False
        finally:
            pythoncom.CoUninitialize()

    def submit(self, fn) -> "concurrent.futures.Future":
        if self._shutting_down:
            raise SolidWorksError("The COM worker is shut down; no new operations are possible.")
        fut: "concurrent.futures.Future" = concurrent.futures.Future()
        self._queue.put((fn, fut))
        return fut

    async def call(self, fn, *, allow_pending=False):
        """Submit `fn` to the COM thread and await its result, with a timeout.

        An unusually long job can opt into bounded waits. PENDING promises
        that the original future will remain available until collected.
        Modal dialogs and actual tool failures still raise immediately.
        """
        if self.pending is not None and self.pending.done() and self.pending is not self._collect:
            self.pending = None  # finished on its own after its call returned
        if self.pending is not None:
            if self.pending is self._collect and not self.pending_dialogs:
                raise SolidWorksError("Collect the previous call with answer_dialog(wait_s=60) before starting another.")
            held = dialogs.describe(self.pending_dialogs) if self.pending_dialogs else "no dialog seen"
            raise SolidWorksError(
                "An earlier call is still on hold in SolidWorks "
                f"({held}). Answer it with answer_dialog(button), or wait for it with answer_dialog(wait_s=...).")
        fut = self.submit(fn)
        return await self.wait(fut, self._call_timeout_s, allow_pending=allow_pending)

    async def wait(self, fut, timeout_s, *, allow_pending=False):
        """Await a submitted job. While it runs, watch SolidWorks for a modal
        dialog: a call blocked on one fails within DIALOG_GRACE_S, naming the
        dialog and its buttons, instead of after the whole timeout. The job
        stays pending (`pending`), to finish once the dialog is answered."""
        # An explicit long wait can outlive the MCP transport (300 s). Return
        # control in bounded slices without cancelling or resubmitting the job.
        if self.pending is fut and timeout_s > DEFAULT_CALL_TIMEOUT_S:
            timeout_s, allow_pending = DEFAULT_CALL_TIMEOUT_S, True
        waiting = asyncio.wrap_future(fut)
        if allow_pending or fut is self._collect:
            # Each wait has its own asyncio wrapper. Consume its exception
            # even after a handoff. The underlying future still re-raises it.
            waiting.add_done_callback(lambda w: None if w.cancelled() else w.exception())
        loop_time = asyncio.get_running_loop().time
        began, blocked_since = loop_time(), None
        sw_cpu_began = self._sw_cpu()
        samples = []  # where the COM thread was at each poll
        while True:
            done, _ = await asyncio.wait({waiting}, timeout=DIALOG_POLL_S)
            if done:
                if self.pending is fut:
                    self.pending = self._collect = None
                    self.pending_dialogs = []
                return waiting.result()
            now = loop_time()
            samples.append(self.where())
            blocking = [d for d in self._dialogs() if d["blocking"]]
            if blocking:
                blocked_since = blocked_since or now
                if now - blocked_since >= DIALOG_GRACE_S:
                    self.pending = fut
                    self.pending_dialogs = blocking
                    if allow_pending:
                        self._collect = fut
                    raise SolidWorksError(
                        "SolidWorks is waiting on a dialog, so the call is on hold: "
                        f"{dialogs.describe(blocking)}. Answer it with answer_dialog(button); "
                        "the call then finishes and answer_dialog returns its result.")
            else:
                blocked_since = None
            if now - began >= timeout_s:
                self.pending, self.pending_dialogs = fut, []
                if allow_pending or fut is self._collect:
                    self._collect = fut
                    return self.PENDING
                raise SolidWorksError(self._timeout_message(timeout_s, now - began, sw_cpu_began, samples))

    # --- what a call that outlived its timeout is doing -----------------------

    def _sw_cpu(self):
        try:
            return procinfo.cpu_seconds(self._pid() if self._pid else None)
        except Exception:  # noqa: BLE001 - diagnostics only
            return None

    def where(self):
        """Where the COM thread is now: ('script', line) inside run_python's own
        code, ('com', line) inside a COM call (line: the script line that made
        it, if any), ('python', None) elsewhere in the server, or None when idle."""
        frame = sys._current_frames().get(self._thread.ident)
        if frame is None or not self._busy:
            return None
        innermost, script_line = frame, None
        while frame is not None:
            if frame.f_code.co_filename == SCRIPT_FILENAME and script_line is None:
                script_line = frame.f_lineno
            frame = frame.f_back
        name = os.path.normcase(innermost.f_code.co_filename)
        in_com = ("win32com" in name or "pythoncom" in name or "gen_py" in name
                  or innermost.f_code.co_name in ("InvokeTypes", "_ApplyTypes_", "Invoke"))
        if in_com:
            return "com", script_line
        return ("script", script_line) if script_line is not None else ("python", None)

    def _timeout_message(self, timeout_s, waited_s, sw_cpu_began, samples=()) -> str:
        """Say who is working: SolidWorks, the run_python script, or nobody.

        The COM thread's place is sampled at every poll; a script that loops over
        COM calls is in a COM call at some samples and in its own code at others,
        so the shares, not the last sample, decide."""
        sw_cpu_now = self._sw_cpu()
        used = None if sw_cpu_began is None or sw_cpu_now is None else max(0.0, sw_cpu_now - sw_cpu_began)
        cpu = "" if used is None else f" SolidWorks used {used:.1f} s of CPU in the {waited_s:.0f} s waited."
        seen = [p for p in samples if p] or [p for p in [self.where()] if p]
        share = {kind: sum(p[0] == kind for p in seen) / len(seen) for kind in ("script", "com", "python")} if seen else {}
        lines = sorted({p[1] for p in seen if p[1] is not None})
        at = f" (line {lines[-1]})" if len(lines) == 1 else (f" (lines {lines[0]}..{lines[-1]})" if lines else "")
        sw_idle = used is not None and used < SW_BUSY_CPU_SHARE * waited_s
        stop = "stop_python stops a script; else restart the server."
        if share.get("script", 0) >= 0.5 or (share.get("script", 0) > 0 and sw_idle):
            return (f"The call did not finish within {timeout_s:.0f}s, but SolidWorks is not the one working: "
                    f"the server is running the run_python script{at} in Python "
                    f"({share['script']:.0%} of the samples).{cpu} A loop that never ends? {stop}")
        if share.get("python", 0) >= 0.5:
            return (f"The call did not finish within {timeout_s:.0f}s: the server is busy in its own Python code, "
                    f"not waiting on SolidWorks.{cpu} Restart the server if it never finishes.")
        if sw_idle:
            return (f"The call is waiting on SolidWorks{at}, which did not respond within {timeout_s:.0f}s, "
                    f"shows no modal dialog and is idle:{cpu} it may be hung, or waiting on a helper process "
                    "(a Simulation solver without a mesh or load does not return). answer_dialog(wait_s=...) "
                    "keeps waiting; restart SolidWorks if it stays idle.")
        return (f"SolidWorks did not respond within {timeout_s:.0f}s{at} and shows no modal dialog: "
                f"it is still working (a large rebuild or open?).{cpu} The call keeps running; "
                "answer_dialog(wait_s=...) waits for it, or restart the server if it never finishes.")

    def _dialogs(self):
        try:
            return dialogs.find(self._pid() if self._pid else None)
        except Exception:  # noqa: BLE001 - watching must never break a call
            return []

    def shutdown(self) -> None:
        self._shutting_down = True
        self._queue.put(self._STOP)
        self._thread.join(timeout=5)
