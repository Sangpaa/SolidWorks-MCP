"""How many document windows the tools may have open in SolidWorks at once.

The limit counts visible documents only. The parts an open assembly loads are
hidden documents: they close with the assembly and cannot be closed alone, so
they do not count. A tool that would open one more window past the limit is
refused with a list of the open ones; nothing is closed for the user, because
CloseDoc never asks and unsaved changes would be lost.

SOLIDWORKS_MCP_MAX_OPEN_DOCUMENTS sets the limit (default 8); 0 turns it off.
"""

import os

ENV = "SOLIDWORKS_MCP_MAX_OPEN_DOCUMENTS"
DEFAULT_LIMIT = 8


def limit_from_env(environ=None) -> int:
    """The limit set in the environment, DEFAULT_LIMIT when unset; 0 means off."""
    raw = str((os.environ if environ is None else environ).get(ENV, "")).strip()
    if not raw:
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{ENV} must be a whole number of documents (0 turns the limit off), not {raw!r}.") from None
    if value < 0:
        raise ValueError(f"{ENV} must be 0 or more (0 turns the limit off), not {value}.")
    return value


def refusal(visible, limit: int) -> "str | None":
    """Why one more window may not open, or None when it may.

    visible: (title, has unsaved changes) of each document open in a window.
    """
    visible = list(visible)
    if limit <= 0 or len(visible) < limit:
        return None
    listed = ", ".join(f"{title} (unsaved)" if modified else title for title, modified in visible)
    return (f"{len(visible)} documents are open in SolidWorks windows and the limit is {limit} ({ENV}), "
            f"so no new one is opened. Close one first: activate_document(title), save it if it has "
            f"unsaved changes, then close_part. Open: {listed}.")
