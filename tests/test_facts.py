from common.building import load_building
from common.schemas import Alarm, Reading, Sensor
from gateway.facts import alarm_facts
from gateway.telemetry import TelemetryStore


def alarm(value, sensor=Sensor.TEMPERATURE):
    return Alarm(mote=15, floor="1", room="1-A", sensor=sensor, value=value,
                 threshold=30, direction="above", ts=0)  # fmt: skip


def test_broken_mote_is_reported_as_sensor_fault():
    facts = alarm_facts(alarm(122.15), [19.8, 19.9, 20.1, 122.15], voltage=2.03)
    assert "sensor fault" in facts and "battery is low" in facts and "jumped" in facts
    assert "real change" not in facts


def test_plausible_gradual_rise_is_a_real_change():
    facts = alarm_facts(alarm(30.4), [28.9, 29.3, 29.8, 30.4], voltage=2.65)
    assert "real change" in facts and "gradually" in facts and "fault" not in facts


def test_state_text_lists_the_warmest_room_first():
    store = TelemetryStore(load_building())
    for mote, temp in [(13, 21.0), (2, 24.8), (49, 19.2), (49, 122.0)]:  # 122 C is ignored
        store.add(Reading(mote=mote, floor="x", room="x", sensor=Sensor.TEMPERATURE,
                          value=temp, ts=1.0))  # fmt: skip
    text = store.state_text()
    assert text.splitlines()[0].startswith("Warmest room: 2-B Kitchen (24.8 C)")
    assert "Coolest room: 1-A Reception (21.0 C)" in text  # 3-A only had an impossible value
