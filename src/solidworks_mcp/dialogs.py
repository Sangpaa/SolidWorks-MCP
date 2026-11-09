"""SolidWorks' dialogs, read and answered through Win32 instead of COM.

A COM call into SolidWorks blocks for as long as SolidWorks shows a modal
dialog (a rebuild prompt, a missing-reference question, a performance notice
after a slow open). The COM thread can do nothing about it, so everything here
uses only Win32 window calls: it works from any thread while the COM thread is
stuck, and never talks COM.

`find(pid)` lists the dialogs of the SolidWorks process: title, texts, buttons,
and whether SolidWorks' main window is disabled (the dialog is modal and blocks
every API call). `click(pid, button)` presses a button by its caption.
"""

import time

try:  # Windows only; elsewhere the functions report nothing
    import win32api
    import win32con
    import win32gui
    import win32process
except ImportError:  # pragma: no cover - non-Windows
    win32gui = None

DIALOG_CLASS = "#32770"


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


def _main_window(pid, windows):
    """SolidWorks' frame: the visible top-level window whose title names it."""
    for hwnd in windows:
        if win32gui.IsWindowVisible(hwnd) and "SOLIDWORKS" in win32gui.GetWindowText(hwnd).upper() \
                and win32gui.GetClassName(hwnd) != DIALOG_CLASS:
            return hwnd
    return None


def find(pid):
    """The visible dialogs of process `pid`, newest first in window order.

    Each: {hwnd, title, text, buttons, blocking}. `blocking` is True when
    SolidWorks' main window is disabled, i.e. a modal dialog holds every API call.
    """
    if win32gui is None or not pid:
        return []
    windows = _windows(pid)
    main = _main_window(pid, windows)
    blocking = main is not None and not win32gui.IsWindowEnabled(main)
    found = []
    for hwnd in windows:
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) != DIALOG_CLASS:
            continue
        texts, buttons = [], []
        for child in _children(hwnd):
            if not win32gui.IsWindowVisible(child):
                continue
            caption = win32gui.GetWindowText(child).strip()
            if not caption:
                continue
            if win32gui.GetClassName(child) == "Button":
                buttons.append(caption.replace("&", ""))
            else:
                texts.append(" ".join(caption.split()))
        found.append({"hwnd": hwnd, "title": win32gui.GetWindowText(hwnd), "text": " | ".join(texts),
                      "buttons": buttons, "blocking": bool(blocking and win32gui.IsWindowEnabled(hwnd))})
    return found


def describe(dialogs):
    """One line per dialog, for an error message."""
    return "; ".join(f"'{d['title'] or '(untitled)'}': {d['text'][:300] or '(no text)'} "
                     f"[buttons: {', '.join(d['buttons']) or 'none'}]" for d in dialogs)


def click(pid, button, hwnd=None, wait_s=3.0):
    """Press the button captioned `button` (without '&', case-insensitive) on a
    dialog of `pid` (the one `hwnd` names, else the first that has it). Returns
    the dialog it pressed it on, or raises LookupError naming what there is."""
    want = button.replace("&", "").strip().lower()
    dialogs = [d for d in find(pid) if hwnd is None or d["hwnd"] == hwnd]
    for dialog in dialogs:
        for child in _children(dialog["hwnd"]):
            if win32gui.GetClassName(child) == "Button" and \
                    win32gui.GetWindowText(child).replace("&", "").strip().lower() == want:
                win32api.PostMessage(child, win32con.BM_CLICK, 0, 0)
                end = time.monotonic() + wait_s
                while time.monotonic() < end and win32gui.IsWindow(dialog["hwnd"]) \
                        and win32gui.IsWindowVisible(dialog["hwnd"]):
                    time.sleep(0.1)
                dialog["closed"] = not (win32gui.IsWindow(dialog["hwnd"]) and win32gui.IsWindowVisible(dialog["hwnd"]))
                return dialog
    raise LookupError(f"No dialog with a '{button}' button. Open dialogs: {describe(dialogs) or 'none'}.")
