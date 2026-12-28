"""Replay: get_metric answering from a recording instead of live Prometheus."""

import time

import pytest

from investigator.tools import (
    ERROR_PREFIX,
    Recording,
    build_query,
    get_metric,
)

END = 1_700_000_000.0  # a fixed "now" for the recording


def points(count, step=5, value=1, end=END):
    """`count` points ending exactly at `end`."""
    return [[end - (count - 1 - i) * step, str(value)] for i in range(count)]


def recording(metric="deliveries_claimable", values=None, query=None, **extra):
    payload = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {"role": "api"}, "values": values or points(121)}],
        },
    }
    entry = {"query": query if query is not None else build_query(metric), "payload": payload}
    entry.update(extra)
    return Recording(metrics={metric: entry}, end_time=END)


def test_window_is_measured_from_the_recording_not_the_clock():
    # 121 points at 5s = 600s of data ending at END, which is far in the past.
    # A live read would find nothing; a replay must find the last 5 minutes.
    text = get_metric("deliveries_claimable", 5, source=recording())

    assert ERROR_PREFIX not in text
    assert "No data" not in text
    assert time.strftime("%H:%M:%S", time.gmtime(END)) in text


def test_only_the_requested_window_is_returned():
    full = get_metric("deliveries_claimable", 10, source=recording())
    narrow = get_metric("deliveries_claimable", 1, source=recording())

    def count(text):
        line = [l for l in text.splitlines() if "points)" in l][0]
        return int(line.split("(")[1].split(" ")[0])

    assert count(full) == 121, "ten minutes at 5s"
    assert count(narrow) == 13, "one minute at 5s, inclusive of both ends"
    assert count(narrow) < count(full)


def test_the_same_formatter_is_used():
    text = get_metric("deliveries_claimable", 5, source=recording())

    assert "times in UTC" in text
    assert "points (UTC):" in text
    assert 'role="api"' in text


def test_a_window_longer_than_the_data_says_when_it_begins():
    text = get_metric("deliveries_claimable", 60, source=recording())

    assert text.startswith("NOTE:")
    assert "data begins at" in text
    assert "after the start of the 60-minute window requested" in text
    assert "There is no data before then" in text
    assert "recording" not in text.lower(), "tool output must read the same live"


def test_a_window_inside_the_data_carries_no_note():
    text = get_metric("deliveries_claimable", 5, source=recording())

    assert not text.startswith("NOTE:")


def test_a_differently_built_query_is_refused():
    source = recording(query='deliveries_claimable{role="api"}')

    text = get_metric("deliveries_claimable", 5, source=source)

    assert text.startswith(ERROR_PREFIX)
    assert "different query" in text
    assert "deliveries_claimable" in text


def test_a_counter_recorded_without_its_rate_is_refused():
    # The commonest real mismatch: a recording made before build_query changed.
    source = Recording(
        metrics={"deliveries_total": {"query": "deliveries_total", "payload": {}}},
        end_time=END,
    )

    text = get_metric("deliveries_total", 5, source=source)

    assert text.startswith(ERROR_PREFIX)
    assert "different query" in text


def test_a_metric_missing_from_the_recording_is_an_error():
    text = get_metric("worker_active_jobs", 5, source=recording())

    assert text.startswith(ERROR_PREFIX)
    assert "no data is available" in text
    assert "deliveries_claimable" in text, "must list what the recording does hold"


def test_no_tool_output_reveals_that_the_data_is_recorded():
    """The agent must behave identically on live and recorded data, so nothing
    the tool says may hint at which it is reading."""
    for window in (1, 5, 10, 60):
        text = get_metric("deliveries_claimable", window, source=recording())
        assert "recording" not in text.lower()
        assert "replay" not in text.lower()


def test_an_error_stored_in_the_recording_is_reported():
    source = Recording(
        metrics={"up": {"query": build_query("up"), "error": "prometheus unreachable"}},
        end_time=END,
    )

    text = get_metric("up", 5, source=source)

    assert text.startswith(ERROR_PREFIX)
    assert "prometheus unreachable" in text


def test_a_payload_that_is_not_a_dict_is_reported():
    source = Recording(
        metrics={"up": {"query": build_query("up"), "payload": "nope"}}, end_time=END
    )

    assert get_metric("up", 5, source=source).startswith(ERROR_PREFIX)


@pytest.mark.parametrize("window", [0, 61, "ten", None, float("inf"), True])
def test_argument_validation_still_applies_to_a_replay(window):
    assert get_metric("deliveries_claimable", window, source=recording()).startswith(
        ERROR_PREFIX
    )


def test_an_unknown_metric_is_refused_before_the_recording_is_consulted():
    text = get_metric("node_cpu_seconds_total", 5, source=recording())

    assert "not a metric I can read" in text


def test_a_replay_never_touches_the_network(monkeypatch):
    import investigator.tools as tools

    def explode(*args, **kwargs):
        raise AssertionError("a replay must not call Prometheus")

    monkeypatch.setattr(tools, "fetch_range", explode)

    assert ERROR_PREFIX not in get_metric("deliveries_claimable", 5, source=recording())


def test_recording_carries_data_not_a_path():
    # investigator/ must never learn where recordings live.
    fields = Recording.__dataclass_fields__
    assert set(fields) == {"metrics", "end_time"}
