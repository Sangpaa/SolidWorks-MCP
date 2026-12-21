"""When SolidWorks is about to run out of memory, and what to say about it.

Reproduced on SOLIDWORKS 2021 in a freshly started SolidWorks (3.1 GB
committed): rendering a 48-frame walk and a 41-frame sit of the 200-document
WalkON v4 assembly, each frame moving components with Transform2 and taking
two screenshots, grew it to 22.4 GB in about 12 minutes, 0.07-0.15 GB a
frame, and the system's commit fell to 1.6 GB free. Moving components and
redrawing grew nothing measurable; the screenshot did, through the four
document SetUserPreferenceToggle calls hiding and restoring the plane/axis
display, also when the value did not change. With those calls left out when
the planes are off, the same render grew 3-4 MB a frame instead of 144-174 MB
(four alternating 12-frame blocks each). The memory went to one SolidWorks
heap arena and was not given back when documents closed; only a restart frees
it. On an empty part the calls grew nothing. The earlier account follows.

Measured on SOLIDWORKS 2021 after a ten-hour session that had shown "Windows
resources are very low" twice: SLDWORKS.exe had 34 GB committed (allocations
of 1-4 GB, 3.2 GB of it in RAM; sampled pages of the large ones were 3 %
resident) and the system had 2.6-3 GB of its 49.8 GB commit limit left, while
GDI and USER objects stayed near 2,000 of 10,000. Closing documents gave back
0.1-0.2 GB. That the dialog came from the commit limit is inferred from these
figures, not from a logged event; which SolidWorks operation committed the
memory is not known. A restart is the only measured way to get it back.
"""

import os

GB = 2 ** 30
# warn below this much free commit, or below this share of the limit
FREE_FLOOR = 6 * GB
FREE_SHARE = 0.12
# advise restarting SolidWorks only when it holds at least this share of the commit in use
SW_SHARE = 0.4


# restart SolidWorks on its own between tool calls when it holds the memory
AUTO_RESTART_ENV = "SOLIDWORKS_MCP_AUTO_RESTART"
# at most one automatic restart in this many seconds, so a machine short of
# memory for another reason is not restarted over and over
AUTO_RESTART_COOLDOWN_S = 600


def auto_restart_enabled(environ=None) -> bool:
    """Whether the server may restart SolidWorks by itself (default yes;
    SOLIDWORKS_MCP_AUTO_RESTART=0, off, false or no turns it off)."""
    raw = str((os.environ if environ is None else environ).get(AUTO_RESTART_ENV, "")).strip().lower()
    return raw not in {"0", "off", "false", "no"}


def restart_helps(sw_memory, commit) -> bool:
    """True when the commit left is low and SolidWorks holds enough of the
    commit in use that restarting it gives the memory back."""
    if warning(sw_memory, commit) is None:
        return False
    held = (sw_memory or {}).get("private")
    return bool(held) and held >= SW_SHARE * (commit["limit"] - commit["free"])


def figures(sw_memory, commit) -> dict:
    """Rounded figures for get_status; missing readings come back as None."""
    sw_memory = sw_memory or {}
    commit = commit or {}
    def gb(value):
        return None if value is None else round(value / GB, 2)
    out = {"solidworks_committed_gb": gb(sw_memory.get("private")),
           "solidworks_in_ram_gb": gb(sw_memory.get("working_set")),
           "system_commit_free_gb": gb(commit.get("free")),
           "system_commit_limit_gb": gb(commit.get("limit"))}
    out["low"] = warning(sw_memory, commit) is not None
    return out


def warning(sw_memory, commit) -> "str | None":
    """A warning when the commit left is low, else None."""
    if not commit or commit.get("free") is None or not commit.get("limit"):
        return None
    free, limit = commit["free"], commit["limit"]
    if free >= max(FREE_FLOOR, FREE_SHARE * limit):
        return None
    held = (sw_memory or {}).get("private")
    head = (f"Memory is nearly used up: {free / GB:.1f} GB of the system's {limit / GB:.1f} GB commit limit "
            "is left; SolidWorks may stop with 'Windows resources are very low' and refuse commands.")
    if held and held >= SW_SHARE * (limit - free):
        in_ram = (sw_memory.get("working_set") or 0) / GB
        return (f"{head} SolidWorks holds {held / GB:.1f} GB of it ({in_ram:.1f} GB in RAM) and gives little "
                "back when documents close. Save your work and call restart_solidworks.")
    return (f"{head} SolidWorks holds {(held or 0) / GB:.1f} GB of it, so restarting it frees little: "
            "close other programs.")


def restart_refusal(documents) -> "str | None":
    """Why SolidWorks may not be restarted now: documents with unsaved
    changes or never saved. documents: dicts with title, path, modified."""
    unsaved = [d["title"] for d in documents
               if not d.get("read_only") and (d.get("modified") or not d.get("path"))]
    if not unsaved:
        return None
    return ("These documents have unsaved changes or were never saved, so SolidWorks is not restarted "
            f"(closing would lose them): {', '.join(unsaved)}. Save them (save_part / save_assembly) or "
            "close them first, or pass discard_unsaved=True to lose the changes.")


def growth_table(growth) -> list:
    """{tool: [calls, bytes]} as rows, the tool that grew SolidWorks' commit most first."""
    rows = [{"tool": tool, "calls": calls, "grew_gb": round(grown / GB, 2),
             "per_call_mb": round(grown / calls / 2 ** 20, 1)}
            for tool, (calls, grown) in growth.items() if calls]
    return sorted(rows, key=lambda r: -r["grew_gb"])


def reopen_list(documents) -> list:
    """(path, read_only) of the documents open in windows, the active one
    last (it ends up in front)."""
    shown = [d for d in documents if d.get("visible") and d.get("path")]
    shown.sort(key=lambda d: bool(d.get("active")))
    return [(d["path"], bool(d.get("read_only"))) for d in shown]
