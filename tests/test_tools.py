"""Tests for get_metric(). No network: httpx.MockTransport answers every call."""

import json
import time

import httpx
import pytest

from investigator.tools import (
    ALLOWED_METRICS,
    ERROR_PREFIX,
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


# --- formatting --------------------------------------------------------------


def test_format_reports_labels_and_statistics():
    text = format_range(BACKLOG, "deliveries_claimable", 10)

    assert 'instance="api:9091"' in text
    assert "__name__" not in text, "the metric name is already in the header"
    assert "first 3" in text
    assert "last 240" in text
    assert "min 3" in text
    assert "max 240" in text


def test_format_says_so_when_there_is_no_data():
    text = format_range(EMPTY, "worker_active_jobs", 15)

    assert text.startswith("No data")
    assert "worker_active_jobs" in text
    assert "15 minutes" in text


def test_format_reports_a_prometheus_error():
    text = format_range(
        {"status": "error", "error": "parse error: unexpected )"},
        "deliveries_total",
        5,
    )

    assert "Prometheus rejected the query" in text
    assert "parse error" in text


def test_format_thins_long_series_but_keeps_the_ends():
    many = payload(
        [{"metric": {"role": "api"}, "values": points(list(range(100)))}]
    )

    text = format_range(many, "deliveries_claimable", 30)
    shown = [line for line in text.splitlines() if " | " in line][0]

    assert len(shown.split(" | ")) == MAX_POINTS_SHOWN
    assert "first 0" in text and "last 99" in text, "stats use every point"
    assert shown.strip().split(" ")[1] == "0", "first point kept"
    assert shown.strip().endswith("99"), "last point kept"


def test_format_survives_nan_from_the_histogram():
    nan_series = payload(
        [{"metric": {"outcome": "success"}, "values": points(["NaN", "NaN"])}]
    )

    text = format_range(nan_series, "delivery_duration_seconds", 5)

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
    text = format_range({"status": "error", "error": "parse error"}, "up", 5)

    assert text.startswith(ERROR_PREFIX)


def test_no_data_is_not_an_error():
    text = format_range(EMPTY, "worker_active_jobs", 15)

    assert not text.startswith(ERROR_PREFIX), "an empty result is an answer, not a failure"
    assert text.startswith("No data")


def test_a_successful_reading_is_not_an_error():
    text = format_range(BACKLOG, "deliveries_claimable", 10)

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
