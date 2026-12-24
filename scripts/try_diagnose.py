"""Run one real alert through diagnose() against the configured LLM.

Usage:
    python scripts/try_diagnose.py                 # built-in sample alert
    python scripts/try_diagnose.py "ALERT: ..."    # your own alert text

Reads LLM_BASE_URL, LLM_API_KEY and LLM_MODEL from .env. This is the only
script here that makes a real API call, so it is kept out of the test suite.
"""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv
from openai import OpenAI

from investigator.diagnose import DiagnosisError, diagnose

SAMPLE_ALERT = """\
ALERT: webhook-delivery / queue-backlog (firing for 11m)
deliveries_claimable = 240 and rising; it was 3 twelve minutes ago.
deliveries_total{outcome="success"} has been flat for 11m.
worker_poll_cycles_total is increasing on worker-1 only.
No delivery has reached DELIVERED since 09:14."""


def main() -> int:
    load_dotenv()

    missing = [k for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not os.getenv(k)]
    if missing:
        print(f"missing in .env: {', '.join(missing)}", file=sys.stderr)
        print("copy .env.example to .env and fill it in", file=sys.stderr)
        return 1

    client = OpenAI(
        base_url=os.environ["LLM_BASE_URL"],
        api_key=os.environ["LLM_API_KEY"],
    )

    alert = sys.argv[1] if len(sys.argv) > 1 else SAMPLE_ALERT
    print(f"--- alert ---\n{alert}\n")

    try:
        result = diagnose(alert, client, os.environ["LLM_MODEL"])
    except DiagnosisError as exc:
        print(f"--- no valid diagnosis ---\n{exc}", file=sys.stderr)
        return 2

    print("--- diagnosis ---")
    print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
