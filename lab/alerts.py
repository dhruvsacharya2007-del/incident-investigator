"""Alert text: the symptom only, never the cause.

Deliberately narrow. An alert says that deliveries are not arriving and how
deep the queue is — nothing about which process stopped, which target went
quiet, or what the database is doing. Those are findings, and naming them in
the alert would hand the investigator its conclusion.

Built from the *recorded window* rather than an instant query, so the figures
cannot disagree with the evidence recorded beside them.
"""

from __future__ import annotations

from typing import Any

#: A series whose last point is this far short of the window's end has stopped.
STALE_TOLERANCE_SECONDS = 30


def _series(metrics: dict[str, Any], metric: str) -> list[dict[str, Any]]:
    entry = metrics.get(metric) or {}
    payload = entry.get("payload") or {}
    return payload.get("data", {}).get("result", []) or []


def _floats(series: dict[str, Any]) -> list[float]:
    values = []
    for point in series.get("values", []):
        try:
            value = float(point[1])
        except (TypeError, ValueError, IndexError):
            continue
        if value == value:  # drop NaN
            values.append(value)
    return values


def _last_timestamp(series: dict[str, Any]) -> float | None:
    points = series.get("values") or []
    try:
        return float(points[-1][0])
    except (TypeError, ValueError, IndexError):
        return None


def _is_stale(series: dict[str, Any], window_end: float) -> bool:
    """True when this series stopped before the window ended."""
    last_at = _last_timestamp(series)
    return last_at is not None and (window_end - last_at) > STALE_TOLERANCE_SECONDS


def _sum_of_last(
    metrics: dict[str, Any],
    metric: str,
    window_end: float,
    outcome: str | None = None,
) -> float:
    """Sum the newest value of every series that is still reporting.

    Series that stopped are excluded, not counted at their final value. A killed
    worker's rate series keeps its last pre-death reading, so including it would
    report deliveries still succeeding at the exact moment nothing is being
    delivered at all.
    """
    total = 0.0
    for series in _series(metrics, metric):
        if outcome and series.get("metric", {}).get("outcome") != outcome:
            continue
        if _is_stale(series, window_end):
            continue
        values = _floats(series)
        if values:
            total += values[-1]
    return total


def _peak(metrics: dict[str, Any], metric: str) -> float:
    peak = 0.0
    for series in _series(metrics, metric):
        values = _floats(series)
        if values:
            peak = max(peak, max(values))
    return peak


def build_alert(incident_id: str, metrics: dict[str, Any], window_end: float) -> str:
    """Queue depth and delivery rates. Nothing else."""
    claimable_peak = _peak(metrics, "deliveries_claimable")
    claimable_last = _sum_of_last(metrics, "deliveries_claimable", window_end)
    scheduled_peak = _peak(metrics, "deliveries_scheduled")
    success = _sum_of_last(metrics, "deliveries_total", window_end, "success")
    retryable = _sum_of_last(metrics, "deliveries_total", window_end, "retryable")

    lines = [
        f"ALERT: webhook-delivery / delivery-health ({incident_id})",
        "",
        f"deliveries_claimable   peak {claimable_peak:.0f}, now {claimable_last:.0f}",
        f"deliveries_scheduled   peak {scheduled_peak:.0f}",
        f"success rate           {success:.2f}/s",
        f"retryable rate         {retryable:.2f}/s",
        "",
    ]

    symptoms = []
    if success <= 0.01:
        symptoms.append("No deliveries have completed successfully.")
    if claimable_peak >= 20:
        symptoms.append(
            f"The claimable queue reached {claimable_peak:.0f} and is not draining."
        )
    if retryable > 0.01:
        symptoms.append(f"Deliveries are being retried at {retryable:.2f}/s.")
    if not symptoms:
        symptoms.append("Delivery throughput has changed and has not recovered.")

    lines.extend(symptoms)
    lines.append("")
    lines.append("Deliveries are not reaching subscribers as expected. Please investigate.")
    return "\n".join(lines) + "\n"
