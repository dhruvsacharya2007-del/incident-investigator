"""Record incidents: a healthy stretch, a fault, a broken stretch, then heal.

Healing is guaranteed three ways: each fault is a context manager, the recorder
wraps every incident in try/finally, and SIGINT/SIGTERM are trapped so Ctrl+C
unwinds through the same path rather than killing the process mid-fault.

    python -m lab.record --trial
    python -m lab.record

The incident folder gets only what an engineer would have. What was actually
done, and when, goes to labels/, which the investigator never reads.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import signal
import sys
import time

from lab import collect, db, prom
from lab.alerts import build_alert
from lab.containers import LabError, require_project_present
from lab.endpoints import EVENT_TYPES, configure, receiver_secret, reset_database
from lab.scrub import find_secret_in_tree
from lab.faults import ALL_FAULTS
from lab.traffic import Traffic

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

FULL_HEALTHY_SECONDS = 300
FULL_BROKEN_SECONDS = 300
TRIAL_HEALTHY_SECONDS = 60
TRIAL_BROKEN_SECONDS = 60

#: Healthy traffic after the reset, before the recording window opens.
WARMUP_SECONDS = 90

#: How long to wait for the queue to drain before a recording starts.
DRAIN_TIMEOUT_SECONDS = 120


class Interrupted(Exception):
    """SIGINT or SIGTERM arrived; unwind so finally blocks heal."""


def _install_signal_handlers() -> None:
    def handler(signum, _frame):
        raise Interrupted(f"signal {signum}")

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, handler)


def say(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S', time.gmtime())}Z] {message}", flush=True)


def _queue_depth() -> float:
    claimable = prom.instant_values("deliveries_claimable")
    scheduled = prom.instant_values("deliveries_scheduled")
    return max(claimable or [0]) + max(scheduled or [0])


def wait_for_empty_queue(timeout: float = DRAIN_TIMEOUT_SECONDS) -> float:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        depth = _queue_depth()
        if depth <= 0:
            return depth
        time.sleep(5)
    return _queue_depth()


def sleep_with_progress(seconds: int, label: str) -> None:
    end = time.monotonic() + seconds
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(30.0, remaining))
        left = max(0, int(end - time.monotonic()))
        if left:
            say(f"  {label}: {left}s left")


def record_one(
    fault_class,
    incident_id: str,
    out_root: pathlib.Path,
    labels_root: pathlib.Path,
    healthy_seconds: int,
    broken_seconds: int,
) -> dict:
    """One full incident, start to finish, healed whatever happens."""
    incident_dir = out_root / incident_id
    incident_dir.mkdir(parents=True, exist_ok=True)
    labels_root.mkdir(parents=True, exist_ok=True)

    fault = fault_class()
    traffic = Traffic(EVENT_TYPES)
    label: dict = {
        "incident_id": incident_id,
        "true_cause": fault.true_cause,
        "fault_name": fault.name,
    }

    say(f"=== {incident_id}: {fault.name} ===")

    say("resetting the lab database (rows only; the volume is untouched)")
    label["reset_counts"] = reset_database()
    label["endpoints"] = configure()

    traffic.start()
    try:
        say(f"warm-up: {WARMUP_SECONDS}s of healthy traffic before recording")
        sleep_with_progress(WARMUP_SECONDS, "warm-up")

        depth = wait_for_empty_queue()
        say(f"queue depth before recording: {depth:.0f}")
        label["queue_depth_at_start"] = depth

        recording_start = time.time()
        say(f"recording opens at {collect.utc(recording_start)}")
        say(f"healthy phase: {healthy_seconds}s")
        sleep_with_progress(healthy_seconds, "healthy")

        injected_at = time.time()
        say(f"applying the condition at {collect.utc(injected_at)}")
        label["applied_at_utc"] = collect.utc(injected_at)
        label["applied_at_epoch"] = injected_at

        try:
            label["details"] = fault.inject()
            say(f"broken phase: {broken_seconds}s")
            sleep_with_progress(broken_seconds, "broken")

            recording_end = time.time()
            say("collecting")

            # Metrics first: the alert is derived from the recorded window, so
            # it cannot disagree with the evidence beside it.
            metrics = collect.collect_metrics(recording_start, recording_end)
            alert = build_alert(incident_id, metrics, recording_end)
            database = collect.collect_db()
            logs = collect.collect_logs(recording_start, recording_end)

            (incident_dir / "alert.txt").write_text(alert)
            collect.write_json(
                incident_dir / "metadata.json",
                {
                    "incident_id": incident_id,
                    "recording_start_utc": collect.utc(recording_start),
                    "recording_end_utc": collect.utc(recording_end),
                    "duration_seconds": int(recording_end - recording_start),
                    "metrics_step_seconds": collect.STEP_SECONDS,
                    "log_services": list(collect.LOG_SERVICES),
                    "event_types": list(EVENT_TYPES),
                    "endpoint_count": len(EVENT_TYPES),
                },
            )
            collect.write_json(incident_dir / "metrics.json", metrics)
            collect.write_json(incident_dir / "db.json", database)
            collect.write_jsonl_gz(incident_dir / "logs.jsonl.gz", logs)

            leaked = find_secret_in_tree(incident_dir, receiver_secret())
            if leaked:
                raise LabError(
                    "the signing secret appears verbatim in the recording: "
                    + ", ".join(leaked)
                    + " — the recording is unusable and the run stops here"
                )
            say("secret scan: clean")

            label["recording_start_utc"] = collect.utc(recording_start)
            label["recording_end_utc"] = collect.utc(recording_end)
            label["log_record_count"] = len(logs)
            label["traffic_during_recording"] = traffic.summary()
        finally:
            say("healing")
            fault.heal()

        health = fault.verify_healthy()
        say(f"health after healing: {health}")
        label["health_after_heal"] = health
        if not health.get("healthy"):
            raise LabError(f"{fault.name} did not heal cleanly: {health}")
    finally:
        traffic.stop()
        say(f"traffic: {traffic.summary()}")

    (labels_root / f"{incident_id}.json").write_text(json.dumps(label, indent=2) + "\n")
    say(f"wrote {incident_dir} and {labels_root / (incident_id + '.json')}")
    return label


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", action="store_true", help="1 minute per phase, into a temp folder")
    parser.add_argument("--out", default=None, help="incident folder root")
    parser.add_argument("--labels", default=None, help="labels folder root")
    args = parser.parse_args()

    healthy = TRIAL_HEALTHY_SECONDS if args.trial else FULL_HEALTHY_SECONDS
    broken = TRIAL_BROKEN_SECONDS if args.trial else FULL_BROKEN_SECONDS
    out_root = pathlib.Path(args.out) if args.out else REPO_ROOT / ("trial" if args.trial else "incidents")
    labels_root = pathlib.Path(args.labels) if args.labels else out_root.parent / (
        "trial_labels" if args.trial else "labels"
    )
    if args.labels is None and not args.trial:
        labels_root = REPO_ROOT / "labels"

    _install_signal_handlers()
    require_project_present()

    say(f"out={out_root}  labels={labels_root}  healthy={healthy}s broken={broken}s")

    results = []
    try:
        for index, fault_class in enumerate(ALL_FAULTS, start=1):
            results.append(
                record_one(
                    fault_class,
                    f"incident_{index:03d}",
                    out_root,
                    labels_root,
                    healthy,
                    broken,
                )
            )
    except Interrupted as exc:
        say(f"interrupted ({exc}); the fault has been healed")
        return 130

    say("done")
    for label in results:
        say(f"  {label['incident_id']}: {label['fault_name']} -> {label['health_after_heal']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
