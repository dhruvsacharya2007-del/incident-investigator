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
from dataclasses import dataclass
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

#: The api process also exports the worker_* families, permanently at 0,
#: because they share one prom-client registry. Those series are not just noise
#: — a zero poll-cycle rate reads exactly like a dead worker — so worker_*
#: metrics are filtered to the processes that actually run the loop.
WORKER_ROLE_SELECTOR = '{role="worker"}'
WORKER_PREFIX = "worker_"

MIN_WINDOW_MINUTES = 1
MAX_WINDOW_MINUTES = 60

#: Lookback for rate() and for the histogram's bucket rates. The lab scrapes
#: every 5s, so 1m covers about 12 samples — enough to be stable, short enough
#: to show a change arriving.
RATE_WINDOW = "1m"

#: How many points to print per series. Statistics are computed over every
#: point returned, not just these.
MAX_POINTS_SHOWN = 10

#: A series is called stale, or late to start, when its gap from the window's
#: edge exceeds this many steps. Prometheus aligns range points to the step, so
#: the last point can legitimately sit one step short of the end; two steps
#: leaves a step of slack.
EDGE_TOLERANCE_STEPS = 2

#: Floor for that tolerance, so a short window with a 5s step does not report
#: ordinary scrape lag as an outage.
MIN_EDGE_TOLERANCE_SECONDS = 30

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
    selector = WORKER_ROLE_SELECTOR if metric.startswith(WORKER_PREFIX) else ""

    if kind == COUNTER:
        return f"rate({metric}{selector}[{RATE_WINDOW}])"

    if kind == HISTOGRAM:
        # Summed by le and outcome: the quantile needs the whole bucket ladder,
        # and outcome is the label worth keeping them apart by.
        return (
            f"histogram_quantile({QUANTILE}, sum by (le, outcome) "
            f"(rate({metric}_bucket{selector}[{RATE_WINDOW}])))"
        )

    return f"{metric}{selector}"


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


def _format_clock(timestamp: float) -> str:
    """Wall clock in UTC. Always UTC: the lab, the model and the reader may
    each sit in a different zone, and a diagnosis is about ordering events."""
    return time.strftime("%H:%M:%S", time.gmtime(timestamp))


def _format_gap(seconds: float) -> str:
    """A duration a model can read: 45s, 5m, 1h 5m."""
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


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
    clock = _format_clock(float(timestamp))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return f"{clock} ?"
    return f"{clock} {'NaN' if math.isnan(value) else _format_number(value)}"


def _edge_notes(
    points: list[Any], window_start: float, window_end: float, tolerance: float
) -> list[str]:
    """Flag a series that stops early or starts late inside the window.

    A series that simply ends is the signal that something died — a worker that
    stopped scraping leaves its last point behind and nothing after it. Reported
    loudly, because the absence is easy for a model to read as "nothing to see".
    """
    notes: list[str] = []
    timestamps = []
    for point in points:
        try:
            timestamps.append(float(point[0]))
        except (TypeError, ValueError, IndexError):
            continue
    if not timestamps:
        return notes

    first, last = min(timestamps), max(timestamps)

    if window_end - last > tolerance:
        notes.append(
            f"STOPPED REPORTING at {_format_clock(last)} UTC, "
            f"{_format_gap(window_end - last)} before the window ended"
        )

    if first - window_start > tolerance:
        notes.append(
            f"STARTED REPORTING at {_format_clock(first)} UTC, "
            f"{_format_gap(first - window_start)} after the window began"
        )

    return notes


def format_range(
    payload: dict[str, Any],
    metric: str,
    window_minutes: int,
    window_end: float,
) -> str:
    """Turn a ``query_range`` payload into compact text for the model.

    Knows nothing about Prometheus the server — only the shape of its reply —
    so a recorded payload formats identically to a live one. ``window_end`` is
    the instant the query asked about, needed to tell a series that is merely
    short from one that stopped reporting partway through.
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

    step = choose_step(window_minutes)
    tolerance = max(EDGE_TOLERANCE_STEPS * step, MIN_EDGE_TOLERANCE_SECONDS)
    window_start = window_end - window_minutes * 60

    header = (
        f"{metric} over the last {window_minutes} minutes, ending "
        f"{_format_clock(window_end)} UTC "
        f"({describe_units(metric)}, {len(series_list)} series, times in UTC)"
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

        for note in _edge_notes(points, window_start, window_end, tolerance):
            lines.append(f"    {note}")

        shown = " | ".join(_format_point(p) for p in _thin(points, MAX_POINTS_SHOWN))
        lines.append(f"    points (UTC): {shown}")

    return "\n".join(lines)


@dataclass(frozen=True)
class Recording:
    """Recorded metrics to read instead of live Prometheus.

    ``metrics`` maps a metric name to ``{"query": ..., "payload": ...}``, exactly
    as a recording stores it. ``end_time`` is the instant the recording stopped,
    which becomes "now" for every window measured against it.

    This module never opens a file. The caller loads a recording and passes the
    data in, so nothing here knows where recordings are kept.
    """

    metrics: dict[str, Any]
    end_time: float


def _slice_payload(payload: dict[str, Any], start: float, end: float) -> dict[str, Any]:
    """A copy of ``payload`` holding only points inside [start, end].

    A series falling entirely outside the window is kept with no points rather
    than dropped, so the formatter still names it: a series that exists but has
    nothing to say in this window is itself informative.
    """
    result = []
    for series in payload.get("data", {}).get("result", []) or []:
        kept = []
        for point in series.get("values", []) or []:
            try:
                at = float(point[0])
            except (TypeError, ValueError, IndexError):
                continue
            if start <= at <= end:
                kept.append(point)
        result.append({**series, "values": kept})
    return {**payload, "data": {**payload.get("data", {}), "result": result}}


def _earliest_timestamp(payload: dict[str, Any]) -> float | None:
    earliest = None
    for series in payload.get("data", {}).get("result", []) or []:
        for point in series.get("values", []) or []:
            try:
                at = float(point[0])
            except (TypeError, ValueError, IndexError):
                continue
            if earliest is None or at < earliest:
                earliest = at
    return earliest


def _replay(metric: str, window: int, recording: Recording) -> str:
    """Answer from a recording, through the same formatter as a live read."""
    entry = recording.metrics.get(metric)
    if entry is None:
        available = ", ".join(sorted(recording.metrics)) or "none"
        return (
            f"{ERROR_PREFIX} no data is available for {metric!r}. "
            f"Data is available for: {available}."
        )

    if "payload" not in entry and "error" in entry:
        return f"{ERROR_PREFIX} reading {metric} failed: {entry['error']}"

    expected = build_query(metric)
    recorded = entry.get("query")
    if recorded != expected:
        # An operator-facing mismatch: data captured by an older build of
        # build_query. Answering from it would quietly reproduce whatever that
        # build got wrong, so it is refused rather than served.
        return (
            f"{ERROR_PREFIX} the stored data for {metric} was gathered with a "
            f"different query and cannot be compared. Stored: {recorded!r}. "
            f"Expected: {expected!r}."
        )

    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return f"{ERROR_PREFIX} the stored data for {metric} is unreadable."

    window_start = recording.end_time - window * 60
    sliced = _slice_payload(payload, window_start, recording.end_time)
    text = format_range(sliced, metric, window, recording.end_time)

    earliest = _earliest_timestamp(payload)
    tolerance = EDGE_TOLERANCE_STEPS * choose_step(window)
    if earliest is not None and earliest - window_start > tolerance:
        note = (
            f"NOTE: data begins at {_format_clock(earliest)} UTC, "
            f"{_format_gap(earliest - window_start)} after the start of the "
            f"{window}-minute window requested. There is no data before then."
        )
        return f"{note}\n{text}"

    return text


def get_metric(
    metric: str,
    window_minutes: int,
    *,
    source: Recording | None = None,
    base_url: str | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Read one allowed metric over a recent window and describe it as text.

    Args:
        metric: A key of :data:`ALLOWED_METRICS`. Raw PromQL is never accepted.
        window_minutes: How far back to look, 1 to 60.
        source: A :class:`Recording` to read instead of live Prometheus. Its
            ``end_time`` is treated as "now", so the window is measured back
            from the end of the recording, not from the real clock.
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

    if math.isnan(as_float) or math.isinf(as_float) or as_float != int(as_float):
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

    if source is not None:
        return _replay(metric, window, source)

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

    return format_range(payload, metric, window, end)


#: What each metric does and does not show. A model that reads
#: worker_active_jobs == 0 as "the worker is dead" will diagnose the wrong
#: fault, so each entry states its blind spot as plainly as its use.
METRIC_DESCRIPTIONS: dict[str, str] = {
    "up": (
        "Whether Prometheus can reach each process: 1 or 0, one series per "
        "target. When a process dies, its series may go to 0 briefly and then "
        "disappear, because the target is dropped from service discovery. A "
        "series reported as STOPPED REPORTING therefore means that process "
        "could not be reached — it never means the process is healthy, and the "
        "absence of a 0 is not evidence that nothing died. It cannot show "
        "whether a reachable process is doing any useful work."
    ),
    "worker_poll_cycles_total": (
        "Whether the worker delivery loop is running, as a per-second rate. "
        "About 1 per second when idle; much lower when deliveries are slow, "
        "because a cycle spends its time delivering rather than polling. A rate "
        "of 0 means the loop has stopped. Only worker processes are returned. "
        "It cannot show whether deliveries are succeeding, only that the loop "
        "is turning."
    ),
    "worker_active_jobs": (
        "Deliveries in progress right now. 0 is entirely normal when idle, so "
        "this does NOT show whether a worker is alive — use up or "
        "worker_poll_cycles_total for that. Sustained high values mean "
        "deliveries are taking a long time to finish. Only worker processes are "
        "returned."
    ),
    "deliveries_claimable": (
        "Deliveries ready to be picked up now — the queue depth that matters "
        "for a backlog. Reported by the api process only, so expect exactly one "
        "series. Rising means work is arriving faster than it is drained. It "
        "cannot show why it is rising."
    ),
    "deliveries_scheduled": (
        "Deliveries waiting for a future retry time, not yet claimable. A large "
        "value next to a small deliveries_claimable means work is failing and "
        "backing off rather than queueing up. It cannot distinguish a first "
        "attempt scheduled ahead from a retry after a failure."
    ),
    "deliveries_total": (
        "Delivery attempts by outcome as a per-second rate, labelled success, "
        "retryable and so on. A rate of 0 across every outcome means nothing is "
        "being delivered at all. It counts attempts rather than distinct "
        "deliveries, so retries inflate it and it cannot tell a first attempt "
        "from a retry. A missing outcome label means that outcome has never "
        "occurred at all — not that it occurred zero times recently."
    ),
    "delivery_duration_seconds": (
        "Delivery latency as a p95 in seconds, labelled by outcome. It returns "
        "NaN when nothing was delivered during the window, because a quantile "
        "over no observations is undefined — so it cannot show whether anything "
        "is alive, only how slow real deliveries were when they happened."
    ),
}

#: The OpenAI tool definition for :func:`get_metric`. The enum and the per-metric
#: guidance are both generated from the allowlist, so they cannot disagree.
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
                    "description": "Which metric to read.\n\n"
                    + "\n".join(
                        f"- {name}: {METRIC_DESCRIPTIONS[name]}"
                        for name in sorted(ALLOWED_METRICS)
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
