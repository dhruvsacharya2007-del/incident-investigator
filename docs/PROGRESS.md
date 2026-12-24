# Progress

Running log for the incident investigator. Newest entries at the top of each
section.

## 2026-12-24 — Day 1: setup

### Done

- Read the webhook delivery service repo at `/Users/apple/Desktop/WebHook`.
- Started it with `docker compose up -d`. Came up clean on the first attempt:
  postgres healthy, migrations applied and exited 0, api up, 2 workers up,
  receiver healthy. **No startup problems needed fixing.**
- Verified `GET /health` → `{"status":"ok","db":"connected"}`.
- Verified all three metric families the investigator needs are real and
  populated (see Metrics below).
- Confirmed logs are structured JSON (Pino), one object per line.
- Created this repo: git on `main`, `.venv`, deps installed and pinned in
  `requirements.txt`.
- Added `.gitignore` (covers `.env` and `.venv`), `.env.example`, README.

### Metrics present

Served by `prom-client` on port **9091 inside each container**, separately for
api, worker-1 and worker-2.

| Signal | Metric | Verified |
|--------|--------|----------|
| Queue depth | `deliveries_claimable`, `deliveries_scheduled` (gauges) | Yes — `deliveries_scheduled` went to 1 with a delivery waiting on backoff |
| Delivery latency | `delivery_duration_seconds` (histogram, label `outcome`) | Yes — `_count` and `_sum` populated per outcome |
| Delivery failures | `deliveries_total{outcome}` (counter) | Yes — `outcome="retryable"` incremented across both workers |

Also available: `worker_active_jobs`, `worker_poll_cycles_total`, and Node
default metrics.

### Open bugs / gaps in the target service

1. **No Prometheus server anywhere in the local stack.** `docker-compose.yml`
   defines postgres, migrate, api, worker, receiver — no prometheus, no
   grafana. The README's Grafana dashboard came from Fly.io managed
   Prometheus in production. So the metrics exist but nothing scrapes or
   stores them locally; there is no query API and no history to diagnose from.
   *Suggested fix:* add a prometheus service to compose with a scrape config
   targeting `api:9091` and `worker:9091`. **Not yet applied — awaiting
   approval.**

2. **Port 9091 is not published to the host.** No `ports:` entry on api or
   worker, so metrics are only reachable from inside the compose network.
   *Suggested fix:* either publish it, or let a Prometheus container inside the
   network scrape it (fix 1 makes this moot for the investigator, which would
   then query Prometheus rather than the raw endpoints).

3. **Workers never refresh the backlog gauges.** `startBacklogMetricsRefresher()`
   is called in `src/server.js` but not in `src/worker.js`, so each worker's
   `/metrics` reports `deliveries_claimable 0` / `deliveries_scheduled 0`
   forever. Only the api process has true values. Once Prometheus scrapes all
   three processes this produces three conflicting series per gauge, two of
   them permanently zero — any sum or avg across instances is wrong.
   *Suggested fix:* scrape these gauges only from the api target, or move the
   refresher out of the api process entirely. Touches application code, so not
   applied.

4. **The README's compose quickstart cannot work as written.** It says to
   register `http://receiver:4000/webhook`, but:
   - `src/validators/endpoint.validator.js:6` — with `NODE_ENV=production`
     (what compose sets) only `https` URLs are accepted. Registration fails
     with `"Must be a valid https:// URL"`. Reproduced.
   - `src/services/delivery.service.js:61` — http delivery additionally needs
     `ALLOW_HTTP_WEBHOOKS=true`, which compose does not set.
   - `src/lib/ssrf.js:30` — `172.16–172.31` is blocked **unconditionally**;
     only loopback is flag-controlled via `SSRF_ALLOW_LOOPBACK`. The receiver
     sits at `172.19.0.2`, so container-to-container delivery is blocked no
     matter what the two flags are set to.

   Net effect: no successful delivery is reachable from inside compose. Only
   failure paths are. The host-mode workflow in the README (api on the host,
   `http://localhost:4000/webhook`, `SSRF_ALLOW_LOOPBACK=true`) does work,
   because loopback is flag-controlled.
   *Suggested fix:* a dev-only SSRF allowance for private ranges, or document
   host mode as the only working end-to-end path. Touches application code, so
   not applied.

### Decisions

- **Read signals from Prometheus, not from the raw `/metrics` endpoints.** A
  diagnosis needs history ("latency rose over the last 10 minutes"), and a
  bare `/metrics` scrape only gives one instant. This is what makes gap 1
  blocking rather than cosmetic.
- **Pin only direct dependencies** in `requirements.txt` and let transitives
  resolve, rather than committing a full `pip freeze`.
- **`openai` SDK against a configurable base URL** (`LLM_BASE_URL`) rather than
  a hardcoded provider, so the model can be swapped without code changes.
- **Deliberately not written yet:** the `Diagnosis` model and the `diagnose()`
  function. Being written by hand as a learning exercise — leave them alone.

### Next steps

- [ ] Decide on gap 1 and add a Prometheus service to the webhook compose file.
- [ ] Write the `Diagnosis` pydantic model *(by hand — not for Claude)*.
- [ ] Write `diagnose()` *(by hand — not for Claude)*.
- [ ] Build the signal collectors: Prometheus range queries + container log
      reader.
- [ ] Decide how to inject faults reproducibly for testing. The receiver
      already supports `FLAKY_FAILURES`; the circuit breaker and SSRF paths
      give deterministic failure modes. See the target repo's
      `FAILURE_MODES.md`.
- [ ] First end-to-end run against a real injected fault.
