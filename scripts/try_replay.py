"""Run the tool loop against one recorded incident.

    python -m scripts.try_replay incidents/incident_001

Reads alert.txt, metadata.json and metrics.json from the folder given, and lets
the model investigate through get_metric exactly as it would a live incident.

The model is never told its data is recorded. It is given the recording's end
time as the current time and nothing else, so it reasons about the incident
rather than about the exercise — and so a diagnosis here means the same thing
a diagnosis against live Prometheus would.

It never reads labels/. That folder holds the true cause and the time the
condition was applied; the whole point is to answer without it, so the loader
refuses a path that leads there.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import sys

from investigator.tools import Recording
from scripts.try_tool_call import banner, build_client, run_loop

#: Folders this script must never open, whatever it is pointed at.
FORBIDDEN_PARTS = ("labels",)

def system_message(now: datetime.datetime) -> str:
    """The investigator's instructions, carrying the clock but not its origin."""
    return (
        "You are an incident investigator for a webhook delivery service. You "
        "are given one alert and the get_metric tool, which reads measurements "
        "from the monitoring system. Read real measurements before you answer — "
        "do not guess at numbers, and quote the figures you were given.\n\n"
        f"The current time is {now.strftime('%Y-%m-%d %H:%M:%S')} UTC. A tool "
        "window is measured back from the current time."
    )


class ReplayError(RuntimeError):
    """The incident folder cannot be used."""


def load_recording(folder: pathlib.Path) -> tuple[str, Recording]:
    """The alert text and the recorded metrics for one incident.

    This is the only place that touches the filesystem: investigator/ is handed
    the data, never a path, so it cannot learn where recordings are kept.
    """
    resolved = folder.resolve()
    for part in resolved.parts:
        if part in FORBIDDEN_PARTS:
            raise ReplayError(
                f"refusing to read {folder}: it lies under a {part!r} folder, "
                "which holds the answers"
            )

    for name in ("alert.txt", "metadata.json", "metrics.json"):
        if not (resolved / name).is_file():
            raise ReplayError(f"{folder} has no {name}")

    alert = (resolved / "alert.txt").read_text()
    metadata = json.loads((resolved / "metadata.json").read_text())
    metrics = json.loads((resolved / "metrics.json").read_text())

    ended = metadata.get("recording_end_utc")
    if not ended:
        raise ReplayError(f"{folder}/metadata.json has no recording_end_utc")
    end_time = datetime.datetime.fromisoformat(ended).timestamp()

    return alert, Recording(metrics=metrics, end_time=end_time)


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python -m scripts.try_replay <incident folder>", file=sys.stderr)
        return 1

    folder = pathlib.Path(sys.argv[1])
    try:
        alert, recording = load_recording(folder)
    except (ReplayError, json.JSONDecodeError, ValueError) as exc:
        print(f"cannot replay {folder}: {exc}", file=sys.stderr)
        return 1

    client, model = build_client()
    if client is None:
        return 1

    ended_at = datetime.datetime.fromtimestamp(recording.end_time, datetime.timezone.utc)

    # Operator-facing only. None of this reaches the model.
    banner(f"ALERT — {folder}")
    print(alert)
    print(
        f"(replaying as {ended_at.isoformat(timespec='seconds')}; "
        f"{len(recording.metrics)} metrics available)"
    )

    messages: list[dict] = [
        {"role": "system", "content": system_message(ended_at)},
        {"role": "user", "content": alert},
    ]

    return run_loop(client, model, messages, source=recording)


if __name__ == "__main__":
    raise SystemExit(main())
