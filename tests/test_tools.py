"""Tests for get_metric(). No network: httpx.MockTransport answers every call."""

import json
import time

import httpx
import pytest

from investigator.tools import (
    ALLOWED_METRICS,
    ERROR_PREFIX,
    METRIC_DESCRIPTIONS,
    WORKER_ROLE_SELECTOR,
    GET_METRIC_TOOL,
    MAX_POINTS_SHOWN,
    build_query,
    choose_step,
    format_range,
    get_metric,
)

NOW = time.time()


def points(values, step=15):
    """Prometheus-shaped [timestamp, "value"] pairs, oldest first."""
    return [[NOW - (len(values) - 1 - i) * step, str(v)] for i, v in enumerate(values)]


def series_at(timestamps, value=1):
    """One series whose points sit at exactly these timestamps."""
    return payload(
        [{"metric": {"role": "worker"}, "values": [[t, str(value)] for t in timestamps]}]
    )


def payload(series):
    return {"status": "success", "data": {"resultType": "matrix", "result": series}}


BACKLOG = payload(
    [
        {
            "metric": {"__name__": "deliveries_claimable", "instance": "api:9091", "role": "api"},
            "values": points([3, 12, 48, 110, 180, 240]),
        }
    ]
)

EMPTY = payload([])


def fake_client(handler):
    """An httpx.Client whose transport is a function, so nothing leaves the process."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def respond(body):
    def handler(request):
        handler.last_request = request
        return httpx.Response(200, json=body)

    handler.last_request = None
    return handler


# --- argument validation: readable strings, never exceptions -----------------


def test_unknown_metric_returns_error_string():
    result = get_metric("node_cpu_seconds_total", 10)

    assert isinstance(result, str)
    assert "not a metric I can read" in result
    assert "deliveries_claimable" in result, "must list what is allowed"


def test_raw_promql_is_refused():
    result = get_metric('rate(deliveries_total[5m]) or up{job="x"}', 10)

    assert "not a metric I can read" in result
    assert "Raw PromQL is not accepted" in result


@pytest.mark.parametrize("window", [0, -5, 61, 1000])
def test_window_out_of_range_returns_error_string(window):
    result = get_metric("deliveries_claimable", window)

    assert "must be between 1 and 60" in result


@pytest.mark.parametrize("window", ["ten", None, 2.5])
def test_non_integer_window_returns_error_string(window):
    result = get_metric("deliveries_claimable", window)

    assert "whole number" in result


def test_boolean_window_is_refused():
    # bool is an int subclass, so True would otherwise sneak through as 1.
    result = get_metric("deliveries_claimable", True)

    assert "boolean" in result


# --- query construction ------------------------------------------------------


def test_counter_becomes_a_rate():
    assert build_query("deliveries_total") == "rate(deliveries_total[1m])"


def test_histogram_becomes_p95():
    query = build_query("delivery_duration_seconds")

    assert query.startswith("histogram_quantile(0.95,")
    assert "delivery_duration_seconds_bucket" in query


def test_gauge_is_read_raw():
    assert build_query("deliveries_claimable") == "deliveries_claimable"


def test_step_keeps_the_series_small():
    for window in range(1, 61):
        assert (window * 60) // choose_step(window) <= 60


# --- worker_* is restricted to the worker role -------------------------------


@pytest.mark.parametrize(
    "metric", [m for m in ALLOWED_METRICS if m.startswith("worker_")]
)
def test_worker_metrics_filter_to_the_worker_role(metric):
    # The api process exports these too, permanently at 0, which reads exactly
    # like a dead worker.
    assert WORKER_ROLE_SELECTOR in build_query(metric)


@pytest.mark.parametrize(
    "metric", [m for m in ALLOWED_METRICS if not m.startswith("worker_")]
)
def test_non_worker_metrics_are_not_filtered(metric):
    assert "role=" not in build_query(metric)


def test_worker_counter_filters_inside_the_rate():
    assert build_query("worker_poll_cycles_total") == (
        'rate(worker_poll_cycles_total{role="worker"}[1m])'
    )


def test_worker_gauge_filters_on_the_selector():
    assert build_query("worker_active_jobs") == 'worker_active_jobs{role="worker"}'


# --- metric descriptions -----------------------------------------------------


def test_every_allowed_metric_is_described():
    assert sorted(METRIC_DESCRIPTIONS) == sorted(ALLOWED_METRICS)


def test_descriptions_appear_in_the_tool_definition():
    described = GET_METRIC_TOOL["function"]["parameters"]["properties"]["metric"]
    for name, text in METRIC_DESCRIPTIONS.items():
        assert f"- {name}: " in described["description"]
        assert text in described["description"]


def test_liveness_guidance_is_explicit():
    # The distinction the model most needs: 0 active jobs is not a dead worker.
    assert "does NOT show whether a worker is alive" in METRIC_DESCRIPTIONS["worker_active_jobs"]
    # up is NOT simply "the liveness check": a dead target's series disappears,
    # so silence is the signal, and an absent 0 proves nothing.
    assert "could not be reached" in METRIC_DESCRIPTIONS["up"]
    assert "never means the process is healthy" in METRIC_DESCRIPTIONS["up"]
    assert "not evidence that nothing died" in METRIC_DESCRIPTIONS["up"]
    assert "1 per second when idle" in METRIC_DESCRIPTIONS["worker_poll_cycles_total"]


def test_each_description_states_a_limit():
    # Every entry must say what it cannot show, not only what it can.
    for name, text in METRIC_DESCRIPTIONS.items():
        assert "cannot" in text or "does NOT" in text, f"{name} states no blind spot"


# --- formatting --------------------------------------------------------------


def test_format_reports_labels_and_statistics():
    text = format_range(BACKLOG, "deliveries_claimable", 10, NOW)

    assert 'instance="api:9091"' in text
    assert "__name__" not in text, "the metric name is already in the header"
    assert "first 3" in text
    assert "last 240" in text
    assert "min 3" in text
    assert "max 240" in text


def test_format_says_so_when_there_is_no_data():
    text = format_range(EMPTY, "worker_active_jobs", 15, NOW)

    assert text.startswith("No data")
    assert "worker_active_jobs" in text
    assert "15 minutes" in text


def test_format_reports_a_prometheus_error():
    text = format_range(
        {"status": "error", "error": "parse error: unexpected )"},
        "deliveries_total",
        5,
        NOW,
    )

    assert "Prometheus rejected the query" in text
    assert "parse error" in text


def test_format_thins_long_series_but_keeps_the_ends():
    many = payload(
        [{"metric": {"role": "api"}, "values": points(list(range(100)))}]
    )

    text = format_range(many, "deliveries_claimable", 30, NOW)
    line = [l for l in text.splitlines() if " | " in l][0]
    shown = line.split("points (UTC): ", 1)[1]

    assert len(shown.split(" | ")) == MAX_POINTS_SHOWN
    assert "first 0" in text and "last 99" in text, "stats use every point"
    assert shown.split(" | ")[0].endswith(" 0"), "first point kept"
    assert shown.split(" | ")[-1].endswith(" 99"), "last point kept"


def test_format_survives_nan_from_the_histogram():
    nan_series = payload(
        [{"metric": {"outcome": "success"}, "values": points(["NaN", "NaN"])}]
    )

    text = format_range(nan_series, "delivery_duration_seconds", 5, NOW)

    assert "no finite values" in text
    assert "NaN" in text


# --- fetching ----------------------------------------------------------------


def test_get_metric_queries_the_right_url_and_params():
    handler = respond(BACKLOG)

    with fake_client(handler) as client:
        text = get_metric("deliveries_claimable", 10, base_url="http://prom:9090", client=client)

    request = handler.last_request
    assert request.url.path == "/api/v1/query_range"
    assert request.url.params["query"] == "deliveries_claimable"
    assert int(request.url.params["step"]) == choose_step(10)

    span = float(request.url.params["end"]) - float(request.url.params["start"])
    assert span == pytest.approx(600, abs=1), "10 minutes of history"
    assert "first 3" in text


def test_trailing_slash_in_base_url_is_handled():
    handler = respond(BACKLOG)

    with fake_client(handler) as client:
        get_metric("deliveries_claimable", 5, base_url="http://prom:9090/", client=client)

    assert handler.last_request.url.path == "/api/v1/query_range"


def test_unreachable_prometheus_returns_error_string():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with fake_client(refuse) as client:
        result = get_metric("deliveries_claimable", 10, base_url="http://prom:9090", client=client)

    assert "could not reach Prometheus" in result
    assert "http://prom:9090" in result


def test_http_error_status_returns_error_string():
    def server_error(request):
        return httpx.Response(503, text="service unavailable")

    with fake_client(server_error) as client:
        result = get_metric("deliveries_claimable", 10, client=client)

    assert "could not reach Prometheus" in result


def test_non_json_body_returns_error_string():
    def html(request):
        return httpx.Response(200, text="<html>nope</html>")

    with fake_client(html) as client:
        result = get_metric("deliveries_claimable", 10, client=client)

    assert "not JSON" in result


# --- window edges: stopped reporting / started late --------------------------


def test_series_that_stopped_reporting_is_flagged():
    # Spans the window from its very start, then stops 5 minutes before the end:
    # a worker that died mid-window. It is NOT late to start.
    stopped = series_at([NOW - 600 + i * 15 for i in range(21)])  # ends at NOW-300

    text = format_range(stopped, "worker_poll_cycles_total", 10, NOW)

    assert "STOPPED REPORTING at" in text
    assert "5m before the window ended" in text
    assert f"STOPPED REPORTING at {time.strftime('%H:%M:%S', time.gmtime(NOW - 300))} UTC" in text
    assert "STARTED REPORTING" not in text, "this series started on time"


def test_series_that_started_late_is_flagged():
    # Appears 4 minutes into the window and runs to the end: a worker that came
    # up late. It is NOT stale.
    late = series_at([NOW - 360 + i * 15 for i in range(25)])  # NOW-360 .. NOW

    text = format_range(late, "worker_poll_cycles_total", 10, NOW)

    assert "STARTED REPORTING at" in text
    assert "4m after the window began" in text
    assert f"STARTED REPORTING at {time.strftime('%H:%M:%S', time.gmtime(NOW - 360))} UTC" in text
    assert "STOPPED REPORTING" not in text, "this series is still reporting"


def test_a_fresh_full_series_is_not_flagged():
    fresh = series_at([NOW - 600 + i * 15 for i in range(41)])  # NOW-600 .. NOW

    text = format_range(fresh, "deliveries_claimable", 10, NOW)

    assert "STOPPED REPORTING" not in text
    assert "STARTED REPORTING" not in text


def test_times_are_utc_not_local():
    text = format_range(BACKLOG, "deliveries_claimable", 10, NOW)

    assert "times in UTC" in text, "the header must say which zone"
    assert "points (UTC):" in text, "the points line must be labelled"

    expected = time.strftime("%H:%M:%S", time.gmtime(NOW))
    assert expected in text, "the newest point must be rendered in UTC"

    local = time.strftime("%H:%M:%S", time.localtime(NOW))
    if local != expected:
        assert local not in text, "no local-zone clock may leak in"


def test_infinite_window_returns_error_string():
    for value in ("inf", "-inf", "Infinity", float("inf"), float("-inf")):
        result = get_metric("deliveries_claimable", value)
        assert result.startswith(ERROR_PREFIX), f"{value!r} must not crash"
        assert "whole number" in result


# --- the TOOL ERROR contract -------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ("node_cpu_seconds_total", 10),
        ('rate(deliveries_total[5m])', 10),
        ("deliveries_claimable", 0),
        ("deliveries_claimable", 61),
        ("deliveries_claimable", "ten"),
        ("deliveries_claimable", None),
        ("deliveries_claimable", 2.5),
        ("deliveries_claimable", True),
    ],
)
def test_every_argument_failure_is_prefixed(args):
    assert get_metric(*args).startswith(ERROR_PREFIX)


def test_unreachable_prometheus_is_prefixed():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with fake_client(refuse) as client:
        assert get_metric("up", 5, client=client).startswith(ERROR_PREFIX)


def test_prometheus_rejection_is_prefixed():
    text = format_range({"status": "error", "error": "parse error"}, "up", 5, NOW)

    assert text.startswith(ERROR_PREFIX)


def test_no_data_is_not_an_error():
    text = format_range(EMPTY, "worker_active_jobs", 15, NOW)

    assert not text.startswith(ERROR_PREFIX), "an empty result is an answer, not a failure"
    assert text.startswith("No data")


def test_a_successful_reading_is_not_an_error():
    text = format_range(BACKLOG, "deliveries_claimable", 10, NOW)

    assert not text.startswith(ERROR_PREFIX)


# --- tool definition ---------------------------------------------------------


def test_tool_definition_enum_matches_the_allowlist():
    schema = GET_METRIC_TOOL["function"]["parameters"]

    assert schema["properties"]["metric"]["enum"] == sorted(ALLOWED_METRICS)
    assert schema["properties"]["window_minutes"]["minimum"] == 1
    assert schema["properties"]["window_minutes"]["maximum"] == 60
    assert schema["required"] == ["metric", "window_minutes"]


def test_tool_definition_is_json_serialisable():
    assert json.loads(json.dumps(GET_METRIC_TOOL))["function"]["name"] == "get_metric"
