"""Read-only metric queries against Prometheus, exposed as an agent tool.

The agent never writes PromQL. It names one metric from :data:`ALLOWED_METRICS`
and a window in minutes; this module builds the query. That keeps the tool
read-only in the strong sense — there is no input that can widen what it reads.

Fetching and formatting are deliberately separate. :func:`fetch_range` is the
only part that talks to Prometheus; :func:`format_range` turns a Prometheus
``query_range`` payload into text and knows nothing about where it came from,
so recorded fixtures can stand in for the live server later.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any

import httpx

#: Where Prometheus lives. The lab publishes it on 9090.
DEFAULT_BASE_URL = os.getenv("PROMETHEUS_BASE_URL", "http://localhost:9090")

GAUGE = "gauge"
COUNTER = "counter"
HISTOGRAM = "histogram"

#: Every metric the agent may read, and how it must be queried. Anything not
#: named here is refused — this is the allowlist, not a hint.
ALLOWED_METRICS: dict[str, str] = {
    "up": GAUGE,
    "deliveries_claimable": GAUGE,
    "deliveries_scheduled": GAUGE,
    "deliveries_total": COUNTER,
    "delivery_duration_seconds": HISTOGRAM,
    "worker_active_jobs": GAUGE,
    "worker_poll_cycles_total": COUNTER,
}

MIN_WINDOW_MINUTES = 1
MAX_WINDOW_MINUTES = 60

#: Lookback for rate() and for the histogram's bucket rates. The lab scrapes
#: every 5s, so 1m covers about 12 samples — enough to be stable, short enough
#: to show a change arriving.
RATE_WINDOW = "1m"

#: How many points to print per series. Statistics are computed over every
#: point returned, not just these.
MAX_POINTS_SHOWN = 10

HTTP_TIMEOUT_SECONDS = 10.0

#: Marks a reply the model must not read as a measurement. A successful query
#: that found nothing is NOT an error — it is a real, usable answer — so the
#: no-data message deliberately does not carry this prefix.
ERROR_PREFIX = "TOOL ERROR:"

QUANTILE = 0.95


def build_query(metric: str) -> str:
    """Build the PromQL for one allowed metric.

    Counters become a per-second rate, the histogram becomes a p95 in seconds,
    and gauges are read raw.
    """
    kind = ALLOWED_METRICS[metric]

    if kind == COUNTER:
        return f"rate({metric}[{RATE_WINDOW}])"

    if kind == HISTOGRAM:
        # Summed by le and outcome: the quantile needs the whole bucket ladder,
        # and outcome is the label worth keeping them apart by.
        return (
            f"histogram_quantile({QUANTILE}, sum by (le, outcome) "
            f"(rate({metric}_bucket[{RATE_WINDOW}])))"
        )

    return metric


def choose_step(window_minutes: int) -> int:
    """Seconds between points, so a window yields at most about 60 of them."""
    return max(5, (window_minutes * 60) // 60)


def describe_units(metric: str) -> str:
    """What the numbers mean, said once per reply so the model reads them right."""
    kind = ALLOWED_METRICS[metric]
    if kind == COUNTER:
        return "per-second rate"
    if kind == HISTOGRAM:
        return f"p{int(QUANTILE * 100)} in seconds"
    return "raw gauge value"


def fetch_range(
    query: str,
    start: float,
    end: float,
    step: int,
    base_url: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """GET ``/api/v1/query_range`` and return the decoded payload.

    The only function here that does I/O. Pass ``client`` to supply your own
    transport; otherwise a short-lived one is opened and closed.
    """
    url = f"{base_url.rstrip('/')}/api/v1/query_range"
    params = {"query": query, "start": start, "end": end, "step": step}

    if client is not None:
        response = client.get(url, params=params)
    else:
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as owned:
            response = owned.get(url, params=params)

    response.raise_for_status()
    return response.json()


def _format_number(value: float) -> str:
    """Four significant figures, so 240 stays 240 and 0.0523 keeps its detail."""
    return f"{value:.4g}"


def _format_labels(metric_labels: dict[str, str]) -> str:
    """Render a series' labels, dropping the redundant metric name."""
    pairs = {k: v for k, v in metric_labels.items() if k != "__name__"}
    if not pairs:
        return "(no labels)"
    return "{" + ", ".join(f'{k}="{pairs[k]}"' for k in sorted(pairs)) + "}"


def _thin(values: list[Any], limit: int) -> list[Any]:
    """Evenly spaced sample of ``values``, always keeping the first and last."""
    if len(values) <= limit:
        return values
    stride = (len(values) - 1) / (limit - 1)
    picked = [values[round(i * stride)] for i in range(limit)]
    picked[-1] = values[-1]
    return picked


def _format_point(point: list[Any]) -> str:
    timestamp, raw = point[0], point[1]
    clock = time.strftime("%H:%M:%S", time.localtime(float(timestamp)))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return f"{clock} ?"
    return f"{clock} {'NaN' if math.isnan(value) else _format_number(value)}"


def format_range(payload: dict[str, Any], metric: str, window_minutes: int) -> str:
    """Turn a ``query_range`` payload into compact text for the model.

    Knows nothing about Prometheus the server — only the shape of its reply —
    so a recorded payload formats identically to a live one.
    """
    if payload.get("status") != "success":
        reason = payload.get("error") or "no reason given"
        return f"{ERROR_PREFIX} Prometheus rejected the query for {metric}: {reason}"

    series_list = payload.get("data", {}).get("result", [])
    if not series_list:
        return (
            f"No data: {metric} returned no series over the last "
            f"{window_minutes} minutes. The metric may not be reported in this "
            f"window, or nothing has exercised that code path."
        )

    header = (
        f"{metric} over the last {window_minutes} minutes "
        f"({describe_units(metric)}, {len(series_list)} series)"
    )
    lines = [header]

    for series in series_list:
        lines.append(f"  {_format_labels(series.get('metric', {}))}")

        points = series.get("values", [])
        if not points:
            lines.append("    no points in this window")
            continue

        finite = []
        for point in points:
            try:
                value = float(point[1])
            except (TypeError, ValueError, IndexError):
                continue
            if not math.isnan(value):
                finite.append(value)

        if finite:
            lines.append(
                f"    first {_format_number(finite[0])}"
                f"  last {_format_number(finite[-1])}"
                f"  min {_format_number(min(finite))}"
                f"  max {_format_number(max(finite))}"
                f"  ({len(points)} points)"
            )
        else:
            lines.append(f"    no finite values ({len(points)} points, all NaN)")

        shown = " | ".join(_format_point(p) for p in _thin(points, MAX_POINTS_SHOWN))
        lines.append(f"    {shown}")

    return "\n".join(lines)


def get_metric(
    metric: str,
    window_minutes: int,
    *,
    base_url: str | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Read one allowed metric over a recent window and describe it as text.

    Args:
        metric: A key of :data:`ALLOWED_METRICS`. Raw PromQL is never accepted.
        window_minutes: How far back to look, 1 to 60.
        base_url: Prometheus base URL. Defaults to :data:`DEFAULT_BASE_URL`.
        client: An ``httpx.Client`` to use instead of opening one.

    Returns:
        Human-readable text, always. Bad arguments and unreachable Prometheus
        are reported as a string rather than raised, because the caller is a
        model that has to read the problem and try something else. Every such
        failure starts with :data:`ERROR_PREFIX`. A successful query that found
        no series does not: that is an answer, not a failure.
    """
    if not isinstance(metric, str) or metric not in ALLOWED_METRICS:
        allowed = ", ".join(sorted(ALLOWED_METRICS))
        return (
            f"{ERROR_PREFIX} {metric!r} is not a metric I can read. "
            f"Choose one of: {allowed}. Raw PromQL is not accepted."
        )

    if isinstance(window_minutes, bool):
        return f"{ERROR_PREFIX} window_minutes must be a number of minutes, not a boolean."

    try:
        as_float = float(window_minutes)
    except (TypeError, ValueError):
        return (
            f"{ERROR_PREFIX} window_minutes must be a whole number of minutes, "
            f"got {window_minutes!r}."
        )

    if math.isnan(as_float) or as_float != int(as_float):
        return (
            f"{ERROR_PREFIX} window_minutes must be a whole number of minutes, "
            f"got {window_minutes!r}."
        )

    window = int(as_float)
    if not MIN_WINDOW_MINUTES <= window <= MAX_WINDOW_MINUTES:
        return (
            f"{ERROR_PREFIX} window_minutes must be between {MIN_WINDOW_MINUTES} "
            f"and {MAX_WINDOW_MINUTES}, got {window}."
        )

    target = base_url or DEFAULT_BASE_URL
    end = time.time()
    start = end - window * 60

    try:
        payload = fetch_range(
            build_query(metric), start, end, choose_step(window), target, client
        )
    except httpx.HTTPError as exc:
        return f"{ERROR_PREFIX} could not reach Prometheus at {target}: {exc}"
    except ValueError as exc:
        return f"{ERROR_PREFIX} Prometheus at {target} returned something that is not JSON: {exc}"

    return format_range(payload, metric, window)


#: The OpenAI tool definition for :func:`get_metric`. The enum is generated
#: from the allowlist, so the two can never disagree.
GET_METRIC_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_metric",
        "description": (
            "Read one metric from the webhook delivery service's Prometheus over a "
            "recent time window. Counters come back as a per-second rate, "
            "delivery_duration_seconds as a p95 in seconds, and gauges as raw "
            "values. Returns one block of text per series with first, last, min, "
            "max and a sample of points. Read-only: it cannot change anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "metric": {
                    "type": "string",
                    "enum": sorted(ALLOWED_METRICS),
                    "description": (
                        "Which metric to read. deliveries_claimable and "
                        "deliveries_scheduled are queue depth; deliveries_total is "
                        "delivery outcomes by outcome label; "
                        "delivery_duration_seconds is delivery latency; "
                        "worker_poll_cycles_total and worker_active_jobs show "
                        "whether workers are alive; up shows which targets are "
                        "being scraped."
                    ),
                },
                "window_minutes": {
                    "type": "integer",
                    "minimum": MIN_WINDOW_MINUTES,
                    "maximum": MAX_WINDOW_MINUTES,
                    "description": "How many minutes back to look, from 1 to 60.",
                },
            },
            "required": ["metric", "window_minutes"],
            "additionalProperties": False,
        },
    },
}
