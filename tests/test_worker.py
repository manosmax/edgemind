import json

from common import topics
from common.schemas import Job, Priority, Result, ResultStatus, Task, WorkerStatus
from preprocess.fill import linear_fill
from worker.mock_llm import MockLLM
from worker.postprocess import postprocess
from worker.prompting import build_prompt
from worker.worker import Worker


class FakeNode:
    """Records what the worker does on MQTT, in order."""

    def __init__(self):
        self.calls = []
        self.handlers = {}

    def add_handler(self, topic_filter, handler):
        self.handlers[topic_filter] = handler

    def subscribe(self, topic_filter, qos=1):
        self.calls.append(("sub", topic_filter))

    def unsubscribe(self, topic_filter):
        self.calls.append(("unsub", topic_filter))

    def publish(self, topic, msg, qos=0, retain=False):
        self.calls.append(("pub", topic, msg))

    def published(self, cls):
        return [c[2] for c in self.calls if c[0] == "pub" and isinstance(c[2], cls)]


class BrokenLLM:
    name = "broken"

    def complete(self, prompt):
        raise RuntimeError("model crashed")


def make_worker(llm=None, slots=1):
    node = FakeNode()
    llm = llm or MockLLM(distribution="fixed", median_s=0.0, sleep=lambda s: None)
    w = Worker("w1", node, llm, slots=slots)
    with w._lock:
        w._update_membership()  # join the group, as start() does
    return w, node


def alarm_job():
    ctx = {
        "room": "2-A",
        "room_name": "Meeting rooms",
        "sensor": "temperature",
        "value": 31.2,
        "unit": "C",
        "direction": "above",
        "threshold": 30,
        "voltage": 2.6,
    }
    return Job(task=Task.ALARM_EXPLANATION, priority=Priority.HIGH, context=ctx,
               meta={"alarm_id": "al1"})  # fmt: skip


def test_worker_accepts_leaves_group_when_full_and_rejoins_before_result():
    w, node = make_worker(slots=1)
    job = alarm_job()
    w._on_job("jobs/high", job.to_json())
    w.run_job(w._jobs.get_nowait())
    kinds = []
    for c in node.calls:
        if c[0] == "pub" and isinstance(c[2], Result):
            kinds.append(("pub", c[2].status))
        elif c[0] in ("sub", "unsub"):
            kinds.append((c[0], c[1]))
    assert kinds == [
        ("sub", topics.JOBS_SHARED),          # joined at start
        ("pub", ResultStatus.ACCEPTED),       # tells the gateway who holds the job
        ("unsub", topics.JOBS_SHARED),        # slot full -> leave the group
        ("sub", topics.JOBS_SHARED),          # re-join BEFORE the result
        ("pub", ResultStatus.DONE),
    ]  # fmt: skip
    done = node.published(Result)[-1]
    assert done.job_id == job.job_id and done.meta["alarm_id"] == "al1"
    assert "2-A" in done.output and done.worker_id == "w1"


def test_worker_with_two_slots_stays_in_group_after_one_job():
    w, node = make_worker(slots=2)
    w._on_job("jobs/low", alarm_job().to_json())
    assert ("unsub", topics.JOBS_SHARED) not in node.calls


def test_llm_failure_becomes_failed_result():
    w, node = make_worker(llm=BrokenLLM())
    result = w.run_job(alarm_job())
    assert result.status == ResultStatus.FAILED and "crashed" in result.reason


def test_last_will_is_offline_status():
    topic, payload = Worker.last_will("jetson")
    assert topic == "workers/jetson/status"
    assert WorkerStatus.from_json(payload).state == "offline"


def test_mock_delay_scales_with_task_and_speed():
    slept = []
    llm = MockLLM(distribution="fixed", median_s=2.0, speed=2.0, sleep=slept.append)
    llm.complete(build_prompt(alarm_job()))
    assert slept == [2.0 * 0.6 * 2.0]  # median * alarm scale * speed
    lognormal = MockLLM(median_s=2.0, sigma=0.3, seed=1)
    delays = sorted(lognormal.delay_for("room_summary") for _ in range(1001))
    assert 1.8 < delays[500] < 2.2  # median close to median_s


def test_prompt_missing_values_become_na():
    job = Job(task=Task.ROOM_SUMMARY, priority=Priority.MEDIUM, context={"room": "1-A"})
    prompt = build_prompt(job)
    assert "Room 1-A (n/a" in prompt.user and prompt.max_tokens > 0


def test_gap_fill_postprocess_accepts_valid_and_falls_back():
    job = Job(task=Task.GAP_FILL, priority=Priority.LOW, context={"series": [1.0, None, 3.0]})
    assert postprocess(job, "Sure: [1.0, 2.1, 3.0]") == ("[1.0, 2.1, 3.0]", "llm")
    assert postprocess(job, "I cannot do that")[1] == "fallback"
    # The model changed a known value -> not trusted
    out, method = postprocess(job, "[9.0, 2.0, 3.0]")
    assert method == "fallback" and json.loads(out) == [1.0, 2.0, 3.0]


def test_json_export_postprocess():
    job = Job(task=Task.JSON_EXPORT, priority=Priority.LOW, context={"room": "1-A"})
    good = ('Here: {"room": "1-A", "period": "p", "temperature_avg": 21, "humidity_avg": 40,'
            ' "light_avg": 100, "status": "ok", "note": "fine"}')  # fmt: skip
    assert postprocess(job, good)[1] == "llm"
    out, method = postprocess(job, "{not json")
    assert method == "fallback" and json.loads(out)["room"] == "1-A"


def test_linear_fill():
    assert linear_fill([None, 1.0, None, None, 4.0, None]) == [1.0, 1.0, 2.0, 3.0, 4.0, 4.0]
    assert linear_fill([None, None]) == [None, None]
