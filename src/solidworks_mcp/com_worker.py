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
import queue
import threading

import pythoncom

from . import dialogs
from .errors import SolidWorksError

# Most SolidWorks API calls finish in well under a second; a generous ceiling
# turns an unattended hang (e.g. an unsuppressed modal dialog) into a readable
# error instead of an infinite wait that wedges the whole server.
DEFAULT_CALL_TIMEOUT_S = 120.0
# While a call runs, SolidWorks' windows are checked this often; a modal dialog
# that stays up DIALOG_GRACE_S fails the call with the dialog's text and buttons.
DIALOG_POLL_S = 0.5
DIALOG_GRACE_S = 2.0


class ComWorker:
    """Runs submitted callables on one dedicated STA thread, one at a time."""

    _STOP = object()

    def __init__(self, call_timeout_s: float = DEFAULT_CALL_TIMEOUT_S, pid=None) -> None:
        self._call_timeout_s = call_timeout_s
        self._pid = pid  # () -> SolidWorks' process id, for the dialog watch
        self.pending = None  # a job left running when its call returned early
        self.pending_dialogs = []
        self._queue: "queue.Queue" = queue.Queue()
        self._ready = threading.Event()
        self._shutting_down = False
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
                try:
                    fut.set_result(fn())
                except BaseException as exc:  # noqa: BLE001 - relay to the caller
                    fut.set_exception(exc)
        finally:
            pythoncom.CoUninitialize()

    def submit(self, fn) -> "concurrent.futures.Future":
        if self._shutting_down:
            raise SolidWorksError("The COM worker is shut down; no new operations are possible.")
        fut: "concurrent.futures.Future" = concurrent.futures.Future()
        self._queue.put((fn, fut))
        return fut

    async def call(self, fn):
        """Submit `fn` to the COM thread and await its result, with a timeout.

        On timeout the COM call is almost always blocked on a modal dialog. We
        cannot force-abort it, so we raise a clear, actionable error rather than
        hang forever. The job, if not yet started, is skipped when dequeued.
        """
        if self.pending is not None and self.pending.done():
            self.pending = None  # finished on its own after its call returned
        if self.pending is not None:
            held = dialogs.describe(self.pending_dialogs) if self.pending_dialogs else "no dialog seen"
            raise SolidWorksError(
                "An earlier call is still on hold in SolidWorks "
                f"({held}). Answer it with answer_dialog(button), or wait for it with answer_dialog(wait_s=...).")
        fut = self.submit(fn)
        return await self.wait(fut, self._call_timeout_s)

    async def wait(self, fut, timeout_s):
        """Await a submitted job. While it runs, watch SolidWorks for a modal
        dialog: a call blocked on one fails within DIALOG_GRACE_S, naming the
        dialog and its buttons, instead of after the whole timeout. The job
        stays pending (`pending`), to finish once the dialog is answered."""
        waiting = asyncio.wrap_future(fut)
        loop_time = asyncio.get_running_loop().time
        began, blocked_since = loop_time(), None
        while True:
            done, _ = await asyncio.wait({waiting}, timeout=DIALOG_POLL_S)
            if done:
                if self.pending is fut:
                    self.pending = None
                return waiting.result()
            now = loop_time()
            blocking = [d for d in self._dialogs() if d["blocking"]]
            if blocking:
                blocked_since = blocked_since or now
                if now - blocked_since >= DIALOG_GRACE_S:
                    self.pending = fut
                    self.pending_dialogs = blocking
                    raise SolidWorksError(
                        "SolidWorks is waiting on a dialog, so the call is on hold: "
                        f"{dialogs.describe(blocking)}. Answer it with answer_dialog(button); "
                        "the call then finishes and answer_dialog returns its result.")
            else:
                blocked_since = None
            if now - began >= timeout_s:
                self.pending, self.pending_dialogs = fut, []
                raise SolidWorksError(
                    f"SolidWorks did not respond within {timeout_s:.0f}s and shows no modal dialog: "
                    "it is still working (a large rebuild or open?). The call keeps running; "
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
