"""A steady trickle of events into the api, on a background thread.

Every request carries a timeout. During the database-lock fault the api cannot
answer at all, so timeouts and connection errors are expected and are counted
rather than raised.
"""

from __future__ import annotations

import itertools
import threading
import time
import uuid

import httpx

API_BASE_URL = "http://localhost:3000"
EVENTS_PER_SECOND = 5.0
REQUEST_TIMEOUT_SECONDS = 3.0


class Traffic:
    """Posts events round-robin across the endpoints' event types."""

    def __init__(
        self,
        event_types,
        *,
        rate_per_second: float = EVENTS_PER_SECOND,
        base_url: str = API_BASE_URL,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self.event_types = list(event_types)
        self.interval = 1.0 / rate_per_second
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.posted = 0
        self.rejected = 0
        self.timed_out = 0
        self.unreachable = 0

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="lab-traffic", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def __enter__(self) -> "Traffic":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()

    # -- the loop ----------------------------------------------------------

    def _run(self) -> None:
        cycle = itertools.cycle(self.event_types)
        next_at = time.monotonic()
        with httpx.Client(timeout=self.timeout) as client:
            while not self._stop.is_set():
                self._post_one(client, next(cycle))
                next_at += self.interval
                delay = next_at - time.monotonic()
                if delay > 0:
                    self._stop.wait(delay)
                else:
                    # Fell behind (the api is slow or blocked); do not try to
                    # catch up, or recovery arrives as a burst.
                    next_at = time.monotonic()

    def _post_one(self, client: httpx.Client, event_type: str) -> None:
        try:
            response = client.post(
                f"{self.base_url}/events",
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": str(uuid.uuid4()),
                },
                json={"eventType": event_type, "payload": {"amount": 2000}},
            )
        except httpx.TimeoutException:
            self.timed_out += 1
            return
        except httpx.HTTPError:
            self.unreachable += 1
            return

        if response.status_code < 300:
            self.posted += 1
        else:
            self.rejected += 1

    # -- reporting ---------------------------------------------------------

    def summary(self) -> dict[str, int]:
        return {
            "posted": self.posted,
            "rejected": self.rejected,
            "timed_out": self.timed_out,
            "unreachable": self.unreachable,
        }
