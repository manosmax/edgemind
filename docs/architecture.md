# Architecture

## Nodes and deployment

```mermaid
flowchart LR
    subgraph PI1["Raspberry Pi 1"]
        SIM["simulator<br/>dataset replay + alarms"]
        W1["worker pi1"] --- L1["llama-server<br/>Qwen2.5-0.5B (CPU)"]
    end
    subgraph PI2["Raspberry Pi 2 (edge gateway)"]
        B[("Mosquitto<br/>edge broker<br/>TLS 8883 / WSS 9001")]
        GW["gateway<br/>admission control + scheduler<br/>REST API (HTTPS) + dashboard<br/>preprocessing pool"]
    end
    subgraph JN["Jetson Nano"]
        W2["worker jetson"] --- L2["llama-server<br/>Qwen2.5-0.5B (CUDA or CPU)"]
    end
    subgraph CL["Cloud VM"]
        CB[("Mosquitto<br/>cloud broker")]
        CS["cloud service<br/>SQLite archive<br/>building report"] --- L3["llama-server<br/>Qwen2.5-1.5B"]
    end
    LAP["Laptop browser<br/>dashboard"]

    SIM -- "telemetry, alarms" --> B
    B <--> GW
    B -- "jobs (shared subscription)" --> W1
    B -- "jobs (shared subscription)" --> W2
    W1 -- results --> B
    W2 -- results --> B
    B == "bridge (TLS, edge opens it)" ==> CB
    CB <--> CS
    LAP -- "MQTT over WSS (live data)" --> B
    LAP -- "HTTPS REST (/ask)" --> GW
```

On one laptop, Docker Compose runs the same software: the two brokers, the
simulator, the gateway, three mock-LLM workers with different speeds, and the
cloud service; `make up-llm` adds a worker with a real model.

## Life of a job

```mermaid
sequenceDiagram
    participant S as simulator
    participant B as edge broker
    participant G as gateway
    participant W as worker (free slot)
    participant D as dashboard
    S->>B: alarms/2-A (QoS 1)
    B->>G: alarm
    G->>G: admission: queue "high" has room -> queued
    G->>G: release: in-flight < capacity -> job leaves the queue
    G->>B: jobs/high (QoS 1)
    B->>W: via $share/workers/jobs/+ (one worker only)
    W->>B: results/{id} status=accepted
    B->>G: accepted -> gateway knows who holds the job
    W->>W: LLM call (llama-server)
    W->>B: re-subscribe (slot free again)
    W->>B: results/{id} status=done
    B->>G: done -> slot free, release next job
    B->>D: done -> explanation shown next to the alarm
```

## Admission control and scheduling

Implemented in [`gateway/admission.py`](../gateway/admission.py) as pure logic
(no MQTT, injected clock), tested in [`tests/test_admission.py`](../tests/test_admission.py).

```mermaid
flowchart TD
    N["new job"] --> Q{"class queue<br/>below max_queued?<br/>(questions: max 10)"}
    Q -- no --> R["REJECT queue_full<br/>(async: result status=rejected,<br/>REST: HTTP 429 + Retry-After)"]
    Q -- yes --> E["enqueue<br/>(alarms ahead of questions)"]
    E --> L{"release loop, classes in order<br/>high → medium → low"}
    L --> C1{"free slots > keep_free<br/>of this class?"}
    C1 -- no --> W["wait"]
    C1 -- yes --> C2{"class in-flight<br/>< max_inflight?"}
    C2 -- no --> W
    C2 -- yes --> P["publish jobs/{class}<br/>in-flight + 1"]
    W --> T{"waited > max_wait_s?"}
    T -- yes --> X["REJECT max_wait_exceeded"]
    T -- no --> L
```

Rules, with the laptop numbers (capacity 3 = three workers x 1 slot):

| class | tasks | max_queued | max_inflight | keep_free | max_wait_s |
|---|---|---|---|---|---|
| high | alarm explanation, operator question | 20 (questions 10) | – | 0 | – |
| medium | room summary | 30 | – | 1 | 120 |
| low | gap filling, JSON export | 40 | 1 | 1 | 60 |

- **Capacity** = sum of `slots` from the heartbeats of online workers.
- **Strict priority**: a high job never waits in the queue behind medium/low jobs.
- **keep_free**: a running LLM call cannot be interrupted, so medium/low jobs may
  never take the last free slot; it stays available for the next alarm.
- **Failures**: a worker's Last Will (or 15 s without heartbeat) puts its jobs
  back at the **front** of their queue (`attempt + 1`). A released job that no
  worker accepts within 5 s is re-queued too. The first result for a job wins;
  later duplicates are ignored.
- **Cloud reports** do not use edge slots; at most 2 may be pending.

## Parallelism (three levels)

1. **Workers in parallel**: several workers pull jobs at the same time (Pi 1,
   Jetson Nano; three mock workers on the laptop). The pull model gives faster
   workers more jobs. Code: [`worker/worker.py`](../worker/worker.py).
2. **Preprocessing per room in a process pool**: every minute the gateway cleans,
   summarises and flags 9 room windows in a `ProcessPoolExecutor` (one task per
   room). Code: [`preprocess/windows.py`](../preprocess/windows.py),
   [`gateway/periodic.py`](../gateway/periodic.py).
3. **Cloud report split by floor**: statistics per floor in a process pool, floor
   summaries by the LLM in parallel threads (llama-server with 3 slots), then one
   merge step. Code: [`cloud/report.py`](../cloud/report.py).

## Security

```mermaid
flowchart LR
    CA["private CA<br/>(scripts/make_certs.sh)"] -. signs .-> BC["broker certificates"]
    CA -. signs .-> CC["one client certificate per device<br/>CN = MQTT username"]
    CC --> TLS["MQTT over TLS 8883<br/>require_certificate"]
    TLS --> ACL["ACL per identity<br/>(config/mosquitto/edge.acl)"]
    PW["dashboard password"] --> WSS["WebSocket over TLS 9001"] --> ACL
    TOK["API token"] --> REST["REST over HTTPS<br/>Authorization: Bearer"]
```

- Every connection is TLS (MQTT 8883, WebSocket 9001, bridge, HTTPS 8000).
- Devices authenticate with their own client certificate; the certificate CN is
  the MQTT username and the ACL grants the minimum rights (only the gateway can
  publish jobs, a worker only its own status, the dashboard is read-only).
- The browser cannot easily present a client certificate, so the dashboard logs in
  with a password on its own WebSocket listener (read-only ACL).
- Each device receives only its own key (`scripts/pack_device.sh`); keys, the
  CA key, the token and passwords are never committed.
