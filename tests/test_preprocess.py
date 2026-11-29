from concurrent.futures import ThreadPoolExecutor

from preprocess.__main__ import build_windows
from preprocess.windows import PERIOD_S, hampel_outliers, process_room, process_rooms, resample


def test_hampel_finds_a_single_spike_only():
    values = [20.0 + 0.01 * i for i in range(30)]
    values[15] = 35.0
    assert hampel_outliers(values) == [15]


def test_resample_puts_missing_slots_as_none():
    end = 1000.0
    series = [(end - 3 * PERIOD_S + 1, 1.0), (end - PERIOD_S + 1, 3.0)]  # middle slot missing
    assert resample(series, end, 3) == [1.0, None, 3.0]


def test_process_room_stats_faults_and_gaps():
    windows, end_ts = build_windows(1)
    room = next(iter(windows))
    window = windows[room]
    mote = next(iter(window))
    window[mote]["temperature"].append((end_ts, 122.15))  # a dying mote
    res = process_room(room, window, 90, end_ts)
    t = res["stats"]["temperature"]
    assert 10 < t["min"] <= t["mean"] <= t["max"] < 40  # 122 was removed by cleaning
    assert any("sensor_fault" in a for a in res["anomalies"])
    assert res["expected"] >= res["missing"] >= 0


def test_process_rooms_returns_every_room():
    windows, end_ts = build_windows(1)
    with ThreadPoolExecutor(2) as pool:  # same interface as the process pool
        out = process_rooms(pool, windows, 90, end_ts)
    assert set(out) == set(windows) and len(out) == 9
