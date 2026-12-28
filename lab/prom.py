"""Prometheus queries for the recorder: raw payloads, kept verbatim."""

from __future__ import annotations

from typing import Any

import httpx

BASE_URL = "http://localhost:9090"
TIMEOUT_SECONDS = 15.0


def range_query(query: str, start: float, end: float, step: int) -> dict[str, Any]:
    """The raw ``query_range`` payload, unmodified, for recording."""
    with httpx.Client(timeout=TIMEOUT_SECONDS) as client:
        response = client.get(
            f"{BASE_URL}/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": step},
        )
    response.raise_for_status()
    return response.json()


def instant(query: str) -> list[dict[str, Any]]:
    """Current value of a query, for health checks."""
    with httpx.Client(timeout=TIMEOUT_SECONDS) as client:
        response = client.get(f"{BASE_URL}/api/v1/query", params={"query": query})
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") != "success":
        return []
    return payload.get("data", {}).get("result", [])


def instant_values(query: str) -> list[float]:
    values = []
    for series in instant(query):
        try:
            values.append(float(series["value"][1]))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return values
