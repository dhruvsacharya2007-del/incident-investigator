"""Unit tests for the leak scrubbers.

tests/test_lab_no_leaks.py checks recordings after they are written; these
check the functions that are supposed to make them clean in the first place.
"""

import pytest

from lab.scrub import REDACTED, clean, clean_text, redact_secrets, strip_query


@pytest.mark.parametrize(
    "given,expected",
    [
        ("http://receiver:4000/webhook?mode=timeout", "http://receiver:4000/webhook"),
        ("https://x.test/a/b?mode=fail&n=2", "https://x.test/a/b"),
        ("/webhook?mode=ratelimit", "/webhook"),
        ("http://receiver:4000/webhook", "http://receiver:4000/webhook"),
        ("no url here at all", "no url here at all"),
    ],
)
def test_strip_query(given, expected):
    assert strip_query(given) == expected


def test_strip_query_inside_a_sentence():
    text = 'delivering to "http://receiver:4000/webhook?mode=timeout" now'

    assert "mode=" not in strip_query(text)
    assert "http://receiver:4000/webhook" in strip_query(text)


def test_strip_query_handles_several_urls():
    text = "a http://x/1?mode=fail b http://y/2?mode=timeout c"

    cleaned = strip_query(text)

    assert "mode=" not in cleaned
    assert "http://x/1" in cleaned and "http://y/2" in cleaned


@pytest.mark.parametrize(
    "secret",
    ["whsec_abc123", "whsec_AbC-123_xyz", "whsec_" + "Z" * 60],
)
def test_secrets_are_redacted(secret):
    cleaned = redact_secrets(f"signingSecret={secret} end")

    assert secret not in cleaned
    assert REDACTED in cleaned


def test_clean_text_does_both():
    cleaned = clean_text("POST http://r:4000/w?mode=timeout with whsec_abc123")

    assert "mode=" not in cleaned
    assert "whsec_" not in cleaned


def test_clean_walks_nested_structures():
    given = {
        "req": {"url": "http://r:4000/w?mode=timeout"},
        "list": [{"secret": "whsec_abc123"}, "plain"],
        "count": 7,
        "flag": True,
        "nothing": None,
    }

    cleaned = clean(given)

    assert cleaned["req"]["url"] == "http://r:4000/w"
    assert cleaned["list"][0]["secret"] == REDACTED
    assert cleaned["list"][1] == "plain"
    assert cleaned["count"] == 7, "non-strings pass through untouched"
    assert cleaned["flag"] is True
    assert cleaned["nothing"] is None


def test_clean_leaves_real_query_text_alone():
    # pg_stat_activity query text must survive: an engineer would see it.
    sql = "LOCK TABLE deliveries IN ACCESS EXCLUSIVE MODE;"

    assert clean({"query": sql})["query"] == sql
