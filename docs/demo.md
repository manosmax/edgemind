# Demo script (about 10 minutes live)

The story: a building's sensors stream readings; small LLMs on the edge explain
alarms and answer questions. Then the edge is overloaded on purpose, and you show
that **alarms stay fast** while low-priority work waits or is rejected; then a
worker is unplugged and **its jobs are re-queued**. Every step has a log line you
can point at.

Commands are for the laptop setup (Docker Compose). The hardware variant is given
in *italics* where it differs.

## 0. Before the talk (not on screen)

```sh
make data          # once: dataset -> data/readings.csv
make certs         # once: CA, certificates, API token  (certs/, deploy/.env)
make up            # everything, with TLS
```

- Browser: import `certs/ca.crt` as a trusted authority (Firefox: Settings →
  Privacy & Security → Certificates → View Certificates → Authorities → Import).
  Open <https://localhost:8000>, paste the token from `certs/api_token` into
  "API token". *(Hardware: `https://<pi2>.local:8000`.)*
- Wait about one minute so that room summaries have appeared on the dashboard.
- Terminal layout (three panes):
  1. **gateway log**: `docker compose -f deploy/docker-compose.yml logs -f --no-log-prefix gateway | grep -v ' status '`
     *(hardware, on Pi 2: `journalctl -fu edgemind-gateway -o cat`)*
  2. **workers**: `docker compose -f deploy/docker-compose.yml logs -f worker-1 worker-2 worker-3`
     *(hardware: `journalctl -fu edgemind-worker -o cat` on Pi 1 and on the Jetson)*
  3. **commands** (empty pane for the steps below).

How to read a log line: `time  component  level  event key=value ...`. Every job
has an 8-character id, so one job can be followed across panes
(`queued` → `release` → worker `accept` → worker `done` → gateway `result`).

## 1. Normal operation (minute 0-2)

- Dashboard: live room values (MQTT over WebSocket + TLS), workers online, all
  queues near zero.
- Wait for an alarm (they come every minute or so at 60x speed-up), then follow it:
  - simulator: `ALARM id=... room=3-C sensor=humidity value=50.03 rule=above:50`
  - gateway: `alarm_in` → `queued ... cls=high` → `release ... inflight=1/3`
  - worker: `accept job=...` → `done job=... run=1.2s`
  - gateway: `result job=... cls=high status=done worker=mock-2 latency=1.3s`
  - dashboard: the alarm now has its explanation and the worker name.
- Ask a question in the dashboard: *"Which room is the warmest right now?"*.
  It is a synchronous REST call (`POST /ask`), high priority.
- Say: three kinds of interaction: pub/sub (telemetry, alarms), asynchronous
  jobs with correlation ids (`results/{job_id}`), synchronous request/response (REST).

## 2. Overload burst (minute 2-5)

```sh
uv run python scripts/demo_burst.py
```

It prints each step with a timestamp. Point at:

- **"queues are full"**: medium and low queues jump (dashboard scheduler table).
- Gateway log: `REJECT ... cls=low reason=queue_full`: admission control
  refuses work it cannot do; the rejection is published as a result.
- Questions: some return **HTTP 429** with `Retry-After` (dashboard: "rejected: busy").
  Questions may use only half of the high queue, so they can never push out alarms.
- The 6 injected alarms ("HVAC failure, floor 2") are released **before** all
  waiting medium/low jobs and before queued questions: `release ... task=alarm_explanation`
  lines appear right after `alarm_in`, `waited` stays small.
- After 60 s, low jobs that waited too long: `REJECT ... reason=max_wait_exceeded`.
- The final table (per class: done, rejected, p50/p95 latency) and the alarm
  list: alarms answered in seconds, medium jobs in tens of seconds, most low jobs
  rejected. These numbers go into `docs/report-notes.md`.

## 3. A worker dies (minute 5-7)

Start a second, smaller burst so the workers are busy, then kill one:

```sh
uv run python scripts/demo_burst.py --repeat 1 --alarms 2 --questions 3 --observe 30 &
sleep 5; docker kill edgemind-worker-1-1
```

*(Hardware: pull the power or the network cable of the Jetson Nano.)*

- Gateway: `WORKER_OFFLINE worker=mock-1 capacity=2 requeued=1` and
  `REQUEUE job=... attempt=2 why=offline:mock-1`. The broker published mock-1's
  **Last Will** (retained `state=offline`) because the connection broke without a
  clean disconnect. *(Unplugged cable: up to ~8 s, the keep-alive timeout.)*
- The re-queued job is released again **first** in its class
  (`release ... attempt=2`) and finished by another worker.
- Dashboard: mock-1 offline, capacity 2.
- Bring it back: `docker compose -f deploy/docker-compose.yml start worker-1` →
  `worker_online worker=mock-1 ... capacity=3`.

## 4. Parallel processing (minute 7-8)

- Gateway log, once a minute:
  `preprocess rooms=9 processes=4 pids=...,...,... took=..ms`: one task per room in
  a process pool (different process ids).
- Cloud report: dataset day split by floor, floors processed in parallel:

  ```sh
  curl --cacert certs/ca.crt -H "Authorization: Bearer $(cat certs/api_token)" \
       -X POST https://localhost:8000/reports -H 'content-type: application/json' \
       -d '{"date": "2004-03-01"}'
  docker compose -f deploy/docker-compose.yml logs --no-log-prefix cloud | tail -8
  ```

  `report_split floors=1,2,3` → `report_stats_done` → three `floor_summary_done`
  lines overlapping in time → `report_done`. The report appears on the dashboard
  (it travelled back over the MQTT bridge, retained).

## 5. Security (minute 8-10)

```sh
uv run python scripts/security_check.py
```

Every line shows what was tried and that it was refused or allowed as intended:
no certificate → refused; a worker publishing a job, a fake sensor reading, or
another worker's status → `Not authorized` (ACL); dashboard is read-only; REST
without the token → 401; plain HTTP → refused.

## If something goes wrong

- Dashboard shows "MQTT: disconnected": the browser does not trust the CA yet
  (step 0), or open <https://localhost:9001> once and accept it.
- No alarms for a while: the dataset is quiet at that moment; run
  `scripts/demo_burst.py --repeat 1 --questions 0 --alarms 3 --observe 20`.
- Everything is stuck: `make down && make up` (about 20 seconds).
- Fallback if the hardware fails: the laptop setup is the same software with mock
  LLMs; `make up-llm` adds one worker with a real model.
