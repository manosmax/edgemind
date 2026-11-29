"""Periodic jobs: room summaries (medium), gap filling and JSON export (low),
and the daily building report (cloud).

Every `summary_every_s` the gateway takes the last `window_min` minutes (dataset
time) of every room from its telemetry store, preprocesses all rooms in
parallel in a process pool, and submits one room summary job per room. Gap
filling and JSON export reuse the latest preprocessing results on their own,
slower schedules. All jobs go through admission control like any other job, so
under overload they are the ones that wait or get rejected.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Executor
from datetime import UTC, datetime

from common.logging_setup import kv
from common.schemas import Job, Priority, Sensor, Task
from preprocess.windows import process_rooms, stats_text

log = logging.getLogger("periodic")


class PeriodicJobs:
    def __init__(self, scheduler, pool: Executor, cfg: dict, pool_size: int, reports=None):
        self.scheduler = scheduler
        self.reports = reports  # gateway.cloud_jobs.CloudReports (None = no cloud tier)
        self._last_day: str | None = None
        self.pool = pool
        self.pool_size = pool_size
        self.window_min = float(cfg.get("window_min", 60))
        self.every = {
            "summary": float(cfg.get("summary_every_s", 60)),
            "gap_fill": float(cfg.get("gap_fill_every_s", 90)),
            "export": float(cfg.get("export_every_s", 120)),
        }
        self.gap_fill_max_rooms = int(cfg.get("gap_fill_max_rooms", 3))
        self.first_run_after_s = float(cfg.get("first_run_after_s", 20))
        self.latest: dict[str, dict] = {}  # room -> last preprocessing result
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="periodic", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        # Wait for telemetry first, then stagger the three tasks by 20 s each so
        # they do not all hit the queues in the same second.
        start = time.monotonic() + self.first_run_after_s
        next_run = {name: start + 20 * i for i, name in enumerate(self.every)}
        while not self._stop.wait(1.0):
            now = time.monotonic()
            for name, due in next_run.items():
                if now < due:
                    continue
                next_run[name] = now + self.every[name]
                try:
                    getattr(self, f"run_{name}")()
                except Exception:
                    log.exception(kv("periodic_failed", task=name))
            self.check_new_day()

    def check_new_day(self) -> None:
        """'Daily' report in dataset time: when the replay enters a new day,
        ask the cloud for the report of the day that just ended."""
        ts = self.scheduler.telemetry.latest_ts
        if not ts or self.reports is None:
            return
        day = datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")
        if self._last_day is not None and day > self._last_day:
            self.reports.request(self._last_day)
        self._last_day = day

    # ----- the three periodic tasks -----

    def preprocess(self) -> dict[str, dict]:
        store = self.scheduler.telemetry
        if store.count == 0:
            return {}
        rooms = self.scheduler.building.rooms
        windows = {r: store.room_window(r, self.window_min) for r in rooms}
        t0 = time.perf_counter()
        results = process_rooms(self.pool, windows, self.window_min, store.latest_ts)
        pids = sorted({r["pid"] for r in results.values()})
        log.info(kv("preprocess", rooms=len(results), processes=self.pool_size,
                    pids=",".join(map(str, pids)),
                    took=f"{(time.perf_counter() - t0) * 1000:.0f}ms",
                    anomalies=sum(r["anomaly_count"] for r in results.values())))  # fmt: skip
        self.latest = results
        return results

    def run_summary(self) -> None:
        for room_id, res in self.preprocess().items():
            room = self.scheduler.building.rooms[room_id]
            context = {
                "room": room_id,
                "room_name": room.name,
                "floor": room.floor,
                "window_min": int(self.window_min),
                "stats": stats_text(res["stats"]),
                "missing": f"{res['missing']} of {res['expected']}",
                "anomalies": "; ".join(res["anomalies"]) or "none",
            }
            self.scheduler.submit(
                Job(
                    task=Task.ROOM_SUMMARY,
                    priority=Priority.MEDIUM,
                    context=context,
                    meta={"room": room_id},
                )  # fmt: skip
            )

    def run_gap_fill(self) -> None:
        if not self.latest:
            self.preprocess()
        candidates = [(r, res["gap"]) for r, res in self.latest.items() if res.get("gap")]
        # rooms with the most gaps first
        candidates.sort(key=lambda c: c[1]["series"].count(None), reverse=True)
        for room_id, gap in candidates[: self.gap_fill_max_rooms]:
            context = {
                "room": room_id,
                "mote": gap["mote"],
                "sensor": gap["sensor"],
                "series": gap["series"],
                "length": len(gap["series"]),
            }
            self.scheduler.submit(
                Job(task=Task.GAP_FILL, priority=Priority.LOW, context=context,
                    meta={"room": room_id, "mote": gap["mote"], "sensor": gap["sensor"]})
            )  # fmt: skip

    def run_export(self) -> None:
        if not self.latest:
            self.preprocess()
        end = self.scheduler.telemetry.latest_ts
        period = f"{_fmt(end - self.window_min * 60)} to {_fmt(end)} UTC" if end else "n/a"
        for room_id, res in self.latest.items():
            stats = res["stats"]
            context = {
                "room": room_id,
                "room_name": self.scheduler.building.rooms[room_id].name,
                "period": period,
                "stats": stats_text(stats),
                "anomalies": "; ".join(res["anomalies"]) or "none",
                "anomaly_count": res["anomaly_count"],
            }
            for sensor in (Sensor.TEMPERATURE, Sensor.HUMIDITY, Sensor.LIGHT):
                if sensor.value in stats:
                    context[f"{sensor.value}_mean"] = stats[sensor.value]["mean"]
            self.scheduler.submit(
                Job(
                    task=Task.JSON_EXPORT,
                    priority=Priority.LOW,
                    context=context,
                    meta={"room": room_id},
                )  # fmt: skip
            )


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M")
