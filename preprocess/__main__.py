"""Benchmark: preprocessing sequentially vs. in a process pool.

    python -m preprocess --copies 8 --processes 4

Builds room windows from tests/data/sample_readings.csv (90 dataset minutes, all
9 rooms) and repeats them `copies` times, then times both variants.
"""

import argparse
import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from common.building import load_building
from common.logging_setup import setup_logging
from preprocess.windows import process_room, process_rooms
from simulator.dataset import iter_rows

SAMPLE = Path(__file__).resolve().parent.parent / "tests" / "data" / "sample_readings.csv"


def build_windows(copies: int) -> tuple[dict, float]:
    building = load_building()
    places = building.mote_places()
    windows: dict[str, dict] = {}
    end_ts = 0.0
    for row in iter_rows(SAMPLE):
        place = places[row.mote]
        mote_series = windows.setdefault(place.room, {}).setdefault(row.mote, {})
        for sensor, value in row.values.items():
            mote_series.setdefault(sensor.value, []).append((row.ts, value))
        end_ts = row.ts
    many = {f"{room}#{i}": w for room, w in windows.items() for i in range(copies)}
    return many, end_ts


def main() -> None:
    setup_logging("WARNING")  # no per-room log lines during the benchmark
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--copies", type=int, default=8)
    p.add_argument("--processes", type=int, default=os.cpu_count())
    args = p.parse_args()
    windows, end_ts = build_windows(args.copies)

    t0 = time.perf_counter()
    for room, window in windows.items():
        process_room(room, window, 90, end_ts)
    sequential = time.perf_counter() - t0

    ctx = multiprocessing.get_context("forkserver")
    with ProcessPoolExecutor(args.processes, mp_context=ctx, initializer=setup_logging,
                             initargs=("WARNING",)) as pool:  # fmt: skip
        process_rooms(pool, dict(list(windows.items())[: args.processes]), 90, end_ts)  # warm up
        t0 = time.perf_counter()
        process_rooms(pool, windows, 90, end_ts)
        parallel = time.perf_counter() - t0

    print(f"rooms={len(windows)} processes={args.processes}")
    print(
        f"sequential {sequential:.2f}s  pool {parallel:.2f}s  speed-up {sequential / parallel:.1f}x"
    )


if __name__ == "__main__":
    main()
