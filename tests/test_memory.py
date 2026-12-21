"""Unit tests for the memory warning and the restart plan (no SolidWorks needed)."""

from solidworks_mcp import memory

GB = memory.GB


def test_plenty_of_commit_left_gives_no_warning():
    assert memory.warning({"private": 4 * GB, "working_set": 2 * GB}, {"free": 20 * GB, "limit": 50 * GB}) is None


def test_the_measured_case_warns_and_names_solidworks():
    note = memory.warning({"private": 34 * GB, "working_set": 3.2 * GB}, {"free": 2.6 * GB, "limit": 49.8 * GB})
    assert "2.6 GB" in note and "34.0 GB" in note and "restart_solidworks" in note


def test_the_share_of_the_limit_counts_on_a_large_machine():
    # 10 GB free is above the 6 GB floor but below 12 % of 128 GB
    assert memory.warning(None, {"free": 10 * GB, "limit": 128 * GB}) is not None


def test_unreadable_figures_give_no_warning():
    assert memory.warning(None, None) is None
    assert memory.figures(None, None)["low"] is False


def test_unsaved_or_never_saved_documents_block_a_restart():
    docs = [{"title": "a.SLDASM", "path": "C:/a.SLDASM", "modified": False},
            {"title": "b.SLDPRT", "path": "C:/b.SLDPRT", "modified": True},
            {"title": "Part3", "path": "", "modified": False}]
    message = memory.restart_refusal(docs)
    assert "b.SLDPRT" in message and "Part3" in message and "a.SLDASM" not in message
    assert memory.restart_refusal(docs[:1]) is None
    assert memory.restart_refusal([{"title": "ref.SLDASM", "path": "C:/ref.SLDASM", "modified": True,
                                    "read_only": True}]) is None


def test_growth_table_puts_the_biggest_grower_first():
    rows = memory.growth_table({"screenshot": [100, 7 * GB], "get_status": [5, 0], "unused": [0, 0]})
    assert [r["tool"] for r in rows] == ["screenshot", "get_status"]
    assert rows[0]["per_call_mb"] == round(7 * GB / 100 / 2 ** 20, 1)


def test_windows_are_reopened_with_the_active_one_last():
    docs = [{"path": "C:/act.SLDASM", "visible": True, "active": True},
            {"path": "C:/hidden.SLDPRT", "visible": False, "active": False},
            {"path": "C:/other.SLDPRT", "visible": True, "active": False}]
    docs[1]["visible"] = False
    docs[2]["read_only"] = True
    assert memory.reopen_list(docs) == [("C:/other.SLDPRT", True), ("C:/act.SLDASM", False)]


def test_restart_is_not_advised_when_another_program_holds_the_memory():
    note = memory.warning({"private": 2 * GB, "working_set": 1 * GB}, {"free": 2 * GB, "limit": 50 * GB})
    assert note is not None and "restart_solidworks" not in note and "close other programs" in note


def test_auto_restart_is_on_unless_turned_off():
    assert memory.auto_restart_enabled({}) is True
    for off in ("0", "off", "FALSE", " no "):
        assert memory.auto_restart_enabled({memory.AUTO_RESTART_ENV: off}) is False
    assert memory.auto_restart_enabled({memory.AUTO_RESTART_ENV: "1"}) is True


def test_restart_helps_only_when_low_and_solidworks_holds_the_memory():
    # the 2026-12-18 case: 22 GB held, 2.1 GB of a 40.9 GB limit left
    assert memory.restart_helps({"private": 22 * GB}, {"free": 2.1 * GB, "limit": 40.9 * GB}) is True
    # plenty left: no restart
    assert memory.restart_helps({"private": 22 * GB}, {"free": 17 * GB, "limit": 40.9 * GB}) is False
    # low, but another program holds it
    assert memory.restart_helps({"private": 2 * GB}, {"free": 2 * GB, "limit": 50 * GB}) is False
    assert memory.restart_helps(None, None) is False
