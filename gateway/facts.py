"""Facts computed by the gateway and put into LLM prompts.

Small edge models are good at phrasing but bad at reasoning over raw numbers
(e.g. noticing that 122 C cannot be a real room temperature, or finding the
warmest room in a list). So deterministic code finds the facts and the model
only has to explain them in plain words.
"""

from __future__ import annotations

from statistics import median

from common.schemas import SENSOR_UNITS, Alarm
from preprocess.windows import LIMITS

LOW_BATTERY_V = 2.4
JUMP = {"temperature": 5.0, "humidity": 10.0, "light": 300.0, "voltage": 0.3}


def alarm_facts(alarm: Alarm, recent: list[float | None], voltage: float | None) -> str:
    sensor = alarm.sensor.value
    unit = SENSOR_UNITS[alarm.sensor]
    facts = []
    lo, hi = LIMITS[sensor]
    implausible = not lo <= alarm.value <= hi
    if implausible:
        facts.append(f"the value is outside the physically possible range ({lo:g} to {hi:g} "
                     f"{unit}), so it is almost certainly a sensor fault")  # fmt: skip
    if voltage is None:
        facts.append("the battery voltage of the mote is unknown")
    elif voltage < LOW_BATTERY_V:
        facts.append(f"the mote's battery is low ({voltage:.2f} V; normal is about 2.6-2.8 V), "
                     "and low batteries make these sensors report wrong values")  # fmt: skip
    else:
        facts.append(f"the mote's battery is fine ({voltage:.2f} V)")
    before = [v for v in recent[:-1] if v is not None]
    if before:
        typical = median(before)
        if abs(alarm.value - typical) > JUMP[sensor]:
            facts.append(f"the value jumped suddenly from about {typical:.1f} {unit}")
        else:
            facts.append(
                f"the value changed gradually (previous readings about {typical:.1f} {unit})"
            )
    if not implausible and (voltage is None or voltage >= LOW_BATTERY_V):
        facts.append("so this is probably a real change in the room")
    return "; ".join(facts) + "."
