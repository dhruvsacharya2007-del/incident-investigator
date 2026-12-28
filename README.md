# Incident Investigator

An AI incident investigator that diagnoses faults in the
[webhook delivery service](https://github.com/dhruvsacharya2007-del/webhook-delivery)
— a Node.js service that ingests events and delivers them to subscriber
endpoints with retries, backoff, dead-lettering and circuit breaking.

The investigator reads that service's signals (Prometheus metrics and
structured JSON logs), and asks an LLM to explain what is going wrong and why.

## Status

The diagnosis path is in place and tested: the `Diagnosis` model, `diagnose()`
with a single validation retry, quote checking against the cited source, and a
read-only `get_metric` tool over Prometheus. 59 tests pass, none of them
touching the network.

Not done yet: the agent loop, log retrieval, scoring, and a first real
end-to-end run against an injected fault. See `docs/PROGRESS.md`.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env     # then fill in LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
```

`.env` is gitignored and must never be committed.

## Running the target service

Run it from your WebHook folder. Use the **lab** stack, not the plain one: the
base `docker-compose.yml` has no Prometheus, and its default network puts the
receiver on a 172.x address that the service's SSRF guard blocks
unconditionally, so no delivery can ever succeed inside it.

```bash
# start
docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml up -d

# stop (keeps the database volume)
docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml down
```

Add `-v` to `down` only to discard the lab database as well.

```bash
curl -s localhost:3000/health          # {"status":"ok","db":"connected"}
```

| What | Where |
|------|-------|
| API | `localhost:3000` |
| Receiver | `localhost:4000` |
| Postgres | `localhost:5432` |
| **Prometheus** | **`localhost:9090`** |
| API raw metrics | `localhost:9091/metrics` (published by the lab override) |
| Worker raw metrics | port `9091` inside each worker container, not published |

The lab runs under its own project name, so it has its own database volume
(`webhook-lab_webhook_pgdata`) and does not share data with the plain `webhook`
project. Because the base file pins `container_name` on api, postgres and
migrate, **the two projects cannot run at the same time** — bring one down
before starting the other.

### Registering the receiver

The receiver verifies signatures, so it needs the signing secret of the
endpoint it is receiving for. Register first, then restart it with that secret:

```bash
curl -s -X POST localhost:3000/endpoints \
  -H 'Content-Type: application/json' \
  -d '{"url":"http://receiver:4000/webhook","eventTypes":["lab.delivery"]}'
# -> copy signingSecret from the response (shown once)

RECEIVER_SECRET=whsec_... docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml \
  up -d --force-recreate receiver

curl -s -X POST localhost:3000/events \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"eventType":"lab.delivery","payload":{"amount":2000}}'
```

The receiver also simulates failure modes via a `?mode=` query param on the
webhook URL: `fail` (500), `reject` (400), `timeout` (hang), `ratelimit` (429
with `Retry-After`), `badsig` (401), `flaky` (fails `FLAKY_FAILURES` times then
succeeds). Register an endpoint whose URL carries the mode to drive that path.

## Signals available

**Metrics** — query Prometheus at `localhost:9090`, not the raw endpoints: a
diagnosis needs history ("latency rose over the last 10 minutes"), and a bare
`/metrics` scrape is a single instant. Scrape interval is 5s.

| Signal | Metric |
|--------|--------|
| Queue depth | `deliveries_claimable`, `deliveries_scheduled` (gauges, api only) |
| Delivery latency | `delivery_duration_seconds` (histogram, label `outcome`) |
| Delivery failures | `deliveries_total{outcome}` (counter) |
| Worker liveness | `worker_poll_cycles_total`, `worker_active_jobs` |

Targets carry a `role` label: `api` or `worker`. Worker replicas are discovered
by DNS, so a scaled worker appears automatically.

**Logs** — structured JSON via Pino, one object per line, on stdout. Delivery
attempts carry `correlationId`, `deliveryId`, `attemptNumber`, `outcome`,
`statusCode`, `durationMs`, `error` and `nextStatus`. The `correlationId` is
propagated across processes and through retries, which is what lets a single
incident be reconstructed end to end.

```bash
docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml logs -f worker
```

## Tests

```bash
pytest
```

## Layout

```
investigator/
  models.py         Diagnosis, Evidence, RootCause
  diagnose.py       diagnose(): prompt, one validation retry, DiagnosisError
  evidence.py       find_evidence_problems(): quotes checked against sources
  tools.py          get_metric(): read-only Prometheus queries + tool schema
tests/              pytest suite; no network, the LLM and HTTP are faked
scripts/
  try_diagnose.py   one real alert through diagnose()
  try_tool_call.py  one full tool-call round trip
pytest.ini          pythonpath and testpaths
.env.example        LLM config template
requirements.txt    direct dependencies
docs/PROGRESS.md    what's done, decisions, bugs, next steps
```

Both scripts make real API calls and are run as modules from the repo root:

```bash
python -m scripts.try_diagnose
python -m scripts.try_tool_call
```
