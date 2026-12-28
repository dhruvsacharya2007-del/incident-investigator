"""The three endpoints the recordings deliver to.

Each gets its own event type, so one posted event produces exactly one
delivery: 5 events per second is 5 deliveries per second in total, not 15.

All three are given the receiver's own signing secret. Without that, only the
one endpoint whose secret already matched would verify and the other two would
collect 401s — a "healthy" baseline that was never healthy. The secret is read
from the receiver's environment and is never written anywhere.
"""

from __future__ import annotations

from lab import db
from lab.containers import LabError, containers, env_value

#: One event type per endpoint, in a fixed order.
EVENT_TYPES = ("lab.alpha", "lab.beta", "lab.gamma")

RECEIVER_URL = "http://receiver:4000/webhook"
RECEIVER_SECRET_VAR = "WEBHOOK_SECRET"


def receiver_secret() -> str:
    found = containers("receiver", running_only=True)
    if not found:
        raise LabError("the webhook-lab receiver container is not running")
    return env_value(found[0], RECEIVER_SECRET_VAR)


def configure() -> list[dict[str, str]]:
    """Point every endpoint at the receiver, one event type each, secrets aligned.

    Returns one entry per endpoint: id, event_type and the query-free url.
    """
    rows = db.query_json('select id from endpoints order by id')
    if rows["status"] != "ok":
        raise LabError(f"could not read endpoints: {rows}")

    ids = [row["id"] for row in rows["rows"]]
    if len(ids) < len(EVENT_TYPES):
        raise LabError(
            f"expected at least {len(EVENT_TYPES)} endpoints, found {len(ids)}"
        )
    ids = ids[: len(EVENT_TYPES)]

    secret = receiver_secret()
    for endpoint_id, event_type in zip(ids, EVENT_TYPES):
        db.execute(
            "update endpoints set "
            f"url = '{RECEIVER_URL}', "
            f"\"signingSecret\" = '{secret}', "
            f"\"eventTypes\" = ARRAY['{event_type}'], "
            "enabled = true, "
            '"failureCount" = 0, '
            '"breakerOpenUntil" = null '
            f"where id = '{endpoint_id}'"
        )

    # Any surplus endpoints are disabled so they cannot add deliveries.
    if len(rows["rows"]) > len(EVENT_TYPES):
        keep = "', '".join(ids)
        db.execute(f"update endpoints set enabled = false where id not in ('{keep}')")

    return [
        {"id": endpoint_id, "event_type": event_type, "url": RECEIVER_URL}
        for endpoint_id, event_type in zip(ids, EVENT_TYPES)
    ]


def reset_database() -> dict[str, int]:
    """Empty the lab's delivery history and clear every breaker.

    Rows only. The ``webhook_webhook_pgdata`` volume is never touched, and the
    compose project label is checked before any statement runs, because this is
    the most destructive thing in the lab.
    """
    from lab.containers import require_in_project, require_project_present

    require_project_present()
    require_in_project(db.postgres_container())

    db.execute("delete from delivery_attempts")
    db.execute("delete from deliveries")
    db.execute("delete from events")
    db.execute('update endpoints set "failureCount" = 0, "breakerOpenUntil" = null')

    counts = db.query_json(
        "select "
        "(select count(*) from events)::int as events, "
        "(select count(*) from deliveries)::int as deliveries, "
        "(select count(*) from delivery_attempts)::int as attempts"
    )
    return counts["rows"][0] if counts["status"] == "ok" else {}


def breaker_state() -> dict:
    """Breaker columns only — never the signing secret."""
    return db.query_json(
        'select id, "failureCount"::int as failure_count, '
        '"breakerOpenUntil"::text as breaker_open_until, enabled '
        "from endpoints order by id"
    )
