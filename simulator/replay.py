"""Replay prepared dataset rows in (accelerated) real time.

Rows are timestamped in dataset time. With speedup S, a gap of 31 s between two
dataset readings becomes 31/S seconds of real time. For every row we publish one
Reading per sensor (QoS 0, it is fine to lose a reading) and every Alarm the
detector raises (QoS 1, an alarm must arrive).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from common import topics
from common.building import Place
from common.logging_setup import kv
from common.schemas import Message, Reading
from simulator.alarms import AlarmDetector
from simulator.dataset import Row

log = logging.getLogger("simulator")

Publish = Callable[[str, Message, int], None]  # publish(topic, message, qos)


def fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M")


class Replayer:
    def __init__(
        self,
        publish: Publish,
        layout: dict[int, Place],
        detector: AlarmDetector,
        speedup: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        progress_every_s: float = 10.0,
    ):
        self.publish = publish
        self.layout = layout
        self.detector = detector
        self.speedup = speedup
        self.clock = clock
        self.sleep = sleep
        self.progress_every_s = progress_every_s
        self.rows = self.messages = self.alarms = 0

    def run(self, rows: Iterable[Row], start_ts: float | None = None) -> None:
        wall0 = data0 = None
        last_progress = self.clock()
        for row in rows:
            if start_ts is not None and row.ts < start_ts:
                continue
            place = self.layout.get(row.mote)
            if place is None:
                continue  # mote not in the building layout
            if wall0 is None:
                wall0, data0 = self.clock(), row.ts
                log.info(kv("replay_start", data_time=fmt_ts(row.ts), speedup=self.speedup))
            # Wait until this row is due in (accelerated) real time.
            due = wall0 + (row.ts - data0) / self.speedup
            delay = due - self.clock()
            if delay > 0:
                self.sleep(delay)
            self._emit(row, place)
            now = self.clock()
            if now - last_progress >= self.progress_every_s:
                rate = self.messages / max(now - wall0, 1e-9)
                log.info(
                    kv(
                        "replay",
                        data_time=fmt_ts(row.ts),
                        rows=self.rows,
                        msgs=self.messages,
                        rate=f"{rate:.0f}/s",
                        alarms=self.alarms,
                    )
                )
                last_progress = now

    def _emit(self, row: Row, place: Place) -> None:
        self.rows += 1
        for sensor, value in row.values.items():
            reading = Reading(
                mote=row.mote, floor=place.floor, room=place.room,
                sensor=sensor, value=value, ts=row.ts,
            )  # fmt: skip
            self.publish(topics.telemetry(place.floor, place.room, sensor.value), reading, 0)
            self.messages += 1
        for alarm in self.detector.check(row, place):
            self.alarms += 1
            log.info(
                kv(
                    "ALARM",
                    id=alarm.alarm_id,
                    room=alarm.room,
                    mote=alarm.mote,
                    sensor=alarm.sensor.value,
                    value=round(alarm.value, 2),
                    rule=f"{alarm.direction}:{alarm.threshold:g}",
                    data_time=fmt_ts(alarm.ts),
                )
            )
            self.publish(topics.alarm(alarm.room), alarm, 1)
