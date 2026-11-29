from pathlib import Path

from common.building import Place
from common.config import load_yaml
from common.schemas import Alarm, Reading, Sensor
from simulator.alarms import AlarmDetector, AlarmRule
from simulator.dataset import Row, iter_rows, load_layout, parse_raw_line, prepare
from simulator.replay import Replayer

DATA = Path(__file__).parent / "data"


def test_parse_raw_line_full_partial_and_bad():
    row = parse_raw_line("2004-02-28 01:03:16.33393 11 1 19.3024 38.4629 45.08 2.68742")
    assert row.mote == 1 and row.values[Sensor.TEMPERATURE] == 19.3024
    partial = parse_raw_line("2004-02-28 01:03:16.33393 11 1 19.3 38.4 45.08")
    assert partial.values[Sensor.VOLTAGE] is None  # 7 fields: voltage missing
    assert parse_raw_line("2004-02-28 02:21:16.59372 167 5    2.69964") is None  # ambiguous
    assert parse_raw_line("2004-02-28 01:03:16 11 99 1 2 3 4") is None  # unknown mote


def test_prepare_sorts_and_drops_bad_lines(tmp_path):
    out = tmp_path / "readings.csv"
    n = prepare(DATA / "sample_raw.txt", out, "2004-02-28", "2004-04-30")
    rows = list(iter_rows(out))
    assert len(rows) == n and n > 300
    assert [r.ts for r in rows] == sorted(r.ts for r in rows)


def test_layout_has_54_motes_in_9_rooms_on_3_floors():
    layout = load_layout()
    assert sorted(layout) == list(range(1, 55))
    assert len({p.room for p in layout.values()}) == 9
    assert {p.floor for p in layout.values()} == {"1", "2", "3"}


def make_row(ts, temp):
    return Row(ts=ts, mote=7, values={Sensor.TEMPERATURE: temp})


def test_alarm_hysteresis_and_cooldown():
    det = AlarmDetector([AlarmRule(Sensor.TEMPERATURE, "above", 30, clear_margin=1)], 600)
    place = Place("2", "2-A")
    fired = [len(det.check(make_row(t, v), place)) for t, v in [
        (0, 29), (31, 31),      # crosses -> 1 alarm
        (62, 32), (93, 29.5),   # still above / not cleared (needs < 29) -> silent
        (124, 31),              # never cleared -> silent
        (155, 28), (186, 31),   # cleared, crosses again but within cooldown -> silent
        (900, 28), (1000, 31),  # cleared, crosses after cooldown -> 1 alarm
    ]]  # fmt: skip
    assert fired == [0, 1, 0, 0, 0, 0, 0, 0, 1]


def test_missing_value_never_alarms():
    det = AlarmDetector([AlarmRule(Sensor.TEMPERATURE, "above", 30)])
    assert det.check(make_row(0, None), Place("1", "1-A")) == []


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_replay_publishes_readings_and_alarms_on_schedule():
    clock = FakeClock()
    sent = []
    det = AlarmDetector([AlarmRule(Sensor.TEMPERATURE, "above", 30)])
    rep = Replayer(
        lambda topic, msg, qos: sent.append((clock.t, topic, msg, qos)),
        {7: Place("2", "2-A")}, det, speedup=10, clock=clock, sleep=clock.sleep,
    )  # fmt: skip
    rep.run([make_row(1000, 20), make_row(1031, 35), make_row(1062, 20)])
    readings = [s for s in sent if isinstance(s[2], Reading)]
    alarms = [s for s in sent if isinstance(s[2], Alarm)]
    assert [round(s[0], 1) for s in readings] == [0.0, 3.1, 6.2]  # 31 s / 10x
    assert readings[0][1] == "telemetry/2/2-A/temperature" and readings[0][3] == 0
    assert len(alarms) == 1 and alarms[0][1] == "alarms/2-A" and alarms[0][3] == 1


def test_sample_dataset_contains_alarms():
    det = AlarmDetector.from_config(load_yaml("config/simulator.yaml")["alarms"])
    layout = load_layout()
    n = sum(len(det.check(r, layout[r.mote])) for r in iter_rows(DATA / "sample_readings.csv"))
    assert n > 0
