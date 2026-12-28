"""The three faults, each able to injure the lab and put it back.

Every fault is a context manager whose ``__exit__`` heals, so an exception or a
Ctrl+C inside the recording still restores the stack. ``heal`` is written to be
safe to call twice: the recorder calls it again from its own finally block.

Nothing here writes to the incident folder. What each fault actually did goes
to the labels folder, which the investigator never sees.
"""

from __future__ import annotations

import subprocess
import time

from lab import db, prom
from lab.containers import (
    LabError,
    containers,
    is_running,
    kill,
    require_in_project,
    start,
    wait_running,
)
from lab.endpoints import RECEIVER_URL

HEAL_TIMEOUT_SECONDS = 120.0


def _wait_until(predicate, timeout: float, description: str, interval: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(interval)
    raise LabError(f"timed out waiting for {description}")


class Fault:
    """Base class. Subclasses say what they broke, in labels only."""

    name = "fault"
    true_cause = ""
    symptom_hint = ""

    def __init__(self) -> None:
        self.details: dict = {}
        self._active = False

    def inject(self) -> dict:
        raise NotImplementedError

    def heal(self) -> None:
        raise NotImplementedError

    def verify_healthy(self) -> dict:
        raise NotImplementedError

    def __enter__(self) -> "Fault":
        self.details = self.inject()
        self._active = True
        return self

    def __exit__(self, *exc_info) -> None:
        if self._active:
            self.heal()
            self._active = False


class WorkersDown(Fault):
    """SIGKILL both workers: they stop mid-flight, with no clean shutdown."""

    name = "workers_down"
    true_cause = "worker_down"
    symptom_hint = "queue grows, nothing is delivered"

    def __init__(self) -> None:
        super().__init__()
        self.killed: list[str] = []

    def inject(self) -> dict:
        self.killed = containers("worker", running_only=True)
        if not self.killed:
            raise LabError("no running worker containers to kill")
        for name in self.killed:
            kill(name)
        return {"killed_containers": sorted(self.killed)}

    def heal(self) -> None:
        for name in self.killed or containers("worker"):
            require_in_project(name)
            if not is_running(name):
                start(name)
            wait_running(name, timeout=HEAL_TIMEOUT_SECONDS)
        _wait_until(
            lambda: len(
                [v for v in prom.instant_values('rate(worker_poll_cycles_total{role="worker"}[1m])') if v > 0]
            )
            >= 1,
            HEAL_TIMEOUT_SECONDS,
            "a worker to start polling again",
        )

    def verify_healthy(self) -> dict:
        running = containers("worker", running_only=True)
        rates = prom.instant_values('rate(worker_poll_cycles_total{role="worker"}[1m])')
        return {
            "workers_running": len(running),
            "workers_polling": len([r for r in rates if r > 0]),
            "healthy": len(running) >= 1 and any(r > 0 for r in rates),
        }


class ReceiverTimeout(Fault):
    """Point every endpoint at the receiver's hanging path.

    The query string naming that path is held here and in the labels folder
    only; everything written into the incident has its query strings stripped.
    """

    name = "receiver_timeout"
    true_cause = "receiver_timeout"
    symptom_hint = "deliveries hang, latency and retries climb"

    _SUFFIX = "?mode=timeout"

    def __init__(self) -> None:
        super().__init__()
        self.previous: dict[str, str] = {}

    def inject(self) -> dict:
        rows = db.query_json("select id, url from endpoints order by id")
        if rows["status"] != "ok":
            raise LabError(f"could not read endpoint urls: {rows}")
        self.previous = {row["id"]: row["url"] for row in rows["rows"]}

        db.execute(
            "update endpoints set url = split_part(url, '?', 1) || "
            f"'{self._SUFFIX}' where enabled = true"
        )
        return {
            "previous_urls": dict(self.previous),
            "url_suffix_applied": self._SUFFIX,
        }

    def heal(self) -> None:
        for endpoint_id, url in (self.previous or {}).items():
            clean_url = url.split("?", 1)[0] or RECEIVER_URL
            db.execute(f"update endpoints set url = '{clean_url}' where id = '{endpoint_id}'")
        if not self.previous:
            db.execute(f"update endpoints set url = '{RECEIVER_URL}'")
        db.execute('update endpoints set "failureCount" = 0, "breakerOpenUntil" = null')
        _wait_until(
            lambda: self.verify_healthy()["healthy"],
            HEAL_TIMEOUT_SECONDS,
            "endpoint urls to be query-free and deliveries to resume",
        )

    def verify_healthy(self) -> dict:
        rows = db.query_json(
            "select count(*)::int as with_query from endpoints where url like '%?%'"
        )
        with_query = rows["rows"][0]["with_query"] if rows["status"] == "ok" else -1
        success = sum(prom.instant_values('rate(deliveries_total{outcome="success"}[1m])'))
        return {
            "endpoints_with_query_string": with_query,
            "success_rate_per_second": round(success, 3),
            "healthy": with_query == 0 and success > 0,
        }


class DatabaseLock(Fault):
    """Hold ACCESS EXCLUSIVE on deliveries from an ordinary-looking session.

    The session keeps psql's default application_name and its real query text,
    because that is exactly what an engineer looking at pg_stat_activity would
    find.
    """

    name = "database_lock"
    true_cause = "database_lock"
    symptom_hint = "the api stops answering; metrics go flat rather than bad"

    _LOCK_SQL = "BEGIN; LOCK TABLE deliveries IN ACCESS EXCLUSIVE MODE;\n"

    def __init__(self) -> None:
        super().__init__()
        self.process: subprocess.Popen | None = None

    def inject(self) -> dict:
        container = db.postgres_container()
        require_in_project(container)
        self.process = subprocess.Popen(
            [
                "docker", "exec", "-i",
                "-e", f"PGAPPNAME={db.LOCK_APP_NAME}",
                container,
                "psql", "-U", db.DB_USER, "-d", db.DB_NAME,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.process.stdin.write(self._LOCK_SQL)
        self.process.stdin.flush()

        _wait_until(self._lock_is_held, 30.0, "the ACCESS EXCLUSIVE lock to appear", interval=1.0)
        return {
            "lock_mode": "AccessExclusiveLock",
            "lock_table": "deliveries",
            "session_application_name": db.LOCK_APP_NAME,
        }

    @staticmethod
    def _lock_is_held() -> bool:
        rows = db.query_json(
            "select count(*)::int as held from pg_locks l "
            "join pg_class c on c.oid = l.relation "
            "where c.relname = 'deliveries' and l.mode = 'AccessExclusiveLock' "
            "and l.granted",
            timeout_ms=2000,
        )
        return rows["status"] == "ok" and rows["rows"] and rows["rows"][0]["held"] > 0

    def heal(self) -> None:
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.stdin.write("ROLLBACK;\n\\q\n")
                self.process.stdin.flush()
                self.process.stdin.close()
            except (BrokenPipeError, ValueError):
                pass
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

        # Belt and braces: terminate any session still holding the table lock.
        db.execute(
            "select pg_terminate_backend(l.pid) from pg_locks l "
            "join pg_class c on c.oid = l.relation "
            "where c.relname = 'deliveries' and l.mode = 'AccessExclusiveLock' "
            "and l.pid <> pg_backend_pid()",
            timeout_ms=5000,
        )
        _wait_until(
            lambda: self.verify_healthy()["healthy"],
            HEAL_TIMEOUT_SECONDS,
            "the deliveries table to become readable again",
        )

    def verify_healthy(self) -> dict:
        readable = db.query_json("select count(*)::int as n from deliveries", timeout_ms=3000)
        return {
            "deliveries_readable": readable["status"] == "ok",
            "lock_still_held": self._lock_is_held(),
            "healthy": readable["status"] == "ok" and not self._lock_is_held(),
        }


ALL_FAULTS = (WorkersDown, ReceiverTimeout, DatabaseLock)
