# MQTT topics, payloads and REST endpoints

All payloads are JSON objects defined once in [`common/schemas.py`](../common/schemas.py)
(pydantic). Every message has a version field `v` (currently 1); unknown fields are
ignored, so an optional field can be added without breaking older readers. Topic
names are built in [`common/topics.py`](../common/topics.py).

## Topics

| Flow | Topic | QoS | Retained | Publisher | Subscribers | Payload |
|---|---|---|---|---|---|---|
| Telemetry | `telemetry/{floor}/{room}/{sensor}` | 0 | no | simulator | gateway, dashboard, cloud (bridge) | `Reading` |
| Alarm | `alarms/{room}` | 1 | no | simulator | gateway, dashboard, cloud (bridge) | `Alarm` |
| Edge job | `jobs/{high\|medium\|low}` | 1 | no | **gateway only** | workers via `$share/workers/jobs/+` | `Job` |
| Result | `results/{job_id}` | 1 | no | workers (`accepted`, `done`, `failed`), gateway (`rejected`) | gateway, dashboard | `Result` |
| Worker heartbeat | `workers/{worker_id}/status` | 1 | **yes** | each worker; the broker (Last Will) | gateway, dashboard | `WorkerStatus` |
| Scheduler state | `gateway/status` | 0 | **yes** | gateway (every second) | dashboard | `GatewayStatus` |
| Cloud report job | `cloud/jobs/report` | 1 | no | gateway | cloud service (over the bridge) | `CloudReportJob` |
| Cloud report | `cloud/results/report/{date}` | 1 | **yes** | cloud service | gateway, dashboard (over the bridge) | `CloudReport` |

Why these QoS levels:
- **Telemetry QoS 0**: a reading every ~31 s per sensor; losing one is harmless
  (the next one replaces it) and QoS 0 has the lowest overhead at ~250 msg/s.
- **Everything that triggers or finishes work is QoS 1** (at least once): a lost
  alarm or job would never be answered. Duplicates are harmless because every job
  has a `job_id` and the gateway ignores a second result for the same id.
- **Retained** only for "current state" topics: a dashboard or gateway that
  (re)connects immediately gets the last worker states and the last report.

### Shared subscription (load balancing)

Workers subscribe to `$share/workers/jobs/+`. The broker delivers each job to
**one** member of the group `workers`. A worker is a member only while it has a
free slot (it unsubscribes when full and re-subscribes before publishing its
result), so jobs only go to idle workers and a faster worker pulls more jobs.
One filter (`jobs/+`) instead of three keeps the broker's round-robin fair across
the classes. See [`worker/worker.py`](../worker/worker.py).

### Correlation ids

`Job.job_id` (8 hex chars) is the correlation id. It appears in the result topic
(`results/{job_id}`) and in the payload. `Job.meta` (e.g. `alarm_id`, `room`) is
copied unchanged into the `Result`, so the dashboard can attach an explanation to
its alarm.

### Result statuses

| status | sent by | meaning |
|---|---|---|
| `accepted` | worker | the worker took the job (the gateway learns who holds it) |
| `done` | worker | `output` holds the answer; `meta.method` is `llm` or `fallback` |
| `failed` | worker | the model crashed or timed out; `reason` says why |
| `rejected` | gateway | admission control refused it (`queue_full`) or it waited too long (`max_wait_exceeded`) |

## Bridge (edge ↔ cloud)

The edge broker opens the bridge (outgoing TLS connection, own client certificate
`edge-bridge`), so the cloud never connects into the building network.

| Topic | Direction | QoS |
|---|---|---|
| `telemetry/#` | edge → cloud | 0 |
| `alarms/#` | edge → cloud | 1 |
| `cloud/jobs/#` | edge → cloud | 1 |
| `cloud/results/#` | cloud → edge | 1 |

## REST API (gateway, HTTPS, `Authorization: Bearer <token>`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/ask` | operator question `{"question": "...", "room": null}`; waits for the answer (`200`), or `429` + `Retry-After` if the high queue has no room, `504` after 30 s |
| GET | `/status` | scheduler snapshot (same as `gateway/status`) |
| GET | `/metrics` | latency p50/p95/max per class, rejected and re-queued counts |
| GET | `/latest?task=...` | newest result per task and room (summaries, exports, gap fills) |
| POST | `/reports` | request a building report `{"date": "2004-03-01"}` → `202`, or `429` if 2 are pending |
| GET | `/reports` | pending report jobs and the latest reports |
| POST | `/periodic/{summary\|gap_fill\|export}?repeat=N` | run a periodic task now (used by the demo burst) |
| GET | `/building`, `/config` | room layout; broker WebSocket URL and login for the dashboard |
| GET | `/healthz` | liveness (no token) |
| GET | `/` | the dashboard (static files, no token; the page sends the token) |

## Access control (who may do what)

From [`config/mosquitto/edge.acl`](../config/mosquitto/edge.acl); the MQTT
username is the CN of the client certificate.

| Identity | Publish | Subscribe |
|---|---|---|
| `simulator` | `telemetry/#`, `alarms/#` | – |
| `gateway` | `jobs/#`, `results/#`, `gateway/status`, `cloud/jobs/#` | `telemetry/#`, `alarms/#`, `results/#`, `workers/+/status`, `cloud/results/#` |
| workers (`pi1`, `jetson`, `mock-*`, `llm-1`) | `results/#`, own `workers/<id>/status` | `jobs/#` |
| `dashboard` (password, WebSocket) | – | `telemetry/#`, `alarms/#`, `results/#`, `workers/+/status`, `gateway/status`, `cloud/results/#` |
| `admin` (debugging) | – | `#` |
