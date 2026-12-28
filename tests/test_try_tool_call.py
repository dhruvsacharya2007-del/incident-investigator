"""Tests for the loop script's pure helpers. No network, no LLM, no .env."""

import json
from types import SimpleNamespace

from investigator.tools import ERROR_PREFIX
from scripts.try_tool_call import MAX_LLM_CALLS, describe_usage, run_tool_call


def call(name, arguments, call_id="call_1"):
    """A stand-in for one of the SDK's tool_call objects."""
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def test_unknown_tool_name_is_reported_not_raised():
    result = run_tool_call(call("delete_everything", "{}"))

    assert "no tool called" in result
    assert "get_metric" in result, "must name the tool that does exist"


def test_malformed_json_arguments_are_reported():
    result = run_tool_call(call("get_metric", "{metric: up,,}"))

    assert "not valid JSON" in result


def test_non_object_arguments_are_reported():
    result = run_tool_call(call("get_metric", json.dumps(["up", 10])))

    assert "must be a JSON object" in result


def test_missing_arguments_become_a_tool_error():
    # No metric key at all: get_metric validates it rather than raising TypeError.
    result = run_tool_call(call("get_metric", "{}"))

    assert result.startswith(ERROR_PREFIX)


def test_extra_argument_keys_do_not_crash():
    # A splatted **args would raise TypeError on the unexpected key.
    payload = json.dumps({"metric": "up", "window_minutes": 10, "step": "5s"})

    result = run_tool_call(call("get_metric", payload))

    assert isinstance(result, str)


def test_usage_is_described_even_when_absent():
    assert "not reported" in describe_usage(None)


def test_usage_fields_are_reported():
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=40, total_tokens=160)

    text = describe_usage(usage)

    assert "prompt 120" in text
    assert "completion 40" in text
    assert "total 160" in text


def test_usage_tolerates_a_provider_omitting_fields():
    text = describe_usage(SimpleNamespace(total_tokens=99))

    assert "total 99" in text
    assert "None" in text, "missing fields are shown as None, not hidden"


def test_the_loop_is_bounded():
    assert 1 < MAX_LLM_CALLS <= 10, "a runaway loop must be impossible"
