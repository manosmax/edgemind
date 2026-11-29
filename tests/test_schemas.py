from common.schemas import (
    PRIORITY_ORDER,
    SCHEMA_VERSION,
    TASK_PRIORITY,
    Job,
    Priority,
    Result,
    ResultStatus,
    Task,
    WorkerStatus,
)


def test_job_roundtrip_keeps_fields_and_version():
    job = Job(task=Task.ROOM_SUMMARY, priority=Priority.MEDIUM, context={"room": "1-A"})
    back = Job.from_json(job.to_json())
    assert back == job
    assert back.v == SCHEMA_VERSION
    assert len(back.job_id) == 8


def test_unknown_fields_are_ignored():
    raw = b'{"v": 2, "worker_id": "w1", "state": "online", "new_field": 42}'
    status = WorkerStatus.from_json(raw)
    assert status.worker_id == "w1" and status.v == 2


def test_every_task_has_a_priority_and_order_is_strict():
    assert set(TASK_PRIORITY) == set(Task)
    assert PRIORITY_ORDER == (Priority.HIGH, Priority.MEDIUM, Priority.LOW)
    assert TASK_PRIORITY[Task.ALARM_EXPLANATION] is Priority.HIGH
    assert TASK_PRIORITY[Task.GAP_FILL] is Priority.LOW


def test_result_serialises_enums_as_strings():
    r = Result(
        job_id="abc",
        status=ResultStatus.REJECTED,
        task=Task.GAP_FILL,
        priority=Priority.LOW,
        created_at=1.0,
        reason="queue full",
    )
    assert b'"status":"rejected"' in r.to_json()
