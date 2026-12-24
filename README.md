# Incident Investigator

An AI incident investigator that diagnoses faults in the
[webhook delivery service](https://github.com/dhruvsacharya2007-del/webhook-delivery)
— a Node.js service that ingests events and delivers them to subscriber
endpoints with retries, backoff, dead-lettering and circuit breaking.

The investigator reads that service's signals (Prometheus metrics and
structured JSON logs), and asks an LLM to explain what is going wrong and why.

## Status

Scaffold only. The `Diagnosis` model and the `diagnose()` function are not
written yet — they are being written by hand. See `docs/PROGRESS.md`.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env     # then fill in LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
```

`.env` is gitignored and must never be committed.

## Running the target service

The webhook service runs under Docker Compose from its own repo:

```bash
cd /Users/apple/Desktop/WebHook
docker compose up -d
curl -s localhost:3000/health          # {"status":"ok","db":"connected"}
```

| What | Where |
|------|-------|
| API | `localhost:3000` |
| Receiver | `localhost:4000` |
| Postgres | `localhost:5432` |
| Metrics | port `9091` **inside** each container — not published to the host |

Metrics are served per process (api, worker-1, worker-2), each on its own
`:9091/metrics`. To read them today:

```bash
docker exec webhook_api node -e \
  "fetch('http://localhost:9091/metrics').then(r=>r.text()).then(console.log)"
```

## Signals available

**Metrics** (`prom-client`): `deliveries_total{outcome}`,
`delivery_duration_seconds` (histogram), `deliveries_claimable`,
`deliveries_scheduled`, `worker_active_jobs`, `worker_poll_cycles_total`,
plus Node default metrics.

**Logs**: structured JSON via Pino, one object per line, on stdout. Delivery
attempts carry `correlationId`, `deliveryId`, `attemptNumber`, `outcome`,
`statusCode`, `durationMs`, `error` and `nextStatus`.

## Tests

```bash
pytest
```

## Layout

```
.env.example        LLM config template
requirements.txt    direct dependencies
docs/PROGRESS.md    what's done, decisions, bugs, next steps
```
