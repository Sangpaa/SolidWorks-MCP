"""SolidWorks' dialogs, read and answered through Win32 instead of COM.

A COM call into SolidWorks blocks for as long as SolidWorks shows a modal
dialog (a rebuild prompt, a missing-reference question, a performance notice
after a slow open). The COM thread can do nothing about it, so everything here
uses only Win32 window calls: it works from any thread while the COM thread is
stuck, and never talks COM.

`find(pid)` lists the dialogs of the SolidWorks process: title, texts, buttons,
and whether SolidWorks' main window is disabled (the dialog is modal and blocks
every API call). `click(pid, button)` presses a button by its caption.

Dialogs of SolidWorks' helper processes are listed too, named by `process`.
The Simulation solver (STAR.exe) reports "no load applied" and the like in a
message box of its own: SolidWorks' window stays enabled, but the call that
started the analysis waits until someone answers it. Such a message box (it has
buttons and no progress bar, unlike the solver's status window) counts as
blocking.
"""

import time

from . import procinfo

try:  # Windows only; elsewhere the functions report nothing
    import win32api
    import win32con
    import win32gui
    import win32process
except ImportError:  # pragma: no cover - non-Windows
    win32gui = None

DIALOG_CLASS = "#32770"
HELPER_REFRESH_S = 5.0  # how long the list of helper processes is reused
_helpers = {"pid": None, "at": 0.0, "pids": []}


def _children(hwnd):
    out = []
    try:
        win32gui.EnumChildWindows(hwnd, lambda h, _: out.append(h) or True, None)
    except win32gui.error:
        pass
    return out


def _windows(pid):
    out = []

    def collect(hwnd, _):
        try:
            if win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                out.append(hwnd)
        except win32gui.error:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return out


def _text(hwnd):
    """A control's text, also for Edit controls of another process, whose text
    GetWindowText does not read."""
    text = win32gui.GetWindowText(hwnd)
    if text or win32gui.GetClassName(hwnd) != "Edit":
        return text
    try:
        import ctypes
        n = win32gui.SendMessage(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
        if not n:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        ctypes.windll.user32.SendMessageW(hwnd, win32con.WM_GETTEXT, n + 1, buf)
        return buf.value
    except Exception:  # noqa: BLE001 - a missing text never breaks the watch
        return ""


def helper_pids(pid):
    """SolidWorks' helper processes, refreshed every HELPER_REFRESH_S."""
    now = time.monotonic()
    if _helpers["pid"] != pid or now - _helpers["at"] > HELPER_REFRESH_S:
        _helpers.update(pid=pid, at=now, pids=procinfo.helper_pids(pid))
    return _helpers["pids"]


def is_message_box(child_classes, buttons):
    """A helper's dialog that waits for an answer: it has buttons and is not a
    progress/status window (those carry a progress bar)."""
    return bool(buttons) and "msctls_progress32" not in child_classes


def _main_window(pid, windows):
    """SolidWorks' frame: the visible top-level window whose title names it."""
    for hwnd in windows:
        if win32gui.IsWindowVisible(hwnd) and "SOLIDWORKS" in win32gui.GetWindowText(hwnd).upper() \
                and win32gui.GetClassName(hwnd) != DIALOG_CLASS:
            return hwnd
    return None


def _dialogs_of(pid, blocking, process=None):
    found = []
    for hwnd in _windows(pid):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) != DIALOG_CLASS:
            continue
        texts, buttons, classes = [], [], set()
        for child in _children(hwnd):
            classes.add(win32gui.GetClassName(child))
            if not win32gui.IsWindowVisible(child):
                continue
            caption = _text(child).strip()
            if not caption:
                continue
            if win32gui.GetClassName(child) == "Button":
                buttons.append(caption.replace("&", ""))
            else:
                texts.append(" ".join(caption.split()))
        if process is None:
            held = bool(blocking and win32gui.IsWindowEnabled(hwnd))
        else:
            held = is_message_box(classes, buttons) and bool(win32gui.IsWindowEnabled(hwnd))
        row = {"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "text": " | ".join(dict.fromkeys(texts)),
               "buttons": buttons, "blocking": held}
        if process is not None:
            row["process"] = process
        found.append(row)
    return found


def find(pid):
    """The visible dialogs of process `pid` and of its helper processes, newest
    first in window order.

    Each: {hwnd, title, text, buttons, blocking}, plus `process` (the exe name)
    for a helper's dialog. `blocking` is True when SolidWorks' main window is
    disabled, i.e. a modal dialog holds every API call, or when a helper shows
    a message box that the call it serves waits on.
    """
    if win32gui is None or not pid:
        return []
    windows = _windows(pid)
    main = _main_window(pid, windows)
    blocking = main is not None and not win32gui.IsWindowEnabled(main)
    found = _dialogs_of(pid, blocking)
    names = {p: exe for p, _, exe in procinfo.processes()} if helper_pids(pid) else {}
    for helper in helper_pids(pid):
        try:
            found += _dialogs_of(helper, False, names.get(helper, str(helper)))
        except Exception:  # noqa: BLE001 - a helper that just exited
            continue
    return found


def describe(dialogs):
    """One line per dialog, for an error message."""
    return "; ".join(f"{d['process'] + ' ' if d.get('process') else ''}'{d['title'] or '(untitled)'}': "
                     f"{d['text'][:300] or '(no text)'} "
                     f"[buttons: {', '.join(d['buttons']) or 'none'}]" for d in dialogs)


def click(pid, button, hwnd=None, wait_s=3.0):
    """Press the button captioned `button` (without '&', case-insensitive) on a
    dialog of `pid` (the one `hwnd` names, else the first that has it). Returns
    the dialog it pressed it on, or raises LookupError naming what there is."""
    want = button.replace("&", "").strip().lower()
    dialogs = [d for d in find(pid) if hwnd is None or d["hwnd"] == hwnd]
    for dialog in dialogs:
        for child in _children(dialog["hwnd"]):
            if win32gui.GetClassName(child) == "Button" and win32gui.IsWindowVisible(child) and \
                    win32gui.GetWindowText(child).replace("&", "").strip().lower() == want:
                win32api.PostMessage(child, win32con.BM_CLICK, 0, 0)
                end = time.monotonic() + wait_s
                while time.monotonic() < end and win32gui.IsWindow(dialog["hwnd"]) \
                        and win32gui.IsWindowVisible(dialog["hwnd"]):
                    time.sleep(0.1)
                dialog["closed"] = not (win32gui.IsWindow(dialog["hwnd"]) and win32gui.IsWindowVisible(dialog["hwnd"]))
                return dialog
    raise LookupError(f"No dialog with a '{button}' button. Open dialogs: {describe(dialogs) or 'none'}.")
