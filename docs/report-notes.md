# Report notes: measurements and observations

Numbers measured on 2026-11-29/30 with the laptop setup (Docker Compose). They
show how the admission control behaves; absolute LLM times on the real devices
will differ (see "To measure on the hardware" at the end).

## Setup of the measurements

| | |
|---|---|
| Machine | laptop, Intel Core i9-13900H (20 threads), Fedora, Docker 29 |
| Components | edge + cloud Mosquitto 2.1.4 (TLS everywhere), simulator (60x speed-up, ~250 telemetry msg/s), gateway, cloud service |
| Workers | 3 mock-LLM workers, 1 slot each → **capacity 3**. Delay: lognormal, median 2.0 s x task factor (alarm 0.6, question 0.8, summary 1.0, gap fill 1.2, export 1.0) x worker speed (1.0, 1.5, 2.5: one "Jetson-like", two "Pi-like") |
| Admission | `config/admission.yaml`: high max_queued 20 (questions 10), medium 30 / keep_free 1 / max_wait 120 s, low 40 / max_inflight 1 / keep_free 1 / max_wait 60 s |
| Latency | end to end: job created on the gateway → result received (same clock) |
| Tool | `scripts/demo_burst.py --observe 80`, 3 runs, each after ≥ 2.5 min of normal operation |

## 1. Normal load (no burst)

Gateway `/metrics` after 3 minutes of normal operation (alarms from the dataset,
a room summary per room every minute, gap filling every 90 s, JSON export every 120 s):

| class | done | rejected | p50 | p95 | max |
|---|---|---|---|---|---|
| high | 25 | 0 | 2.27 s | 3.32 s | 3.48 s |
| medium | 27 | 0 | 10.49 s | 16.83 s | 21.11 s |
| low | 15 | 0 | 11.25 s | 47.0 s | 47.0 s |

Even without a burst, the 9 summaries arrive at once every minute, and low jobs
run only one at a time (max_inflight 1), so they queue; nothing is rejected.

## 2. Load burst

Burst per run: room summaries, JSON exports and gap filling triggered 3x at once
(27 medium + 36 low jobs, on top of the periodic ones), then **6 alarms** ("HVAC
failure", floor 2) and **15 operator questions** at the same time.

### Per class (3 runs)

| class | done (r1/r2/r3) | rejected (r1/r2/r3) | p50 (r1/r2/r3) | p95 (r1/r2/r3) | max |
|---|---|---|---|---|---|
| high | 21 / 16 / 22 | 5 / 5 / 5 | 3.5 / 6.9 / 5.0 s | 13.0 / 16.0 / 17.4 s | 18.3 s |
| medium | 42 / 36 / 36 | 3 / 0 / 0 | 35.3 / 38.4 / 33.4 s | 57.0 / 69.8 / 61.9 s | 71.1 s |
| low | 0 / 2 / 6 | 39 / 36 / 42 | – / 20.8 / 33.3 s | – / 22.6 / 62.8 s | 62.8 s |

Rejection reasons over the 3 runs: high 15x `queue_full` (all operator questions);
medium 3x `queue_full`; low 14x `queue_full` + 103x `max_wait_exceeded`.

### Per task (the high class split into alarms and questions)

| task | done (3 runs) | rejected | p50 (r1/r2/r3) | max |
|---|---|---|---|---|
| alarm explanation | 29 | **0** | 2.0 / 2.8 / 2.2 s | 6.1 s |
| operator question | 30 | 15 (HTTP 429) | 10.2 / 9.2 / 13.6 s | 18.4 s |
| room summary | 114 | 3 | 35.3 / 38.4 / 33.4 s | 71.1 s |
| gap filling | 5 | 30 | – / 20.8 / 29.4 s | 33.3 s |
| JSON export | 3 | 87 | – / – / 59.4 s | 62.8 s |

The 18 injected alarms: **all explained**, median **2.85 s**, min 0.85 s, max 6.1 s.
The 45 questions: 30 answered (median 10.9 s, max 18.4 s), 15 rejected with
HTTP 429 **within 0.05 s**, `Retry-After` 8-10 s.

### What this shows

- **Strict priority works**: during a burst that keeps the medium and low queues
  full for over a minute, alarms are explained in about the same time as without
  load (median 2-3 s vs 2.3 s), because they never wait behind medium/low jobs
  and `keep_free` always leaves one slot for high jobs.
- **Graceful degradation instead of collapse**: the cost of the burst is paid by
  the classes that can afford it: medium jobs wait (p50 ~35 s instead of 10 s),
  low jobs are mostly rejected after 60 s (`max_wait_exceeded`), so queues stay
  bounded and the system recovers by itself when the burst ends.
- **Fast "no" for synchronous calls**: a question that cannot be queued gets
  HTTP 429 immediately (≤ 0.05 s) with a `Retry-After` estimate, instead of a
  30 s time-out.
- **Alarms vs. questions** (both high): in the first version, alarms waited FIFO
  behind a burst of questions; the injected alarms then took 2.7-12.3 s (most
  about 10 s). After letting alarms go ahead of questions inside the high queue
  (and limiting questions to half of it), they took 0.85-6.1 s, median 2.85 s.

## 3. Worker failure

Killed a worker (`docker kill`) while it held an operator question (3 questions in flight):

- Last Will (`workers/mock-3/status` = offline) published by the broker
  **immediately** (< 0.5 s): the killed container's TCP connection is closed by
  the kernel. A pulled network cable is detected by the keep-alive instead:
  up to 1.5 x 5 s = 7.5 s.
- Gateway: `WORKER_OFFLINE worker=mock-3 capacity=2 requeued=1` and the job went
  back to the **front** of the high queue (`attempt=2`); it was released to the
  next free worker 1.0 s later and answered; **all 3 questions returned 200**.

## 4. Parallel preprocessing

`python -m preprocess --copies 8`: 72 room windows (90 dataset minutes each),
cleaning + Hampel spike detection + statistics + gap series; sequential vs.
`ProcessPoolExecutor` (process start-up excluded, pool warmed up):

| processes | time | speed-up |
|---|---|---|
| 1 | 0.28 s | 1.0x |
| 2 | 0.14 s | 1.8x |
| 4 (like a Raspberry Pi 4) | 0.08 s | 3.1x |
| 8 | 0.05 s | 5.1x |

In the running system the gateway preprocesses the 9 rooms once a minute in
~20 ms with 4 processes (`preprocess rooms=9 processes=4 pids=...` in the log).
The work per room is small, so the gain is limited by pickling the windows to
and from the processes; on the slower Pi CPU the relative gain is larger.

## 5. Cloud report (split by floor)

Report for 2004-03-01 (15,876 archived readings, mock LLM): split into 3 floors →
statistics per floor in 3 processes in 0.17 s → 3 floor summaries in parallel
threads (2.3, 2.9 and 3.4 s, overlapping) → merge → total **9.8 s** from the
gateway's request to the retained result arriving back over the bridge.
Sequential floor summaries would have taken ~8.6 s instead of 3.4 s for that step.

## 6. Real model (laptop CPU)

Qwen2.5-0.5B-Instruct Q4_K_M in llama-server, 4 threads, temperature 0:
0.6-2.6 s per task (alarm 1.4-2.6 s, summary 0.8-1.8 s, export 2.2 s).
Observations that changed the design:
- the 0.5B model named the wrong room as the warmest, and explained a 122 °C
  reading as "a real change in the room" → the gateway now computes such facts
  (`gateway/facts.py`) and the model only phrases them; afterwards both answers
  were correct;
- for JSON outputs the model sometimes copies the wrong number or changes known
  values → outputs are validated and replaced by a deterministic fallback
  (`meta.method = fallback` in the result), never silently wrong.

## To measure on the hardware (fill in)

Run `scripts/demo_burst.py` from the laptop against Pi 2 (keep `chrony` running
on all devices: latency uses the gateway's clock for the job and the laptop's for
the result; or run the script on Pi 2 itself).

| | Pi 1 (CPU) | Jetson Nano (CUDA / CPU) | Cloud VM (1.5B) |
|---|---|---|---|
| alarm explanation, single job | | | – |
| room summary, single job | | | – |
| floor summary (cloud) | – | – | |
| jobs done in one burst run | | | – |

| class (burst on hardware) | done | rejected | p50 | p95 | max |
|---|---|---|---|---|---|
| high | | | | | |
| medium | | | | | |
| low | | | | | |

Also worth recording: how much faster the Jetson is than the Pi (it should pull
proportionally more jobs: see `jobs_done` per worker on the dashboard), and the
time from pulling the Jetson's network cable to `WORKER_OFFLINE` in the gateway log.

## Limitations to mention

- Laptop numbers use mock delays, not real inference; the scheduling behaviour
  (who waits, who is rejected) is the same, the absolute times are not.
- No preemption: a running LLM call is never interrupted; `keep_free` reserves a
  slot instead, which costs some throughput for medium/low work.
- Capacity is counted in slots, not in model speed: a slow worker's slot counts
  as much as a fast one's; the pull model compensates (fast workers return sooner).
- The gateway is a single point of failure (as is the edge broker); jobs are not
  persisted across a gateway restart (workers and the queue state are rebuilt
  from retained statuses, queued jobs are lost).
