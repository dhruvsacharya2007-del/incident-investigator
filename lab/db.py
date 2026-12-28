"""psql access to the lab database, always with a statement timeout.

The database-lock fault holds ACCESS EXCLUSIVE on ``deliveries``, which blocks
readers. So every query here carries a timeout, and a timeout is returned as a
*result* rather than raised: "this query could not complete" is itself the
evidence an engineer would have.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from lab.containers import LabError, containers, require_in_project

DB_USER = "webhook"
DB_NAME = "webhook_db"

#: application_name for the recorder's own sessions, so they can be left out of
#: pg_stat_activity and pg_locks.
RECORDER_APP_NAME = "incident-recorder"

#: The lock session deliberately keeps psql's ordinary default application_name.
#: A name like "fault-injector" would hand the answer to the investigator.
LOCK_APP_NAME = "psql"

DEFAULT_TIMEOUT_MS = 3000

_TIMEOUT_MARKERS = (
    "canceling statement due to statement timeout",
    "statement timeout",
)


def _json_part(stdout: str) -> str | None:
    """The JSON document inside psql's output, ignoring any command tag.

    json_agg wraps across lines, so everything from the first bracket onward is
    kept rather than only the first line.

    Returns None when there is no JSON at all. It must not fall back to "[]":
    every query here is wrapped in json_agg and so returns at least an empty
    array, which means "no JSON" can only be a failure — and reporting it as
    "no rows" would hand the investigator an empty table as if it were a
    measurement.
    """
    text = stdout.strip()
    # The earliest of either opener, not the first one tried: a document like
    # {"a":[1]} would otherwise be cut at the inner bracket.
    starts = [index for index in (text.find("["), text.find("{")) if index != -1]
    if not starts:
        return None
    return text[min(starts) :]


def postgres_container() -> str:
    found = containers("postgres", running_only=True)
    if not found:
        raise LabError("the webhook-lab postgres container is not running")
    return found[0]


def _psql(sql: str, *, app_name: str, timeout_ms: int | None) -> subprocess.CompletedProcess:
    name = postgres_container()
    require_in_project(name)
    prefix = f"set statement_timeout = {int(timeout_ms)}; " if timeout_ms else ""
    return subprocess.run(
        [
            "docker", "exec",
            "-e", f"PGAPPNAME={app_name}",
            name,
            "psql", "-U", DB_USER, "-d", DB_NAME,
            # -q suppresses command tags; without it the SET above prints "SET"
            # on the first line and the JSON no longer parses.
            "-At", "-q", "-v", "ON_ERROR_STOP=1",
            "-c", prefix + sql,
        ],
        capture_output=True,
        text=True,
        timeout=max(30.0, ((timeout_ms or 0) / 1000.0) + 20.0),
    )


def execute(sql: str, *, app_name: str = RECORDER_APP_NAME, timeout_ms: int | None = DEFAULT_TIMEOUT_MS) -> None:
    """Run a statement for its effect. Raises on failure."""
    result = _psql(sql, app_name=app_name, timeout_ms=timeout_ms)
    if result.returncode != 0:
        raise LabError(f"psql failed: {result.stderr.strip()}")


def query_json(
    sql: str,
    *,
    app_name: str = RECORDER_APP_NAME,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> dict[str, Any]:
    """Run a SELECT and return its rows, or record why it could not run.

    Returns a dict with ``status`` of ``ok``, ``timeout`` or ``error``. A
    timeout is a legitimate observation about a blocked table, not a bug.
    """
    wrapped = f"select coalesce(json_agg(t), '[]'::json)::text from ({sql}) t"
    result = _psql(wrapped, app_name=app_name, timeout_ms=timeout_ms)

    if result.returncode == 0:
        payload = _json_part(result.stdout)
        if payload is None:
            return {
                "status": "error",
                "error": "psql exited cleanly but returned no JSON document",
                "stdout_head": result.stdout.strip()[:200],
            }
        try:
            return {"status": "ok", "rows": json.loads(payload)}
        except json.JSONDecodeError as exc:
            return {"status": "error", "error": f"unparsable result: {exc}"}

    stderr = result.stderr.strip()
    if any(marker in stderr.lower() for marker in _TIMEOUT_MARKERS):
        return {
            "status": "timeout",
            "statement_timeout_ms": timeout_ms,
            "detail": "the query did not complete; the table was not readable in time",
        }
    return {"status": "error", "error": stderr}


def scalar(sql: str, *, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> str | None:
    result = _psql(sql, app_name=RECORDER_APP_NAME, timeout_ms=timeout_ms)
    if result.returncode != 0:
        return None
    return result.stdout.strip()
