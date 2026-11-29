"""Mock LLM: no model, plausible canned answers after a random delay.

Used on the laptop so the whole system (queueing, overload, rejections) behaves
realistically without real hardware. The delay is drawn from a configurable
distribution and scaled per task (alarms are short answers, reports long) and per
worker (`speed`: 2.0 = this worker is twice as slow, e.g. a Pi CPU vs a Jetson).

Config (llm.mock in config/workers/*.yaml):
    distribution: lognormal | uniform | fixed
    median_s: 2.0      # lognormal: median delay;  fixed: the delay
    sigma: 0.35        # lognormal: spread
    min_s / max_s      # uniform: range
    speed: 1.0
    task_scale: {alarm_explanation: 0.6, ...}
"""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Callable

from preprocess.fill import linear_fill
from worker.prompting import Prompt

DEFAULT_TASK_SCALE = {
    "alarm_explanation": 0.6,
    "operator_question": 0.8,
    "room_summary": 1.0,
    "gap_fill": 1.2,
    "json_export": 1.0,
    "floor_summary": 1.5,
    "building_report": 2.0,
}


class MockLLM:
    def __init__(
        self,
        distribution: str = "lognormal",
        median_s: float = 2.0,
        sigma: float = 0.35,
        min_s: float = 0.5,
        max_s: float = 3.0,
        speed: float = 1.0,
        task_scale: dict[str, float] | None = None,
        seed: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.distribution = distribution
        self.median_s, self.sigma = median_s, sigma
        self.min_s, self.max_s = min_s, max_s
        self.speed = speed
        self.task_scale = {**DEFAULT_TASK_SCALE, **(task_scale or {})}
        self.rng = random.Random(seed)
        self.sleep = sleep
        self.name = f"mock(x{speed:g})"

    @classmethod
    def from_config(cls, cfg: dict) -> MockLLM:
        keys = (
            "distribution",
            "median_s",
            "sigma",
            "min_s",
            "max_s",
            "speed",
            "task_scale",
            "seed",
        )
        return cls(**{k: cfg[k] for k in keys if k in cfg})

    def delay_for(self, task: str) -> float:
        if self.distribution == "fixed":
            base = self.median_s
        elif self.distribution == "uniform":
            base = self.rng.uniform(self.min_s, self.max_s)
        else:  # lognormal: always positive, with a long tail like real inference times
            base = self.rng.lognormvariate(math.log(self.median_s), self.sigma)
        return base * self.task_scale.get(task, 1.0) * self.speed

    def complete(self, prompt: Prompt) -> str:
        self.sleep(self.delay_for(prompt.task))
        answer = CANNED.get(prompt.task, _generic)
        return answer(_Ctx(prompt.context))


class _Ctx(dict):
    """Context dict that returns 'n/a' for missing keys (like the prompt templates)."""

    def __missing__(self, key):
        return "n/a"


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _alarm(c: _Ctx) -> str:
    value, sensor, unit = _num(c["value"]), c["sensor"], c["unit"]
    implausible = (sensor == "temperature" and not -10 < value < 60) or (
        sensor == "humidity" and not 0 <= value <= 100
    )
    low_battery = _num(c["voltage"], 2.7) < 2.4 or sensor == "voltage"
    head = (
        f"{sensor.capitalize()} in room {c['room']} is {value:.1f} {unit}, "
        f"{c['direction']} the {c['threshold']} {unit} limit."
    )
    if implausible or low_battery:
        return (
            f"{head} The value looks like a sensor fault (battery {c['voltage']} V); "
            f"check mote {c['mote']} and replace its battery."
        )
    return (
        f"{head} This looks like a real change in the room; "
        f"check ventilation and occupancy of {c['room_name']}."
    )


def _question(c: _Ctx) -> str:
    # The state is one line per room: "1-A Reception: temperature 21.3 C, ...".
    lines = [line for line in str(c["state"]).splitlines() if ":" in line]
    if not lines:
        return "There is no sensor data yet, so I cannot answer."
    question = str(c["question"]).lower()
    asked = [line for line in lines if line.split()[0].lower() in question]
    if asked:
        return "Latest readings for " + "; ".join(asked) + "."
    return f"Latest readings: {lines[0]}. All {len(lines)} rooms are reporting data."


def _summary(c: _Ctx) -> str:
    anomalies = c["anomalies"]
    if anomalies in ("none", "n/a", ""):
        tail = "No anomalies were flagged."
    else:
        tail = f"Flagged: {anomalies}."
    return (
        f"Room {c['room']} ({c['room_name']}) over the last {c['window_min']} minutes: "
        f"{c['stats']}. {tail}"
    )


def _gap_fill(c: _Ctx) -> str:
    series = c["series"] if isinstance(c["series"], list) else []
    return json.dumps(linear_fill(series))


def _export(c: _Ctx) -> str:
    anomalies = _num(c["anomaly_count"])
    return json.dumps(
        {
            "room": c["room"],
            "period": c["period"],
            "temperature_avg": _num(c["temperature_mean"]),
            "humidity_avg": _num(c["humidity_mean"]),
            "light_avg": _num(c["light_mean"]),
            "status": "check" if anomalies else "ok",
            "note": f"{int(anomalies)} anomalies in this period.",
        }
    )


def _floor(c: _Ctx) -> str:
    return (
        f"Floor {c['floor']} ({c['floor_name']}) on {c['date']}: {c['stats']}. "
        f"Rooms needing attention: {c['attention']}."
    )


def _report(c: _Ctx) -> str:
    if c["attention"] in ("none", "n/a", ""):
        advice = "No room needs attention; keep the current HVAC schedule."
    else:
        advice = f"Check rooms {c['attention']} first, starting with motes that report faults."
    return f"Daily report for {c['date']}: building averages {c['stats']}. {advice}"


def _generic(c: _Ctx) -> str:
    return "OK."


CANNED: dict[str, Callable[[_Ctx], str]] = {
    "alarm_explanation": _alarm,
    "operator_question": _question,
    "room_summary": _summary,
    "gap_fill": _gap_fill,
    "json_export": _export,
    "floor_summary": _floor,
    "building_report": _report,
}
