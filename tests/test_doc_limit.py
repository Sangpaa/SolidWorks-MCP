"""Unit tests for the open-window limit (no SolidWorks needed)."""

import pytest

from solidworks_mcp import doc_limit


def test_default_and_off():
    assert doc_limit.limit_from_env({}) == doc_limit.DEFAULT_LIMIT == 8
    assert doc_limit.limit_from_env({doc_limit.ENV: " 3 "}) == 3
    assert doc_limit.limit_from_env({doc_limit.ENV: "0"}) == 0


@pytest.mark.parametrize("raw", ["many", "-1", "2.5"])
def test_a_bad_setting_is_named(raw):
    with pytest.raises(ValueError, match=doc_limit.ENV):
        doc_limit.limit_from_env({doc_limit.ENV: raw})


def test_below_the_limit_one_more_may_open():
    assert doc_limit.refusal([("a.SLDPRT", False)], 2) is None
    assert doc_limit.refusal([], 1) is None


def test_at_the_limit_it_is_refused_with_the_list():
    message = doc_limit.refusal([("a.SLDPRT", False), ("b.SLDASM", True)], 2)
    assert "limit is 2" in message and "a.SLDPRT" in message and "b.SLDASM (unsaved)" in message


def test_zero_turns_it_off():
    assert doc_limit.refusal([("x", False)] * 50, 0) is None
