"""Building-wide daily report: split by floor, process floors in parallel, merge.

1. Split   - load one dataset day from the SQLite archive, group rows by floor.
2. Map     - per floor, in a PROCESS pool: clean and summarise every room
             (the same preprocessing as on the edge) -> floor statistics.
3. Map     - per floor, in a THREAD pool: ask the LLM for a floor summary
             (LLM calls wait on llama-server over HTTP, so threads suffice).
4. Reduce  - merge the floor statistics into building averages and ask the
             LLM for one building report built from the floor summaries.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from concurrent.futures import Executor, ThreadPoolExecutor

from common.building import Building
from common.logging_setup import kv
from common.schemas import CloudReport, CloudReportJob, ResultStatus
from preprocess.windows import SUMMARY_SENSORS, process_room, stats_text
from worker.llm import LLM
from worker.prompting import render

log = logging.getLogger("cloud")

Row = tuple[float, int, str, str, str, float | None]  # ts, mote, floor, room, sensor, value


def floor_stats(floor: str, rows: list[Row]) -> dict:
    """Statistics of one floor (runs in a separate process)."""
    windows: dict[str, dict] = defaultdict(dict)  # room -> mote -> sensor -> series
    for ts, mote, _floor, room, sensor, value in rows:
        windows[room].setdefault(mote, {}).setdefault(sensor, []).append((ts, value))
    start, end = rows[0][0], rows[-1][0]
    window_min = max(1.0, (end - start) / 60)
    rooms = {room: process_room(room, w, window_min, end) for room, w in sorted(windows.items())}
    return {"floor": floor, "rows": len(rows), "rooms": rooms, "means": merge_means(rooms)}


def merge_means(parts: dict[str, dict]) -> dict[str, dict]:
    """Weighted mean/min/max per sensor over several rooms (or floors)."""
    out = {}
    for sensor in SUMMARY_SENSORS:
        items = [p["stats"][sensor] for p in parts.values() if sensor in p.get("stats", {})]
        n = sum(i["n"] for i in items)
        if n:
            out[sensor] = {
                "mean": round(sum(i["mean"] * i["n"] for i in items) / n, 2),
                "min": min(i["min"] for i in items),
                "max": max(i["max"] for i in items),
                "std": 0.0,
                "n": n,
            }
    return out


class ReportBuilder:
    def __init__(self, storage, llm: LLM, building: Building, pool: Executor):
        self.storage = storage
        self.llm = llm
        self.building = building
        self.pool = pool

    def build(self, job: CloudReportJob) -> CloudReport:
        t0 = time.perf_counter()
        rows = self.storage.readings_of_day(job.date)
        if not rows:
            return CloudReport(job_id=job.job_id, date=job.date, status=ResultStatus.FAILED,
                               reason="no archived readings for this day",
                               created_at=job.created_at)  # fmt: skip

        # 1. split by floor
        by_floor: dict[str, list[Row]] = defaultdict(list)
        for row in rows:
            by_floor[row[2]].append(row)
        floors = sorted(by_floor)
        log.info(kv("report_split", job=job.job_id, date=job.date, rows=len(rows),
                    floors=",".join(floors)))  # fmt: skip

        # 2. statistics per floor, in parallel processes
        futures = {f: self.pool.submit(floor_stats, f, by_floor[f]) for f in floors}
        stats = {f: fut.result() for f, fut in futures.items()}
        log.info(kv("report_stats_done", job=job.job_id, took=f"{time.perf_counter() - t0:.2f}s"))

        # 3. one LLM summary per floor, in parallel threads
        def summarise(floor: str) -> str:
            s = stats[floor]
            attention = [r for r, res in s["rooms"].items() if res["anomaly_count"]]
            rooms_text = "\n".join(
                f"{r} {self.building.rooms[r].name}: {stats_text(res['stats'])}"
                for r, res in s["rooms"].items()
            )
            anomalies = [a for res in s["rooms"].values() for a in res["anomalies"]][:8]
            t = time.perf_counter()
            text = self.llm.complete(
                render("floor_summary", {
                    "floor": floor, "floor_name": self.building.floors.get(floor, floor),
                    "date": job.date, "rooms": rooms_text, "stats": stats_text(s["means"]),
                    "anomalies": "; ".join(anomalies) or "none",
                    "attention": ", ".join(attention) or "none",
                })
            ).strip()  # fmt: skip
            log.info(kv("floor_summary_done", job=job.job_id, floor=floor,
                        took=f"{time.perf_counter() - t:.2f}s"))  # fmt: skip
            return text

        with ThreadPoolExecutor(len(floors), thread_name_prefix="floor") as threads:
            summaries = dict(zip(floors, threads.map(summarise, floors), strict=True))

        # 4. merge into one building report
        means = merge_means({f: {"stats": s["means"]} for f, s in stats.items()})
        attention = [r for s in stats.values() for r, res in s["rooms"].items()
                     if res["anomaly_count"]]  # fmt: skip
        summary = self.llm.complete(
            render("building_report", {
                "building": self.building.name, "date": job.date, "stats": stats_text(means),
                "floor_summaries": "\n".join(f"Floor {f}: {t}" for f, t in summaries.items()),
                "attention": ", ".join(attention) or "none",
            })
        ).strip()  # fmt: skip
        log.info(kv("report_done", job=job.job_id, date=job.date,
                    took=f"{time.perf_counter() - t0:.2f}s"))  # fmt: skip
        return CloudReport(
            job_id=job.job_id,
            date=job.date,
            status=ResultStatus.DONE,
            summary=summary,
            floor_summaries=summaries,
            floor_stats={
                f: {
                    "rows": s["rows"],
                    "means": s["means"],
                    "attention": [r for r, res in s["rooms"].items() if res["anomaly_count"]],
                }
                for f, s in stats.items()
            },  # fmt: skip
            created_at=job.created_at,
        )
