# EdgeMind

Edge middleware for LLM-assisted smart building monitoring.

Sensors in a building publish readings over MQTT. Small language models on edge
devices (Raspberry Pi, Jetson Nano) turn them into **alarm explanations, room
summaries, filled-in missing values and JSON exports**. An operator asks questions
from a web dashboard. Building-wide daily reports run on a larger model in the
**cloud**. An edge **gateway** sorts every request into a priority class and
admits, queues or rejects it, so **alarms stay fast even when the edge is
overloaded**.

Course project for CK903 (University of Patras), one person.

```mermaid
flowchart LR
    SIM["Pi 1: simulator<br/>(Intel Lab dataset)"] -- "telemetry, alarms" --> B[("Pi 2: Mosquitto<br/>TLS + ACL")]
    B <--> GW["Pi 2: gateway<br/>admission control<br/>REST + dashboard"]
    B -- "jobs ($share)" --> W1["Pi 1: LLM worker"]
    B -- "jobs ($share)" --> W2["Jetson Nano: LLM worker"]
    B == "MQTT bridge (TLS)" ==> C[("Cloud VM: broker<br/>archive + reports")]
    U["Laptop browser"] -- "WSS + HTTPS" --> GW
```

More diagrams (job life cycle, admission rules, security): [docs/architecture.md](docs/architecture.md).
All topics, payloads and endpoints: [docs/topics.md](docs/topics.md).

## Quick start (one laptop, Docker Compose)

Needs Docker (or Podman) with Compose, [uv](https://docs.astral.sh/uv/) and `make`.

```sh
git clone https://github.com/manosmax/edgemind && cd edgemind
make data      # download + prepare the Intel Lab dataset (34 MB) into data/
make certs     # private CA, certificates, API token -> certs/, deploy/.env (git-ignored)
make up        # brokers, simulator, gateway, 3 mock-LLM workers, cloud service (all TLS)
```

- Dashboard: <https://localhost:8000>. Import `certs/ca.crt` into the browser as a
  trusted authority first, then paste the token from `certs/api_token` into the
  "API token" field.
- Ask from the command line:
  ```sh
  curl --cacert certs/ca.crt -H "Authorization: Bearer $(cat certs/api_token)" \
       -H 'content-type: application/json' -d '{"question": "Which room is the warmest?"}' \
       https://localhost:8000/ask
  ```
- Overload it: `uv run python scripts/demo_burst.py`; check security: `uv run python scripts/security_check.py`.
- A worker with a **real** model (llama.cpp container, Qwen2.5-0.5B): `make up-llm`.
- Logs: `make logs`; stop: `make down` (`make clean` also deletes the cloud archive).
- Podman (rootless): `make up COMPOSE="podman compose" HOST_UID=0 HOST_GID=0`.

The full 10-minute demo script: [docs/demo.md](docs/demo.md).

## Hardware setup

| Node | Runs | Setup script |
|---|---|---|
| Raspberry Pi 1 | simulator + LLM worker (llama.cpp, CPU) | `deploy/setup/setup_pi1.sh` |
| Raspberry Pi 2 | Mosquitto (TLS, ACL, bridge), gateway, REST API, dashboard | `deploy/setup/setup_pi2.sh` |
| Jetson Nano | LLM worker (llama.cpp, CUDA if it builds, else CPU) | `deploy/setup/setup_jetson.sh` |
| Cloud VM | Mosquitto (bridge endpoint), cloud service, llama.cpp (larger model) | `deploy/setup/setup_cloud.sh` |
| Laptop | browser (dashboard) | – |

Step by step: [docs/hardware.md](docs/hardware.md). In short: create the
certificates on the laptop with the devices' host names, pack one bundle per
device (`scripts/pack_device.sh`), copy it over, clone the repository on the
device and run its setup script. Services run as systemd units
(`deploy/systemd/`).

## How the course requirements are met

| Requirement | How | Where |
|---|---|---|
| Real-life distributed application, several devices | smart building monitoring: 2 Raspberry Pis, Jetson Nano, cloud VM, laptop; real sensor dataset (54 motes) | [architecture](docs/architecture.md), [`deploy/`](deploy) |
| Parallelisation of heavyweight tasks | (1) several LLM workers in parallel, pull model; (2) per-room preprocessing in a `ProcessPoolExecutor`; (3) cloud report split by floor, floors in parallel (processes + threads), then merged | [`worker/worker.py`](worker/worker.py), [`preprocess/windows.py`](preprocess/windows.py), [`gateway/periodic.py`](gateway/periodic.py), [`cloud/report.py`](cloud/report.py) |
| Publish/subscribe | telemetry, alarms, results, heartbeats, retained status, shared subscription for jobs | [`common/topics.py`](common/topics.py), [docs/topics.md](docs/topics.md) |
| Asynchronous interaction | jobs and results correlated by `job_id`; cloud reports over the bridge | [`gateway/scheduler.py`](gateway/scheduler.py), [`gateway/cloud_jobs.py`](gateway/cloud_jobs.py) |
| Synchronous interaction | `POST /ask`: waits for the answer or returns HTTP 429 | [`gateway/api.py`](gateway/api.py) |
| Middleware for data exchange | MQTT (Mosquitto 2), MQTT over WebSocket, edge-cloud bridge, versioned JSON schemas | [`config/mosquitto/`](config/mosquitto), [`common/schemas.py`](common/schemas.py), [`common/mqtt.py`](common/mqtt.py) |
| QoS | MQTT QoS 0/1 per flow, retained state, Last Will; priority classes with admission control, per-class limits, max wait, re-queue on worker failure | [`gateway/admission.py`](gateway/admission.py), [`config/admission.yaml`](config/admission.yaml), [tests](tests/test_admission.py) |
| Security | private CA, TLS everywhere, client certificates (CN = identity), per-identity ACLs, TLS bridge with its own certificate, HTTPS + bearer token, no secrets in git | [`scripts/make_certs.sh`](scripts/make_certs.sh), [`config/mosquitto/edge.acl`](config/mosquitto/edge.acl), [`scripts/security_check.py`](scripts/security_check.py) |
| Measurements | burst run: latency and rejections per class | [docs/report-notes.md](docs/report-notes.md), [`scripts/demo_burst.py`](scripts/demo_burst.py) |

## Repository layout

```
common/      message schemas (pydantic), topic names, MQTT helper, logging, config, building layout
simulator/   dataset preparation and replay -> telemetry; threshold alarms (hysteresis, cooldown)
gateway/     admission.py (rules), scheduler.py (MQTT glue), periodic.py, facts.py, api.py, static/ (dashboard)
worker/      MQTT worker, mock_llm.py, llama_client.py, prompts/, JSON output checks
preprocess/  per-room cleaning / statistics / anomaly flags, gap filling
cloud/       SQLite archive, building report (split by floor, merge)
config/      admission.yaml, periodic.yaml, rooms.yaml, simulator.yaml, workers/*.yaml, mosquitto/
deploy/      docker-compose.yml, Dockerfile, systemd/, setup/ (one script per device)
scripts/     get_data.sh, make_certs.sh, pack_device.sh, get_model.sh, run_llama_server.sh,
             demo_burst.py, security_check.py
tests/       unit tests (pytest), small dataset sample in tests/data/
docs/        architecture.md, topics.md, demo.md, hardware.md, report-notes.md
```

Differences from the original plan, and why:
- `common/topics.py`, `common/building.py`: topic names and the room layout are
  used by several components, so they live in one place.
- `gateway/facts.py`: a 0.5B model answered "which room is warmest?" wrongly and
  did not recognise a 122 °C reading as a sensor fault; the gateway now computes
  such facts and the model only phrases them.
- Workers use one shared subscription `$share/workers/jobs/+` (not one per class),
  and a worker is a group member only while it has a free slot: Mosquitto
  round-robins regardless of how busy a member is.
- The dashboard logs in to MQTT with a password (read-only) on the WebSocket
  listener, because browsers cannot easily present client certificates.

## Development

```sh
uv sync            # Python 3.12 environment with dev tools
make test          # pytest (unit tests, no broker needed)
make lint          # ruff
uv run python -m preprocess --copies 8   # sequential vs. process pool benchmark
```

## Data and licences

- Intel Berkeley Research Lab sensor data: P. Bodik, W. Hong, C. Guestrin,
  S. Madden, M. Paskin, R. Thibaux, 2004,
  <https://db.csail.mit.edu/labdata/labdata.html>. Downloaded by
  `scripts/get_data.sh`; only a small sample is in `tests/data/`.
- The mote-to-room layout in `config/rooms.yaml` is invented for this project
  (the real lab is one floor).
- Models: Qwen2.5-0.5B/1.5B-Instruct GGUF (Apache-2.0), downloaded by `scripts/get_model.sh`.
- `gateway/static/vendor/mqtt.min.js`: MQTT.js 5.16.1 (MIT).
- EdgeMind itself: MIT licence, see [LICENSE](LICENSE).
