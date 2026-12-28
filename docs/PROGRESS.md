# Progress

Running log for the incident investigator. Newest entries at the top of each
section.

## 2026-12-28 — Day 3: the lab, recordings and replay

### Done

- **`lab/`, the fault-injection lab** (11 modules). Drives the webhook-lab
  stack: ~5 events/s across three endpoints, one event type each so posted
  events and deliveries stay 1:1. Three faults, each a context manager with
  `inject` / `heal` / `verify_healthy` — workers SIGKILLed, endpoints pointed
  at the receiver's hanging path, and an `ACCESS EXCLUSIVE` lock held on
  `deliveries` from a session with psql's ordinary `application_name`.
- **Healing is guaranteed three ways**: the fault's `__exit__`, the recorder's
  `try/finally`, and `SIGINT`/`SIGTERM` turned into an exception so Ctrl+C
  unwinds through those blocks instead of leaving a table locked.
- **Three incidents recorded** (`incidents/incident_001..003`), 10 minutes each
  at a 5s step: 5 minutes healthy, then 5 with the condition applied. Verified
  free of interior gaps — no sleep or stall during any recording.
- **Replay** (`Recording` + `source=` on `get_metric`): the same tool answers
  from a recorded `metrics.json`, with the recording's end as "now", the same
  formatter, a note when the window outruns the data, and a `TOOL ERROR` when
  the recorded query differs from `build_query`.
- **`scripts/try_replay.py`** runs the tool loop on an incident's alert against
  its recording, and refuses any path under `labels/`.
- **`scripts/try_tool_call.py` now loops** up to 5 LLM calls, printing each
  `finish_reason` and token usage, and says so plainly when a reply has neither
  text nor tool calls or the limit is reached.
- `get_metric` gained a `TOOL ERROR:` prefix on every failure (but not on "no
  data"), UTC timestamps, `STOPPED REPORTING` / `STARTED REPORTING` notes, a
  `role="worker"` filter on `worker_*`, and one description per metric stating
  what it cannot show.
- 199 tests, none touching the network or an LLM.

### What the three recordings look like

| Incident | Queue | Metrics | Database |
|---|---|---|---|
| 001 `worker_down` | 0 → **1480** | both worker `up` series go 1→0 then stop ~290s early | `PENDING` 1502, oldest 301s, **no locks** |
| 002 `receiver_timeout` | 1 → **1336** | nothing stops; success → 0, retryable → 0.36, **p95 10.9s** | `DELIVERING` 10 stuck, **breakers open** |
| 003 `database_lock` | peak **4** | nothing stops, nothing spikes; success and poll rate both → 0 while `up` stays 1 | reads **time out**; 6 sessions on `Lock/relation`, `AccessExclusiveLock` held |

### Decisions

- **Docker scoped by compose-project label, never by name prefix.**
  `webhook_api`, `webhook_postgres` and `webhook_migrate` carry no
  `webhook-lab` prefix, so a name filter would miss them and could match a
  stranger.
- **A blocked database read is recorded as a result, not an error.** "This
  query could not complete" is the evidence an engineer would have.
- **Missing JSON from psql is an error, never "no rows".** Falling back to `[]`
  would present a failed read as a real, empty measurement — a failure dressed
  as a finding.
- **Alerts carry queue depth and delivery rates only.** No scrape targets, no
  worker or database hints: those are findings, and naming them in the alert
  hands over the conclusion.
- **Alerts are built from the recorded window, not an instant query.** An
  instant `up` taken after the fact reported "1 of 1 targets up" while the
  recording beside it showed two going to zero — a summary contradicting its
  own data.
- **Rates ignore series that stopped reporting**, so a dead worker's last
  reading cannot be presented as current throughput.
- **Leaks are closed structurally, not by care.** `collect.py` never learns
  which fault is active; URLs lose query strings; the receiver's logs are never
  read; each finished incident is scanned for the configured secret before its
  label is written; and the leak test reads *inside* the gzip, since a scanner
  that reads compressed bytes as text passes everything.
- **Logs stored gzipped**, about 9x smaller — 24 incidents would otherwise add
  roughly 70 MB.
- **`labels/` sits outside `incidents/`**, and `investigator/` is tested to hold
  no reference to either folder. The caller loads a recording and passes the
  data in, so the diagnoser cannot reach its own answer key.

- **`incident_002` stays labelled `receiver_timeout`.** Its breakers did open
  during the recording, and the evidence shows it — but they opened *because*
  of the timeouts and used the normal cooldown, so the breaker is the service
  working as designed, not the fault. `breaker_misconfigured` is reserved for a
  breaker whose own settings are wrong. A diagnosis naming the breaker has
  stopped one step short of the cause.
- **The investigator is never told its data is recorded.** `try_replay.py`
  gives it the recording's end time as the current time and nothing else, and
  no tool output says "recording" — tested. A replayed diagnosis therefore
  means what a live one would, which is the only thing that makes replay worth
  having.
- **`up` corrected.** It previously claimed the series "stays present and goes
  to 0". For DNS-discovered worker targets it goes to 0 briefly and then
  disappears, so the description now says that a series reported as STOPPED
  REPORTING means the process could not be reached — and that the absence of a
  0 is not evidence nothing died.

### Next steps

- [ ] A log-reading tool and a database tool, both read-only and both
      replayable from a recording the same way `get_metric` is.
- [ ] Then the agent loop: `diagnose()` driving all three tools until it can
      name a root cause with quoted evidence.
- [ ] Record the remaining incidents once the tools are settled. **Vary the
      phase durations**: all three recordings so far run 5 minutes healthy and
      5 minutes broken, so the fault always begins at exactly the midpoint. A
      set of 24 built that way can be answered by looking halfway along the
      window instead of at the evidence, and would reward a diagnoser that
      learned the shape of the exercise rather than the shape of the fault.
      Randomise both phases, and keep the real timings in `labels/` only.

## 2026-12-28 — Day 2: the diagnosis path

### Done

- **`Diagnosis` pydantic model** (`investigator/models.py`), with the
  `RootCause` enum, `Evidence`, a 0–1 `confidence` bound and `min_length=1` on
  evidence so a diagnosis can never come back uncited. Four validation tests.
- **`diagnose()`** (`investigator/diagnose.py`): builds the system prompt from
  `Diagnosis.model_json_schema()` so prompt and model cannot drift, labels the
  alert with `source_id` `"alert"`, requests `response_format=json_object`, and
  validates the reply with `model_validate_json`. An empty or invalid reply is
  shown its own output plus the error and retried **once**; a second failure
  raises `DiagnosisError`. Network and API errors are deliberately not caught,
  so they surface instead of being retried as if they were bad replies.
- **Quote checking** (`investigator/evidence.py`):
  `find_evidence_problems()` compares every `quote` back against the source it
  cites, rejecting an unknown `source_id`, a quote that is not an exact
  substring, and a quote under 10 characters after stripping. `diagnose()` runs
  it after validation and feeds any problems into the same single retry. This
  closes the gap validation cannot: a schema-valid reply citing an invented
  quote at `confidence 0.91` is caught only here.
- **`scripts/try_diagnose.py`** for one real alert against the configured LLM.
  Not run yet — no end-to-end call has been made.
- 16 tests passing, none of them touching the network: the OpenAI client is
  faked with canned replies.
- `CLAUDE.md` untracked and gitignored; it is local-only from now on.

### Decisions

- **Retry exactly once, and only for a bad reply.** A second bad reply means
  the model is not going to fix it, and retrying a network error here would
  hide a real outage behind a confusing `DiagnosisError`.
- **Show the model its own bad output** on the retry, as a real `assistant`
  turn followed by a `user` correction, rather than describing the failure in
  one message. An empty reply skips the assistant turn, since the chat APIs
  reject an assistant message with empty content.
- **Pass pydantic's error text through verbatim.** It names the field, the
  rejected value and the constraint, which is exactly what the retry needs.
- **Quotes must be exact substrings, with no normalisation.** A false reject
  costs one retry; a false accept corrupts the diagnosis. This will need
  loosening once multi-line logs become sources.
- **Minimum quote length of 10 characters.** A three-character quote is a
  substring of almost any source and proves nothing about whether the model
  read it.
- **`sources` as a dict keyed by `source_id`**, so adding Prometheus and log
  sources later is a one-line change in `diagnose()` and no change at all in
  `find_evidence_problems()`.

### Next steps

- [ ] First real call: run `python -m scripts.try_diagnose` against the LLM.
- [ ] Build the signal collectors (see Day 1's list below).

## 2026-12-24 — Day 1: setup

### Done

- Read the webhook delivery service repo in your WebHook folder.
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
- **Built the lab stack** (`docker-compose.lab.yml` + `lab/prometheus.yml`,
  committed in the WebHook repo on branch `incident-investigator-setup`). This
  is an override only — `docker-compose.yml` and all application code are
  untouched. It closes gaps 1 and 4 below and adds Prometheus.

### The lab

```bash
# start
docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml up -d

# stop (keeps the database volume; add -v to discard it)
docker compose -p webhook-lab \
  -f docker-compose.yml -f docker-compose.lab.yml down
```

Prometheus is on **`localhost:9090`**, scraping every 5s. The api's raw
`/metrics` is published on `localhost:9091`; worker metrics stay inside the
network and are reached only via Prometheus.

What the override does, and why:

- **Default network moved to `198.51.100.0/24`** (TEST-NET-2, RFC 5737). This
  is the fix for gap 4: TEST-NET-2 is absent from the blocklist in
  `src/lib/ssrf.js`, so the receiver becomes reachable with the SSRF check
  **fully intact** rather than weakened. No code change, no flag loosened.
- **`NODE_ENV=test` and `ALLOW_HTTP_WEBHOOKS=true`** on api and worker, so the
  `http://` receiver URL can be registered and delivered to. `test` rather than
  `development` for two reasons: `development` switches Pino to `pino-pretty`
  (breaking JSON logs), and `pino-pretty` is a devDependency that the runtime
  image omits via `npm ci --omit=dev`, so it would likely crash the logger.
- **`SSRF_ALLOW_LOOPBACK` left unset** — see bug 5. The lab does not need it.
- **Prometheus v3.1.0**, pinned. Worker replicas found with `dns_sd_configs`
  (type A) against the `worker` service name, so Docker's embedded DNS returns
  one record per replica and scaling needs no config edit. The backlog gauges
  are dropped from worker targets via `metric_relabel_configs` — see gap 3.

Verified in the lab:

| Claim | Result |
|---|---|
| One successful delivery to `http://receiver:4000/webhook` | `outcome:"success"`, `statusCode:200`, `nextStatus:"DELIVERED"`, attempt 1, signature `VALID` |
| Both workers visible in Prometheus | 2 worker targets up, discovered via `dns_sd: worker`, plus the api target |
| Exactly one series per backlog gauge | 1 series each, from the api target only — and `deliveries_claimable` reached 6 under a real backlog, confirming the surviving series is the true one, not the zero one |
| Logs still JSON | every line parsed, not eyeballed: api 13/13, worker 17/17, receiver 2/2, zero non-JSON |

The drop rule was confirmed load-bearing: a worker's raw `:9091` still exports
both gauges, so without it there would be three series each.

### Metrics present

Served by `prom-client` on port 9091 inside each container, separately for api,
worker-1 and worker-2; aggregated by the lab's Prometheus.

| Signal | Metric | Verified |
|--------|--------|----------|
| Queue depth | `deliveries_claimable`, `deliveries_scheduled` (gauges) | Yes — reached 6 with a real backlog |
| Delivery latency | `delivery_duration_seconds` (histogram, label `outcome`) | Yes — `_count` and `_sum` populated per outcome |
| Delivery failures | `deliveries_total{outcome}` (counter) | Yes — `success` and `retryable` both observed |

Also available: `worker_active_jobs`, `worker_poll_cycles_total`, and Node
default metrics.

### Open bugs / gaps in the target service

1. ~~**No Prometheus server anywhere in the local stack.**~~ **Solved in the
   lab.** `docker-compose.yml` defines only postgres, migrate, api, worker and
   receiver; the README's Grafana dashboard came from Fly.io managed Prometheus
   in production, so locally nothing scraped or stored the metrics. The lab
   override adds Prometheus v3.1.0 on `localhost:9090`. *The base compose file
   is still without it — the lab is the only local path to stored metrics.*

2. **Port 9091 is not published to the host** in the base compose file. The lab
   override publishes it for api only; worker metrics remain internal and are
   reached through Prometheus, which is the intended path anyway.

3. **Workers never refresh the backlog gauges.** `startBacklogMetricsRefresher()`
   is called in `src/server.js` but not in `src/worker.js`, so each worker's
   `/metrics` reports `deliveries_claimable 0` / `deliveries_scheduled 0`
   forever. Only the api process has true values. **Worked around, not fixed:**
   the lab drops those two gauges from worker targets at scrape time, which
   yields one correct series instead of three (one true, two permanently zero)
   that would corrupt any `sum()` or `avg()` across instances. The underlying
   code bug is still there and would bite any other Prometheus setup.
   *Real fix: move the refresher out of the api process, or scrape those gauges
   from api only. Touches application code, so not applied.*

4. ~~**The README's compose quickstart cannot work as written.**~~ **Solved in
   the lab** by the TEST-NET-2 subnet. The original failure had three layers:
   - `src/validators/endpoint.validator.js:6` — with `NODE_ENV=production`
     (what compose sets) only `https` URLs are accepted. Registering
     `http://receiver:4000/webhook` failed with `"Must be a valid https:// URL"`.
     Reproduced.
   - `src/services/delivery.service.js:61` — http delivery additionally needs
     `ALLOW_HTTP_WEBHOOKS=true`, which compose does not set.
   - `src/lib/ssrf.js:30` — `172.16–172.31` is blocked **unconditionally**;
     only loopback is flag-controlled via `SSRF_ALLOW_LOOPBACK`. The receiver
     sat at `172.19.0.2`, so container-to-container delivery was blocked no
     matter what the two flags were set to. This is the layer that made the
     problem unfixable by configuration alone *within the default subnet*, and
     the reason the fix had to be a different subnet rather than a looser flag.

   *The base compose file still has this problem — the quickstart in the target
   repo's README remains wrong as written.*

5. **`z.coerce.boolean()` makes every boolean env var true.** `src/config/env.js`
   coerces `ALLOW_HTTP_WEBHOOKS` and `SSRF_ALLOW_LOOPBACK` with
   `z.coerce.boolean()`, which is `Boolean(value)` — and `Boolean("false") === true`,
   as is `Boolean("0")`, `Boolean("off")` and `Boolean("no")`. So
   **`SSRF_ALLOW_LOOPBACK=false` switches loopback allowance ON**, the exact
   opposite of what it reads as. Verified against the pinned zod 4.4.3: every
   string tested coerced to `true` except the empty string. So the only values
   that yield a real `false` are an unset variable (via `.default(false)`) or
   an empty one — and `SSRF_ALLOW_LOOPBACK=` is not something anyone writes
   deliberately.

   This is the most dangerous item on this list: it silently disables an SSRF
   control in the direction of *less* safety, and it does so in response to
   config that looks explicitly correct. Anyone hardening the service by
   writing `SSRF_ALLOW_LOOPBACK=false` would achieve the reverse.
   *Real fix: parse with something like*
   `z.enum(['true','false']).transform(v => v === 'true')` *or a preprocess step
   that treats `"false"`/`"0"`/`""` as false. Touches application code, so not
   applied.* The lab deliberately leaves both flags that would be affected
   either unset (`SSRF_ALLOW_LOOPBACK`) or genuinely intended as true
   (`ALLOW_HTTP_WEBHOOKS`), so the lab is correct either way.

### Decisions

- **Read signals from Prometheus, not from the raw `/metrics` endpoints.** A
  diagnosis needs history ("latency rose over the last 10 minutes"), and a bare
  `/metrics` scrape only gives one instant. This is what made gap 1 blocking
  rather than cosmetic, and why the lab exists.
- **Lab as an override file under its own project name**, rather than editing
  `docker-compose.yml`. The production compose file stays honest about what
  production looks like, and the lab's loosened settings can never be deployed
  by accident. Cost: the two projects cannot run simultaneously, because the
  base file pins `container_name` on api, postgres and migrate.
- **Fix the SSRF obstacle with a subnet, not a flag.** Moving to TEST-NET-2
  leaves the SSRF blocklist fully armed; loosening `SSRF_ALLOW_LOOPBACK` or
  adding a private-range exemption would have meant testing the investigator
  against a service whose defences differ from production.
- **Discover worker replicas by DNS, not static targets**, so scaling the
  worker to reproduce a fault does not require editing the scrape config.
- **Pin only direct dependencies** in `requirements.txt` and let transitives
  resolve, rather than committing a full `pip freeze`.
- **`openai` SDK against a configurable base URL** (`LLM_BASE_URL`) rather than
  a hardcoded provider, so the model can be swapped without code changes.

### Next steps

- [ ] Build the signal collectors: Prometheus range queries against
      `localhost:9090/api/v1/query_range`, plus a container log reader.
- [ ] Decide how to inject faults reproducibly. The receiver's `?mode=` param
      (`fail`, `reject`, `timeout`, `ratelimit`, `badsig`, `flaky`) gives
      deterministic failure modes; the circuit breaker and SSRF paths give more.
      See the target repo's `FAILURE_MODES.md`.
- [ ] First end-to-end run against a real injected fault.
- [ ] Consider reporting bugs 3 and 5 upstream in the target repo.
