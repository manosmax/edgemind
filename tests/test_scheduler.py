"""Scheduler glue: MQTT events in, jobs/results out (with a fake MQTT node)."""

from fastapi.testclient import TestClient

from common import topics
from common.building import load_building
from common.schemas import Alarm, Job, Priority, Result, ResultStatus, Sensor, Task, WorkerStatus
from gateway.admission import AdmissionController, ClassLimits
from gateway.api import create_app
from gateway.scheduler import Scheduler
from tests.fakes import FakeNode

H, M, L = Priority.HIGH, Priority.MEDIUM, Priority.LOW


def make(max_queued=5):
    node = FakeNode()
    limits = {p: ClassLimits(max_queued=max_queued) for p in (H, M, L)}
    sched = Scheduler(node, AdmissionController(limits), load_building())
    sched.start = lambda: None  # no background thread in tests
    for f, h in [
        (topics.ALARMS_ALL, sched._on_alarm),
        (topics.RESULTS_ALL, sched._on_result),
        (topics.WORKER_STATUS_ALL, sched._on_worker_status),
    ]:
        node.on(f, h)
    return sched, node


def online(node, worker_id, slots=1):
    status = WorkerStatus(worker_id=worker_id, state="online", slots=slots)
    node.deliver(topics.WORKER_STATUS_ALL, topics.worker_status(worker_id), status)


def alarm(room="2-A"):
    return Alarm(mote=7, floor="2", room=room, sensor=Sensor.TEMPERATURE, value=31.0,
                 threshold=30.0, direction="above", ts=0)  # fmt: skip


def test_alarm_becomes_high_job_published_on_jobs_high():
    sched, node = make()
    online(node, "w1")
    node.deliver(topics.ALARMS_ALL, "alarms/2-A", alarm())
    jobs = node.published(Job, prefix="jobs/")
    assert len(jobs) == 1 and jobs[0].priority == H and jobs[0].task == Task.ALARM_EXPLANATION
    assert jobs[0].context["room_name"] == "Meeting rooms"
    assert node.calls[-1][1] == "jobs/high"


def test_nothing_released_without_workers_then_released_when_one_joins():
    sched, node = make()
    node.deliver(topics.ALARMS_ALL, "alarms/2-A", alarm())
    assert node.published(Job) == []
    online(node, "w1")
    assert len(node.published(Job)) == 1


def test_result_frees_slot_and_next_job_is_released():
    sched, node = make()
    online(node, "w1")
    sched.submit(Job(task=Task.GAP_FILL, priority=L))
    sched.submit(Job(task=Task.ROOM_SUMMARY, priority=M))
    first = node.published(Job)
    assert len(first) == 1  # one slot
    done = Result.for_job(first[0], ResultStatus.DONE, worker_id="w1", output="ok")
    node.deliver(topics.RESULTS_ALL, topics.result(first[0].job_id), done)
    assert len(node.published(Job)) == 2


def test_full_queue_publishes_rejected_result():
    sched, node = make(max_queued=1)
    sched.submit(Job(task=Task.GAP_FILL, priority=L))
    decision = sched.submit(Job(task=Task.GAP_FILL, priority=L))
    assert not decision.admitted
    rejected = [r for r in node.published(Result) if r.status == ResultStatus.REJECTED]
    assert len(rejected) == 1 and rejected[0].reason == "queue_full"


def test_last_will_requeues_and_releases_to_other_worker():
    sched, node = make()
    online(node, "w1")
    sched.submit(Job(task=Task.ROOM_SUMMARY, priority=M))
    job = node.published(Job)[0]
    accepted = Result.for_job(job, ResultStatus.ACCEPTED, worker_id="w1")
    node.deliver(topics.RESULTS_ALL, topics.result(job.job_id), accepted)
    online(node, "w2")
    offline = WorkerStatus(worker_id="w1", state="offline")
    node.deliver(topics.WORKER_STATUS_ALL, topics.worker_status("w1"), offline)
    again = node.published(Job)[-1]
    assert again.job_id == job.job_id and again.attempt == 2


def test_rest_ask_answers_and_returns_429_when_full():
    sched, node = make(max_queued=1)
    online(node, "w1")
    client = TestClient(create_app(sched, ask_timeout_s=2))

    # A fake worker answers every released question immediately.
    original_publish = node.publish

    def publish(topic, msg, qos=0, retain=False):
        original_publish(topic, msg, qos, retain)
        if topic == "jobs/high" and msg.task == Task.OPERATOR_QUESTION:
            answer = Result.for_job(msg, ResultStatus.DONE, worker_id="w1", output="All fine.")
            sched._on_result(topics.result(msg.job_id), answer.to_json())

    node.publish = publish
    r = client.post("/ask", json={"question": "How warm is 1-A?"})
    assert r.status_code == 200 and r.json()["answer"] == "All fine."

    # Now fill the high queue: no worker slot free, one job already queued.
    node.publish = original_publish
    sched.submit(Job(task=Task.ALARM_EXPLANATION, priority=H))  # takes the slot
    sched.submit(Job(task=Task.ALARM_EXPLANATION, priority=H))  # waits in the queue
    r = client.post("/ask", json={"question": "Anything wrong?"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert r.json()["detail"] == "rejected: busy"


def test_rest_rejects_empty_question():
    sched, _ = make()
    client = TestClient(create_app(sched))
    assert client.post("/ask", json={"question": ""}).status_code == 422


def test_dashboard_and_building_are_served():
    sched, _ = make()
    client = TestClient(create_app(sched))
    assert "EdgeMind dashboard" in client.get("/").text
    rooms = client.get("/building").json()["rooms"]
    assert len(rooms) == 9 and rooms[0]["name"]
    assert client.get("/vendor/mqtt.min.js").status_code == 200


def test_api_requires_the_bearer_token():
    sched, _ = make()
    client = TestClient(create_app(sched, api_token="s3cret"))
    assert client.get("/status").status_code == 401
    assert client.get("/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/status", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200 and "capacity" in ok.json()
    assert client.post("/ask", json={"question": "hi"}).status_code == 401
    assert client.get("/healthz").status_code == 200  # no token needed
    assert client.get("/").status_code == 200  # the page itself loads without a token
