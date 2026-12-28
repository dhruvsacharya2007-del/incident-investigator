"""Gather what an engineer would have: metrics, logs and database state.

Everything written here passes through :mod:`lab.scrub` first. Nothing in this
module knows which fault is active, which is why it cannot leak one.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from typing import Any

from investigator.tools import ALLOWED_METRICS, build_query
from lab import db, prom
from lab.containers import logs_between
from lab.scrub import clean, clean_text

#: 5s matches the lab's scrape interval: no interpolation, no lost detail.
STEP_SECONDS = 5

#: Only these compose services. The receiver is never read: its logs would say
#: which mode it was asked for.
LOG_SERVICES = ("api", "worker")

#: Short enough that a blocked table is reported rather than waited on.
DB_TIMEOUT_MS = 3000


def utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="seconds")


def collect_metrics(start: float, end: float, step: int = STEP_SECONDS) -> dict[str, Any]:
    """Raw query_range payloads for every allowed metric, built by build_query."""
    collected: dict[str, Any] = {}
    for metric in sorted(ALLOWED_METRICS):
        query = build_query(metric)
        try:
            payload = prom.range_query(query, start, end, step)
        except Exception as exc:  # a recording must not die on one metric
            collected[metric] = {"query": query, "error": str(exc)}
            continue
        collected[metric] = {"query": query, "payload": payload}
    return collected


def collect_logs(start: float, end: float) -> list[dict[str, Any]]:
    """Structured log lines from api and worker only, scrubbed.

    Query strings are stripped, so a delivery URL records which endpoint was
    called but not what was asked of it.
    """
    records: list[dict[str, Any]] = []
    for service in LOG_SERVICES:
        for line in logs_between(service, start, end):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                records.append({"service": service, "raw": clean_text(line)})
                continue
            if isinstance(parsed, dict):
                parsed = clean(parsed)
                parsed.setdefault("service", service)
                records.append(parsed)
            else:
                records.append({"service": service, "value": clean(parsed)})
    return records


def collect_db() -> dict[str, Any]:
    """Delivery counts, oldest pending age, breaker state, activity and locks.

    Every query carries a statement timeout, and a timeout is stored as the
    result. The recorder's own session is excluded from pg_stat_activity and
    pg_locks via pg_backend_pid(), so the observer never appears in its own
    observation. Real query text is kept: an engineer would see it.
    """
    return {
        "statement_timeout_ms": DB_TIMEOUT_MS,
        "delivery_counts_by_status": db.query_json(
            "select status::text as status, count(*)::int as count "
            "from deliveries group by status order by status",
            timeout_ms=DB_TIMEOUT_MS,
        ),
        "oldest_pending": db.query_json(
            "select min(\"createdAt\")::text as oldest_created_at, "
            "round(extract(epoch from (now() - min(\"createdAt\"))))::int as age_seconds, "
            "count(*)::int as pending_count "
            "from deliveries where status = 'PENDING'",
            timeout_ms=DB_TIMEOUT_MS,
        ),
        "breaker_state": db.query_json(
            'select id, "failureCount"::int as failure_count, '
            '"breakerOpenUntil"::text as breaker_open_until, enabled '
            "from endpoints order by id",
            timeout_ms=DB_TIMEOUT_MS,
        ),
        "pg_stat_activity": db.query_json(
            "select pid, application_name, state, wait_event_type, wait_event, "
            "round(extract(epoch from (now() - query_start)))::int as query_age_seconds, "
            "query "
            "from pg_stat_activity "
            "where datname = current_database() and pid <> pg_backend_pid() "
            "order by pid",
            timeout_ms=DB_TIMEOUT_MS,
        ),
        "pg_locks": db.query_json(
            "select l.pid, l.mode, l.granted, c.relname as relation, "
            "a.application_name "
            "from pg_locks l "
            "left join pg_class c on c.oid = l.relation "
            "left join pg_stat_activity a on a.pid = l.pid "
            "where l.pid <> pg_backend_pid() and c.relname is not null "
            "and c.relname in ('deliveries', 'events', 'delivery_attempts', 'endpoints') "
            "order by l.pid, c.relname",
            timeout_ms=DB_TIMEOUT_MS,
        ),
    }


def write_json(path, value) -> None:
    path.write_text(json.dumps(clean(value), indent=2, sort_keys=False) + "\n")


def write_jsonl_gz(path, records) -> None:
    """One JSON object per line, gzipped.

    Logs dominate a recording's size: three uncompressed incidents came to
    ~8 MB, so 24 would add roughly 70 MB to the repository. They compress about
    tenfold, being highly repetitive JSON.
    """
    with gzip.open(path, "wt", compresslevel=9) as handle:
        for record in records:
            handle.write(json.dumps(clean(record)) + "\n")
