"""Preprocessing of one room's sensor window: cleaning, statistics, anomaly flags.

`process_room` is a plain function of its inputs (no shared state), so the
gateway can run one call per room in parallel in a ProcessPoolExecutor
(see `process_rooms`). Steps for every mote and sensor:

1. Cleaning: drop missing values and physically impossible ones (a dying mote
   reports e.g. 122 C or -4 % humidity); the impossible ones become
   "sensor_fault" anomalies.
2. Spike detection (temperature, humidity) with a Hampel filter: a value further
   than 3 robust standard deviations (1.4826 x MAD) from the median of its
   neighbours is a "spike".
3. Statistics per sensor over all clean values of the room: mean, min, max, std.
4. Missing readings: expected samples (one per ~31 s) minus received ones.
5. Gap candidate: the series with the most gaps, resampled on the 31 s grid
   with None for missing slots; the gateway sends it to an LLM for gap filling.
"""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import Executor
from statistics import fmean, median, pstdev

from common.logging_setup import kv
from common.schemas import SENSOR_UNITS, Sensor

log = logging.getLogger("preprocess")

PERIOD_S = 31.0  # the Intel Lab motes report about every 31 seconds
LIMITS = {
    "temperature": (-10.0, 60.0),
    "humidity": (0.0, 100.0),
    "light": (0.0, 100000.0),
    "voltage": (1.5, 3.5),
}
SUMMARY_SENSORS = ("temperature", "humidity", "light")

Series = list[tuple[float, float | None]]  # [(ts, value or None)]
Window = dict[int, dict[str, Series]]  # mote -> sensor -> series


def hampel_outliers(values: list[float], half_window: int = 5, n_sigmas: float = 3.0) -> list[int]:
    """Indexes of spikes: points far from the median of their neighbourhood."""
    outliers = []
    for i, x in enumerate(values):
        lo, hi = max(0, i - half_window), min(len(values), i + half_window + 1)
        neighbourhood = values[lo:hi]
        med = median(neighbourhood)
        mad = median(abs(v - med) for v in neighbourhood)
        # a minimum spread avoids flagging tiny wiggles on a perfectly flat signal
        sigma = max(1.4826 * mad, 0.05 * max(abs(med), 1.0))
        if abs(x - med) > n_sigmas * sigma:
            outliers.append(i)
    return outliers


def resample(series: Series, end_ts: float, slots: int) -> list[float | None]:
    """Put readings on a regular 31 s grid ending at end_ts; empty slots are None."""
    grid: list[float | None] = [None] * slots
    start = end_ts - slots * PERIOD_S
    for ts, value in series:
        k = int((ts - start) // PERIOD_S)
        if 0 <= k < slots and value is not None:
            grid[k] = round(value, 3)
    return grid


def process_room(room_id: str, window: Window, window_min: float, end_ts: float) -> dict:
    """Clean, summarise and flag one room's window. Runs in a separate process."""
    t0 = time.perf_counter()
    expected_per_series = max(1, int(window_min * 60 / PERIOD_S))
    clean: dict[str, list[float]] = {s: [] for s in LIMITS}
    anomalies: list[str] = []
    missing = expected = 0
    gap_best: tuple[int, int, str, list[float | None]] | None = None  # (gaps, mote, sensor, grid)

    for mote, sensors in sorted(window.items()):
        for sensor, series in sensors.items():
            lo, hi = LIMITS[sensor]
            values = [v for _, v in series if v is not None]
            good = [v for v in values if lo <= v <= hi]
            if len(good) < len(values):
                bad = next(v for v in values if not lo <= v <= hi)
                anomalies.append(f"mote {mote} {sensor} sensor_fault ({bad:.1f})")
            # Spikes only for temperature/humidity: light really jumps when lamps switch.
            spikes = hampel_outliers(good) if sensor in ("temperature", "humidity") else []
            for i in spikes:
                anomalies.append(f"mote {mote} {sensor} spike ({good[i]:.1f})")
            clean[sensor] += good
            expected += expected_per_series
            missing += max(0, expected_per_series - len(good))
            if sensor in SUMMARY_SENSORS:
                grid = resample(series, end_ts, 20)
                gaps = grid.count(None)
                if 0 < gaps < len(grid) - 2 and (gap_best is None or gaps > gap_best[0]):
                    gap_best = (gaps, mote, sensor, grid)

    stats = {
        s: {
            "mean": round(fmean(v), 2),
            "min": round(min(v), 2),
            "max": round(max(v), 2),
            "std": round(pstdev(v), 2),
            "n": len(v),
        }
        for s, v in clean.items()
        if v
    }
    took = time.perf_counter() - t0
    log.debug(kv("room_done", room=room_id, pid=os.getpid(), anomalies=len(anomalies),
                took=f"{took * 1000:.1f}ms"))  # fmt: skip
    return {
        "room": room_id,
        "pid": os.getpid(),  # which worker process did this room (shows the parallelism)
        "stats": stats,
        "missing": missing,
        "expected": expected,
        "anomalies": anomalies[:10],  # enough for a prompt
        "anomaly_count": len(anomalies),
        "gap": None
        if gap_best is None
        else {"mote": gap_best[1], "sensor": gap_best[2], "series": gap_best[3]},
    }


def process_rooms(
    pool: Executor, windows: dict[str, Window], window_min: float, end_ts: float
) -> dict[str, dict]:
    """Process every room in parallel: one task per room in the process pool."""
    futures = {
        room: pool.submit(process_room, room, window, window_min, end_ts)
        for room, window in windows.items()
    }
    return {room: f.result() for room, f in futures.items()}


def stats_text(stats: dict) -> str:
    """'temperature mean 21.3 C (min 20.1, max 22.8), humidity mean ...'."""
    parts = []
    for sensor in SUMMARY_SENSORS:
        if sensor in stats:
            s = stats[sensor]
            unit = SENSOR_UNITS[Sensor(sensor)]
            parts.append(
                f"{sensor} mean {s['mean']:.1f} {unit} (min {s['min']:.1f}, max {s['max']:.1f})"
            )
    return ", ".join(parts) or "no data"
