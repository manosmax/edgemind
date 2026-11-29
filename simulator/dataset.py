"""Reading the Intel Berkeley Lab dataset and the mote -> room layout.

Raw format (data/data.txt.gz), one reading per line, whitespace separated:
    date time epoch moteid temperature humidity light voltage
    2004-02-28 01:03:16.33393 11 1 19.3024 38.4629 45.08 2.68742

The raw file is not sorted by time, and some lines are incomplete. `prepare()`
keeps a date window, drops unreadable lines, sorts by time and writes a small CSV
that the simulator can stream:
    ts,mote,temperature,humidity,light,voltage      (empty field = missing value)
"""

from __future__ import annotations

import argparse
import csv
import gzip
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from common.config import REPO_ROOT, load_yaml
from common.logging_setup import kv, setup_logging
from common.schemas import Sensor

log = logging.getLogger("prepare")

SENSORS = [Sensor.TEMPERATURE, Sensor.HUMIDITY, Sensor.LIGHT, Sensor.VOLTAGE]
CSV_HEADER = ["ts", "mote"] + [s.value for s in SENSORS]
NUM_MOTES = 54


@dataclass
class Row:
    """One line of the prepared CSV: all sensor values of one mote at one time."""

    ts: float  # unix seconds (dataset time, treated as UTC)
    mote: int
    values: dict[Sensor, float | None]


@dataclass
class Place:
    floor: str
    room: str


def parse_raw_line(line: str) -> Row | None:
    """Parse one raw line; return None for lines we cannot interpret safely.

    A line with 7 fields lacks only the voltage, which is kept as missing.
    Shorter lines are ambiguous (whitespace-separated, so we cannot tell which
    value is missing) and are dropped.
    """
    parts = line.split()
    if len(parts) not in (7, 8):
        return None
    try:
        when = datetime.fromisoformat(f"{parts[0]} {parts[1]}").replace(tzinfo=UTC)
        mote = int(parts[3])
        values = [float(p) for p in parts[4:]]
    except ValueError:
        return None
    if not 1 <= mote <= NUM_MOTES:
        return None
    values += [None] * (len(SENSORS) - len(values))
    return Row(ts=when.timestamp(), mote=mote, values=dict(zip(SENSORS, values, strict=True)))


def prepare(raw_path: Path, out_path: Path, first_day: str, last_day: str) -> int:
    """Filter the raw dataset to [first_day, last_day], sort by time, write CSV."""
    lo = datetime.fromisoformat(first_day).replace(tzinfo=UTC).timestamp()
    hi = datetime.fromisoformat(last_day).replace(tzinfo=UTC).timestamp() + 86400
    rows: list[Row] = []
    dropped = 0
    opener = gzip.open if raw_path.suffix == ".gz" else open
    with opener(raw_path, "rt", encoding="ascii", errors="replace") as f:
        for line in f:
            row = parse_raw_line(line)
            if row is None:
                dropped += 1
            elif lo <= row.ts < hi:
                rows.append(row)
    rows.sort(key=lambda r: (r.ts, r.mote))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="ascii") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for r in rows:
            vals = ["" if r.values[s] is None else f"{r.values[s]:.4f}" for s in SENSORS]
            w.writerow([f"{r.ts:.3f}", r.mote, *vals])
    log.info(kv("prepared", rows=len(rows), dropped=dropped, out=out_path))
    return len(rows)


def iter_rows(csv_path: Path) -> Iterator[Row]:
    """Stream rows from a prepared CSV (sorted by time)."""
    with csv_path.open(newline="", encoding="ascii") as f:
        reader = csv.DictReader(f)
        for rec in reader:
            values = {s: (float(rec[s.value]) if rec[s.value] else None) for s in SENSORS}
            yield Row(ts=float(rec["ts"]), mote=int(rec["mote"]), values=values)


def load_layout(path: str | Path = "config/rooms.yaml") -> dict[int, Place]:
    """Map mote id -> (floor, room) from config/rooms.yaml."""
    layout: dict[int, Place] = {}
    for floor in load_yaml(path)["floors"]:
        for room in floor["rooms"]:
            for mote in room["motes"]:
                layout[int(mote)] = Place(floor=str(floor["id"]), room=room["id"])
    return layout


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="Prepare data/readings.csv from the raw dataset")
    p.add_argument("--raw", type=Path, default=REPO_ROOT / "data" / "data.txt.gz")
    p.add_argument("--out", type=Path, default=REPO_ROOT / "data" / "readings.csv")
    p.add_argument("--first-day", default="2004-02-28")
    p.add_argument("--last-day", default="2004-03-05")
    args = p.parse_args()
    prepare(args.raw, args.out, args.first_day, args.last_day)


if __name__ == "__main__":
    main()
