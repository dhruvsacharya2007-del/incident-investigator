"""Tests for the psql result parsing in lab.db. No database needed."""

import pytest

from lab.db import _json_part


@pytest.mark.parametrize(
    "stdout",
    ["", "   ", "SET", "SET\n", "ERROR:  canceling statement", "psql: could not connect"],
)
def test_output_without_json_is_not_treated_as_no_rows(stdout):
    # Every query is wrapped in json_agg and returns at least [], so missing
    # JSON can only mean the read failed. Returning "[]" here would present a
    # failed read to the investigator as a real, empty measurement.
    assert _json_part(stdout) is None


@pytest.mark.parametrize(
    "stdout,expected",
    [
        ("SET\n[{}]", "[{}]"),
        ("[{'a': 1}]", "[{'a': 1}]"),
        ("[1,\n 2,\n 3]", "[1,\n 2,\n 3]"),
        ('{"a": 1}', '{"a": 1}'),
    ],
)
def test_json_is_extracted_whole(stdout, expected):
    assert _json_part(stdout) == expected


def test_earliest_opener_wins():
    # A document whose first bracket is nested must not be cut at that bracket.
    assert _json_part('{"a":[1,2]}') == '{"a":[1,2]}'


def test_command_tag_before_an_object_is_dropped():
    assert _json_part('SET\n{"a":1}') == '{"a":1}'
