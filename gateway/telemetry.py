"""Recent sensor readings kept in memory by the gateway (from telemetry/#).

Used to give the LLM some context: the last readings of the mote that raised an
alarm, the current state of every room for operator questions, and the windows
that preprocessing turns into room summaries.
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from statistics import fmean

from common.building import Building
from common.schemas import SENSOR_UNITS, Reading, Sensor

Series = list[tuple[float, float | None]]  # [(dataset ts, value or None)]


class TelemetryStore:
    def __init__(self, building: Building, maxlen: int = 240):
        # 240 readings x ~31 s = about 2 hours of dataset time per mote and sensor.
        self.building = building
        self._data: dict[tuple[int, Sensor], deque] = defaultdict(lambda: deque(maxlen=maxlen))
        self._lock = threading.Lock()
        self.latest_ts = 0.0  # newest dataset time seen
        self.count = 0

    def add(self, r: Reading) -> None:
        with self._lock:
            self._data[(r.mote, r.sensor)].append((r.ts, r.value))
            self.latest_ts = max(self.latest_ts, r.ts)
            self.count += 1

    def recent(self, mote: int, sensor: Sensor, n: int = 6) -> list[float | None]:
        with self._lock:
            return [v for _, v in list(self._data.get((mote, sensor), ()))[-n:]]

    def latest(self, mote: int, sensor: Sensor) -> float | None:
        values = [v for v in self.recent(mote, sensor, 5) if v is not None]
        return values[-1] if values else None

    def room_window(self, room_id: str, minutes: float) -> dict[int, dict[str, Series]]:
        """Copy of the last `minutes` of dataset time for every mote of a room."""
        since = self.latest_ts - minutes * 60
        room = self.building.rooms[room_id]
        out: dict[int, dict[str, Series]] = {}
        with self._lock:
            for mote in room.motes:
                out[mote] = {
                    s.value: [(ts, v) for ts, v in self._data.get((mote, s), ()) if ts >= since]
                    for s in Sensor
                }
        return out

    def room_now(self, room_id: str) -> dict[Sensor, float]:
        """Mean over the room's motes of each mote's latest plausible value."""
        room = self.building.rooms[room_id]
        result = {}
        for sensor in (Sensor.TEMPERATURE, Sensor.HUMIDITY, Sensor.LIGHT):
            values = [self.latest(m, sensor) for m in room.motes]
            values = [v for v in values if v is not None and _plausible(sensor, v)]
            if values:
                result[sensor] = fmean(values)
        return result

    def state_text(self, room_id: str | None = None) -> str:
        """One line per room, e.g. '1-A Reception: temperature 21.3 C, humidity 38.0 %'."""
        lines = []
        for room in self.building.rooms.values():
            if room_id and room.id != room_id:
                continue
            now = self.room_now(room.id)
            if not now:
                continue
            parts = [f"{s.value} {v:.1f} {SENSOR_UNITS[s]}" for s, v in now.items()]
            lines.append(f"{room.id} {room.name}: " + ", ".join(parts))
        return "\n".join(lines)


def _plausible(sensor: Sensor, value: float) -> bool:
    """Drop physically impossible values (broken motes report e.g. 122 C)."""
    limits = {
        Sensor.TEMPERATURE: (-10, 60),
        Sensor.HUMIDITY: (0, 100),
        Sensor.LIGHT: (0, 100000),
        Sensor.VOLTAGE: (1.5, 3.5),
    }
    lo, hi = limits[sensor]
    return lo <= value <= hi
