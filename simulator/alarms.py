"""Threshold alarm detection with hysteresis and a cooldown.

A rule like "temperature above 30" fires once when a mote's value crosses 30.
It stays silent until the value goes back below 30 - clear_margin (hysteresis),
so a value that hovers around the threshold does not cause a storm of alarms.
On top of that, the same (mote, sensor) fires at most once per `cooldown_s` of
dataset time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from common.building import Place
from common.schemas import Alarm, Sensor
from simulator.dataset import Row


@dataclass(frozen=True)
class AlarmRule:
    sensor: Sensor
    direction: Literal["above", "below"]
    threshold: float
    clear_margin: float = 0.0

    def crossed(self, value: float) -> bool:
        if self.direction == "above":
            return value > self.threshold
        return value < self.threshold

    def cleared(self, value: float) -> bool:
        if self.direction == "above":
            return value < self.threshold - self.clear_margin
        return value > self.threshold + self.clear_margin


@dataclass
class AlarmDetector:
    rules: list[AlarmRule]
    cooldown_s: float = 900.0
    _active: set[tuple[int, AlarmRule]] = field(default_factory=set)
    _last_fired: dict[tuple[int, AlarmRule], float] = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: dict) -> AlarmDetector:
        rules = [
            AlarmRule(
                sensor=Sensor(r["sensor"]),
                direction=r["direction"],
                threshold=float(r["threshold"]),
                clear_margin=float(r.get("clear_margin", 0.0)),
            )
            for r in cfg["rules"]
        ]
        return cls(rules=rules, cooldown_s=float(cfg.get("cooldown_s", 900)))

    def check(self, row: Row, place: Place) -> list[Alarm]:
        """Return the alarms raised by this reading (usually none)."""
        alarms = []
        for rule in self.rules:
            value = row.values.get(rule.sensor)
            if value is None:
                continue  # missing value: cannot cross anything
            key = (row.mote, rule)
            if key in self._active:
                if rule.cleared(value):
                    self._active.discard(key)
                continue
            if not rule.crossed(value):
                continue
            self._active.add(key)
            last = self._last_fired.get(key)
            if last is not None and row.ts - last < self.cooldown_s:
                continue  # crossed again too soon: stay quiet
            self._last_fired[key] = row.ts
            alarms.append(
                Alarm(
                    mote=row.mote,
                    floor=place.floor,
                    room=place.room,
                    sensor=rule.sensor,
                    value=value,
                    threshold=rule.threshold,
                    direction=rule.direction,
                    ts=row.ts,
                )
            )
        return alarms
