"""SQLite storage of the cloud tier: the readings archive and the reports.

One connection, used by one thread at a time (the caller serialises access).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from common.schemas import CloudReport, Reading

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts     REAL NOT NULL,   -- dataset time (unix seconds)
    mote   INTEGER NOT NULL,
    floor  TEXT NOT NULL,
    room   TEXT NOT NULL,
    sensor TEXT NOT NULL,
    value  REAL             -- NULL = missing in the dataset
);
CREATE INDEX IF NOT EXISTS readings_ts ON readings (ts);

CREATE TABLE IF NOT EXISTS reports (
    job_id      TEXT PRIMARY KEY,
    date        TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  REAL NOT NULL,
    finished_at REAL NOT NULL,
    report_json TEXT NOT NULL
);
"""


def day_bounds(date: str) -> tuple[float, float]:
    """'2004-03-01' -> (start, end) unix seconds of that UTC day."""
    start = datetime.fromisoformat(date).replace(tzinfo=UTC)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


class Storage:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def add_readings(self, readings: list[Reading]) -> None:
        self.db.executemany(
            "INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?)",
            [(r.ts, r.mote, r.floor, r.room, r.sensor.value, r.value) for r in readings],
        )
        self.db.commit()

    def readings_of_day(self, date: str) -> list[tuple]:
        """All rows (ts, mote, floor, room, sensor, value) of one dataset day."""
        lo, hi = day_bounds(date)
        cur = self.db.execute(
            "SELECT ts, mote, floor, room, sensor, value FROM readings "
            "WHERE ts >= ? AND ts < ? ORDER BY ts",
            (lo, hi),
        )
        return cur.fetchall()

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]

    def save_report(self, report: CloudReport) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO reports VALUES (?, ?, ?, ?, ?, ?)",
            (report.job_id, report.date, report.status.value, report.created_at,
             report.finished_at, report.model_dump_json()),
        )  # fmt: skip
        self.db.commit()

    def reports(self) -> list[dict]:
        rows = self.db.execute("SELECT report_json FROM reports ORDER BY finished_at DESC")
        return [json.loads(r[0]) for r in rows]
