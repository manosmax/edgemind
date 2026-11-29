"""Create a load burst on the edge and measure what happens per priority class.

    uv run python scripts/demo_burst.py                 # laptop (Docker Compose)
    uv run python scripts/demo_burst.py --gateway https://edgemind-pi2.local:8000 \\
        --broker edgemind-pi2.local                     # real hardware

What it does (each step is printed with a timestamp):
  1. observes results/+ and gateway/status with the read-only "admin" certificate;
  2. fills the medium and low queues: runs the periodic room summaries, JSON
     exports and gap filling several times at once (POST /periodic/...);
  3. while the queues are full, injects alarms (an "HVAC failure" on one floor,
     published with the simulator's certificate) and fires operator questions
     at the same time (POST /ask);
  4. watches for --observe seconds, then prints per class: done, rejected, and
     latency p50 / p95 / max, plus the time each alarm needed to be explained;
  5. saves everything to runs/burst-<time>.json (numbers for docs/report-notes.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import httpx
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

ROOT = Path(__file__).resolve().parent.parent
CLASSES = ("high", "medium", "low")


def stamp(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S}  {msg}", flush=True)


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


class Observer:
    """Collects every job result published during the run."""

    def __init__(self, host: str, port: int, certs: Path):
        self.t0 = time.time()
        self.results: dict[str, dict] = {}  # job_id -> final result (done/failed/rejected)
        self.status: dict = {}
        self.dataset_ts = 0.0
        self.lock = threading.Lock()
        client_id = f"burst-observer-{random.randint(0, 9999)}"
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv5)
        c.tls_set(str(certs / "ca.crt"), str(certs / "admin.crt"), str(certs / "admin.key"))
        c.on_message = self._on_message
        c.connect(host, port)
        c.subscribe([("results/+", 1), ("gateway/status", 0), ("telemetry/2/2-C/temperature", 0)])
        c.loop_start()
        self.client = c

    def _on_message(self, client, userdata, msg):
        data = json.loads(msg.payload)
        if msg.topic == "gateway/status":
            self.status = data
        elif msg.topic.startswith("telemetry/"):
            self.dataset_ts = data["ts"]
        elif data["status"] != "accepted" and data["created_at"] >= self.t0:
            data["received_at"] = time.time()
            with self.lock:
                self.results.setdefault(data["job_id"], data)

    def status_line(self) -> str:
        s = self.status
        if not s:
            return "(no gateway status yet)"

        def fmt(key):
            return "/".join(f"{c[0]}{s[key][c]}" for c in CLASSES)

        return (f"capacity={s['capacity']} queued={fmt('queued')} inflight={fmt('inflight')} "
                f"rejected={fmt('rejected')}")  # fmt: skip


def publish_alarms(host: str, port: int, certs: Path, n: int, dataset_ts: float) -> list[str]:
    """An 'HVAC failure' on floor 2: temperature alarms from several motes."""
    c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="burst-alarms", protocol=mqtt.MQTTv5)
    c.tls_set(str(certs / "ca.crt"), str(certs / "simulator.crt"), str(certs / "simulator.key"))
    c.connect(host, port)
    c.loop_start()
    motes = [(7, "2-A"), (2, "2-B"), (31, "2-C"), (9, "2-A"), (4, "2-B"), (33, "2-C"),
             (11, "2-A"), (5, "2-B"), (35, "2-C"), (8, "2-A")]  # fmt: skip
    ids = []
    for i in range(n):
        mote, room = motes[i % len(motes)]
        alarm_id = f"burst{i:02d}"
        alarm = {"v": 1, "alarm_id": alarm_id, "mote": mote, "floor": "2", "room": room,
                 "sensor": "temperature", "value": round(34 + random.random() * 4, 2),
                 "threshold": 30.0, "direction": "above", "ts": dataset_ts,
                 "raised_at": time.time()}  # fmt: skip
        c.publish(f"alarms/{room}", json.dumps(alarm), qos=1).wait_for_publish(5)
        ids.append(alarm_id)
        time.sleep(0.3)
    c.loop_stop()
    c.disconnect()
    return ids


async def ask_many(gateway: str, token: str, ca: Path, n: int) -> list[dict]:
    questions = ["Which room is the warmest right now?", "Is anything wrong on floor 2?",
                 "How humid is the kitchen?", "Which room is the darkest?"]  # fmt: skip
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(verify=str(ca), timeout=60, headers=headers) as http:

        async def one(i: int) -> dict:
            t = time.time()
            r = await http.post(f"{gateway}/ask", json={"question": questions[i % len(questions)]})
            return {"status": r.status_code, "latency_s": round(time.time() - t, 2),
                    "retry_after": r.headers.get("Retry-After")}  # fmt: skip

        return await asyncio.gather(*(one(i) for i in range(n)))


def main() -> None:
    p = argparse.ArgumentParser(description="EdgeMind load burst")
    p.add_argument("--gateway", default="https://localhost:8000")
    p.add_argument("--broker", default="localhost")
    p.add_argument("--port", type=int, default=8883)
    p.add_argument("--certs", type=Path, default=ROOT / "certs")
    p.add_argument("--repeat", type=int, default=3, help="runs of each periodic task")
    p.add_argument("--alarms", type=int, default=6)
    p.add_argument("--questions", type=int, default=15)
    p.add_argument("--observe", type=int, default=90, help="seconds to watch after the burst")
    args = p.parse_args()

    token = (args.certs / "api_token").read_text().strip()
    http = httpx.Client(verify=str(args.certs / "ca.crt"), timeout=60,
                        headers={"Authorization": f"Bearer {token}"})  # fmt: skip
    obs = Observer(args.broker, args.port, args.certs)
    time.sleep(2)
    stamp(f"before the burst: {obs.status_line()}")

    stamp(f"BURST 1/2: periodic summaries, exports and gap filling x{args.repeat} (medium + low)")
    for task in ("summary", "export", "gap_fill"):
        r = http.post(f"{args.gateway}/periodic/{task}", params={"repeat": args.repeat})
        r.raise_for_status()
    time.sleep(1)
    stamp(f"queues are full: {obs.status_line()}")

    stamp(f"BURST 2/2: {args.alarms} alarms (HVAC failure, floor 2) + {args.questions} questions")
    alarm_ids = []
    alarm_thread = threading.Thread(
        target=lambda: alarm_ids.extend(
            publish_alarms(args.broker, args.port, args.certs, args.alarms, obs.dataset_ts)
        )
    )
    alarm_thread.start()
    answers = asyncio.run(ask_many(args.gateway, token, args.certs / "ca.crt", args.questions))
    alarm_thread.join()
    codes = defaultdict(int)
    for a in answers:
        codes[a["status"]] += 1
    stamp(f"questions: {dict(codes)} (200 = answered, 429 = rejected: busy)")

    end = time.time() + args.observe
    while time.time() < end:
        time.sleep(5)
        stamp(obs.status_line())

    # ----- results per class -----
    with obs.lock:
        results = list(obs.results.values())
    table = {}
    for cls in CLASSES:
        done = [r["received_at"] - r["created_at"] for r in results
                if r["priority"] == cls and r["status"] == "done"]  # fmt: skip
        rejected = [r for r in results if r["priority"] == cls and r["status"] == "rejected"]
        reasons = defaultdict(int)
        for r in rejected:
            reasons[r["reason"]] += 1
        table[cls] = {
            "done": len(done),
            "rejected": len(rejected),
            "rejected_reasons": dict(reasons),
            "p50_s": round(pct(done, 50), 2) if done else None,
            "p95_s": round(pct(done, 95), 2) if done else None,
            "max_s": round(max(done), 2) if done else None,
        }
    by_task = {}
    for task in sorted({r["task"] for r in results}):
        done = [r["received_at"] - r["created_at"] for r in results
                if r["task"] == task and r["status"] == "done"]  # fmt: skip
        by_task[task] = {
            "done": len(done),
            "rejected": sum(1 for r in results if r["task"] == task and r["status"] == "rejected"),
            "p50_s": round(pct(done, 50), 2) if done else None,
            "max_s": round(max(done), 2) if done else None,
        }
    alarms = {}
    for r in results:
        aid = r.get("meta", {}).get("alarm_id")
        if aid in alarm_ids:
            alarms[aid] = {"status": r["status"], "worker": r.get("worker_id"),
                           "latency_s": round(r["received_at"] - r["created_at"], 2)}  # fmt: skip

    print()
    print(
        f"{'class':8} {'done':>5} {'rejected':>9} {'p50 s':>7} {'p95 s':>7} {'max s':>7}  reasons"
    )

    def f(v):
        return "-" if v is None else f"{v:.2f}"

    for cls, row in table.items():
        times = f"{f(row['p50_s']):>7} {f(row['p95_s']):>7} {f(row['max_s']):>7}"
        reasons = row["rejected_reasons"] or ""
        print(f"{cls:8} {row['done']:>5} {row['rejected']:>9} {times}  {reasons}")
    print(f"\n{'task':18} {'done':>5} {'rejected':>9} {'p50 s':>7} {'max s':>7}")
    for task, row in by_task.items():
        print(f"{task:18} {row['done']:>5} {row['rejected']:>9} {f(row['p50_s']):>7} "
              f"{f(row['max_s']):>7}")  # fmt: skip
    print("\nalarms injected during the burst (time from alarm to explanation):")
    for aid in alarm_ids:
        a = alarms.get(aid, {"status": "no result", "latency_s": None, "worker": None})
        print(f"  {aid}: {a['status']:9} {a['latency_s']} s on {a['worker']}")
    print(f"\nquestions: {dict(codes)}")

    out = ROOT / "runs" / f"burst-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"args": {k: str(v) for k, v in vars(args).items()},
                               "classes": table, "tasks": by_task, "alarms": alarms,
                               "questions": answers}, indent=2))  # fmt: skip
    print(f"saved: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
