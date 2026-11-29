"""Unit tests for the admission controller (the core scheduling rules)."""

import pytest

from common.config import load_yaml
from common.schemas import Job, Priority, Task
from gateway.admission import AdmissionController, ClassLimits

H, M, L = Priority.HIGH, Priority.MEDIUM, Priority.LOW
TASK = {H: Task.ALARM_EXPLANATION, M: Task.ROOM_SUMMARY, L: Task.GAP_FILL}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def job(priority, name=None, created_at=0.0):
    j = Job(task=TASK[priority], priority=priority, created_at=created_at)
    if name:
        j.job_id = name
    return j


def make(limits=None, workers=None, **kw):
    clock = Clock()
    limits = limits or {
        H: ClassLimits(max_queued=10),
        M: ClassLimits(max_queued=10, keep_free=1),
        L: ClassLimits(max_queued=10, max_inflight=1, keep_free=1, max_wait_s=60),
    }
    adm = AdmissionController(limits, clock=clock, **kw)
    for worker_id, slots in ({"w1": 1} if workers is None else workers).items():
        adm.worker_seen(worker_id, slots)
    return adm, clock


def names(jobs):
    return [j.job_id for j in jobs]


# ----- priority order -----


def test_release_is_strict_priority_order():
    adm, _ = make(limits={p: ClassLimits(max_queued=10) for p in (H, M, L)}, workers={"w1": 1})
    for p, n in [(L, "l1"), (M, "m1"), (H, "h1"), (L, "l2"), (H, "h2")]:
        adm.submit(job(p, n))
    order = []
    while True:
        released = adm.release()
        if not released:
            break
        order += names(released)
        adm.on_finished(released[0].job_id)  # free the single slot again
    assert order == ["h1", "h2", "m1", "l1", "l2"]


def test_fifo_within_a_class():
    adm, _ = make(workers={"w1": 3})
    for n in ["h1", "h2", "h3"]:
        adm.submit(job(H, n))
    assert names(adm.release()) == ["h1", "h2", "h3"]


def test_alarms_go_ahead_of_questions_in_the_high_queue():
    adm, _ = make(workers={})
    for n, task in [("q1", Task.OPERATOR_QUESTION), ("q2", Task.OPERATOR_QUESTION),
                    ("a1", Task.ALARM_EXPLANATION), ("q3", Task.OPERATOR_QUESTION),
                    ("a2", Task.ALARM_EXPLANATION)]:  # fmt: skip
        j = job(H, n)
        j.task = task
        adm.submit(j)
    adm.worker_seen("w1", 5)
    assert names(adm.release()) == ["a1", "a2", "q1", "q2", "q3"]


def test_high_job_never_waits_behind_low_jobs():
    # Two slots. A burst of low jobs may take at most one (keep_free=1).
    adm, _ = make(workers={"w1": 1, "w2": 1})
    for i in range(5):
        adm.submit(job(L, f"l{i}"))
    assert names(adm.release()) == ["l0"]
    adm.submit(job(H, "alarm"))
    assert names(adm.release()) == ["alarm"]  # released at once, the 4 lows still wait
    assert adm.snapshot()["queued"]["low"] == 4


# ----- capacity and per-class limits -----


def test_release_only_while_inflight_below_capacity():
    adm, _ = make(workers={"w1": 2})
    for i in range(4):
        adm.submit(job(H, f"h{i}"))
    assert len(adm.release()) == 2
    assert adm.release() == []  # full
    adm.on_finished("h0")
    assert names(adm.release()) == ["h2"]


def test_no_workers_means_nothing_is_released():
    adm, _ = make(workers={})
    adm.submit(job(H))
    assert adm.capacity == 0 and adm.release() == []


def test_keep_free_reserves_slots_for_higher_classes():
    adm, _ = make(workers={"w1": 3})
    for i in range(5):
        adm.submit(job(M, f"m{i}"))
    assert len(adm.release()) == 2  # 3 slots, one kept free for high
    assert adm.free_slots() == 1


def test_max_inflight_per_class():
    adm, _ = make(workers={"w1": 5})
    for i in range(3):
        adm.submit(job(L, f"l{i}"))
    assert names(adm.release()) == ["l0"]  # low max_inflight = 1
    adm.on_finished("l0")
    assert names(adm.release()) == ["l1"]


def test_queue_limit_rejects_with_retry_after():
    adm, _ = make(limits={p: ClassLimits(max_queued=2) for p in (H, M, L)}, workers={})
    assert adm.submit(job(H)).admitted
    assert adm.submit(job(H)).admitted
    decision = adm.submit(job(H))
    assert not decision.admitted and decision.reason == "queue_full"
    assert decision.retry_after_s >= 1
    assert adm.snapshot()["rejected"]["high"] == 1
    assert adm.submit(job(L)).admitted  # other classes are not affected


def test_questions_use_only_part_of_the_high_queue():
    adm, _ = make(limits={p: ClassLimits(max_queued=4) for p in (H, M, L)}, workers={})
    assert adm.submit(job(H), queue_limit=2).admitted
    assert adm.submit(job(H), queue_limit=2).admitted
    assert not adm.submit(job(H), queue_limit=2).admitted  # questions: limit 2
    assert adm.submit(job(H)).admitted  # an alarm still gets in


# ----- max wait -----


def test_low_jobs_expire_after_max_wait_but_high_jobs_do_not():
    adm, clock = make(workers={})
    adm.submit(job(L, "old"))
    adm.submit(job(H, "alarm"))
    clock.advance(30)
    adm.submit(job(L, "young"))
    clock.advance(31)  # "old" waited 61 s > 60, "young" 31 s
    out = adm.tick()
    assert names(out.expired) == ["old"]
    assert adm.snapshot()["queued"] == {"high": 1, "medium": 0, "low": 1}
    assert adm.snapshot()["rejected"]["low"] == 1


# ----- worker failure -----


def test_jobs_of_offline_worker_are_requeued_at_front():
    adm, _ = make(workers={"w1": 1, "w2": 1}, limits={p: ClassLimits(10) for p in (H, M, L)})
    adm.submit(job(M, "m1", created_at=1))
    adm.submit(job(M, "m2", created_at=2))
    adm.release()
    adm.on_accepted("m1", "w1")
    adm.on_accepted("m2", "w2")
    adm.submit(job(M, "m3", created_at=3))  # waiting behind them
    requeued = adm.worker_offline("w1")  # Last Will of w1
    assert names(requeued) == ["m1"] and requeued[0].attempt == 2
    assert adm.capacity == 1
    assert "m2" in adm.inflight  # the other worker's job is untouched
    adm.on_finished("m2")
    assert names(adm.release()) == ["m1"]  # m1 goes before m3
    assert adm.snapshot()["requeued"]["medium"] == 1


def test_released_but_never_accepted_job_is_requeued():
    adm, clock = make(start_timeout_s=5)
    adm.submit(job(H, "h1"))
    adm.release()
    clock.advance(6)  # nobody accepted it (e.g. no worker was in the group)
    out = adm.tick()
    assert names(out.requeued) == ["h1"]
    assert adm.inflight == {}


def test_worker_without_heartbeat_is_dropped():
    adm, clock = make(workers={"w1": 1}, worker_timeout_s=15)
    adm.submit(job(H, "h1"))
    adm.release()
    adm.on_accepted("h1", "w1")
    clock.advance(16)
    out = adm.tick()
    assert out.workers_lost == ["w1"] and names(out.requeued) == ["h1"]
    assert adm.capacity == 0


# ----- results -----


def test_duplicate_result_is_ignored_and_late_result_wins():
    adm, _ = make(workers={"w1": 1, "w2": 1})
    adm.submit(job(H, "h1"))
    adm.release()
    adm.on_accepted("h1", "w1")
    adm.worker_offline("w1")  # w1 looked dead, h1 is queued again
    # ... but w1 was only slow and its result still arrives: first result wins
    assert adm.on_finished("h1").job_id == "h1"
    assert adm.snapshot()["queued"]["high"] == 0
    assert adm.on_finished("h1") is None  # a second result is a duplicate
    assert adm.snapshot()["done"]["high"] == 1


def test_from_config_file():
    adm = AdmissionController.from_config(load_yaml("config/admission.yaml"))
    assert adm.limits[Priority.LOW].max_wait_s == 60
    assert adm.limits[Priority.HIGH].max_inflight is None


@pytest.mark.parametrize("slots", [1, 2, 3, 6])
def test_inflight_never_exceeds_capacity(slots):
    adm, _ = make(workers={"w1": slots})
    for i in range(20):
        adm.submit(job([H, M, L][i % 3]))
    adm.release()
    assert len(adm.inflight) <= slots
