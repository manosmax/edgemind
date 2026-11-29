"""Message formats shared by every EdgeMind component.

Every MQTT payload is one of the pydantic models below, serialised as JSON.
Each message carries a version field `v`, so a component can detect a message
written by a newer/older version of the code. Unknown fields are ignored, so
adding an optional field does not break older readers.
"""

from __future__ import annotations

import time
import uuid
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


def new_id() -> str:
    """Short random id (8 hex chars): unique enough for a demo, easy to read in logs."""
    return uuid.uuid4().hex[:8]


class Priority(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# Strict priority order used by the scheduler: always try HIGH first.
PRIORITY_ORDER: tuple[Priority, ...] = (Priority.HIGH, Priority.MEDIUM, Priority.LOW)


class Task(StrEnum):
    ALARM_EXPLANATION = "alarm_explanation"
    OPERATOR_QUESTION = "operator_question"
    ROOM_SUMMARY = "room_summary"
    GAP_FILL = "gap_fill"
    JSON_EXPORT = "json_export"
    BUILDING_REPORT = "building_report"


# Which priority class each task belongs to (see README, "Request types").
TASK_PRIORITY: dict[Task, Priority] = {
    Task.ALARM_EXPLANATION: Priority.HIGH,
    Task.OPERATOR_QUESTION: Priority.HIGH,
    Task.ROOM_SUMMARY: Priority.MEDIUM,
    Task.GAP_FILL: Priority.LOW,
    Task.JSON_EXPORT: Priority.LOW,
    Task.BUILDING_REPORT: Priority.LOW,
}


class Sensor(StrEnum):
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    LIGHT = "light"
    VOLTAGE = "voltage"


SENSOR_UNITS: dict[Sensor, str] = {
    Sensor.TEMPERATURE: "C",
    Sensor.HUMIDITY: "%",
    Sensor.LIGHT: "lux",
    Sensor.VOLTAGE: "V",
}


class Message(BaseModel):
    """Base class: version field + JSON helpers."""

    model_config = ConfigDict(extra="ignore")

    v: int = SCHEMA_VERSION

    def to_json(self) -> bytes:
        return self.model_dump_json().encode()

    @classmethod
    def from_json(cls, data: bytes | str):
        return cls.model_validate_json(data)


class Reading(Message):
    """One sensor value. Topic: telemetry/{floor}/{room}/{sensor} (QoS 0)."""

    mote: int
    floor: str
    room: str
    sensor: Sensor
    value: float | None  # None = missing in the dataset
    ts: float  # dataset time (unix seconds, year 2004)


class Alarm(Message):
    """A threshold crossing detected by the simulator. Topic: alarms/{room} (QoS 1)."""

    alarm_id: str = Field(default_factory=new_id)
    mote: int
    floor: str
    room: str
    sensor: Sensor
    value: float
    threshold: float
    direction: Literal["above", "below"]
    ts: float  # dataset time of the reading
    raised_at: float = Field(default_factory=time.time)  # wall clock


class Job(Message):
    """A unit of work for an LLM worker. Topic: jobs/{priority} (QoS 1).

    `context` holds the task inputs (filled into the prompt template);
    `meta` holds small identifiers (room, alarm_id, ...) that the worker
    copies unchanged into the Result, so the receiver can match it.
    """

    job_id: str = Field(default_factory=new_id)
    task: Task
    priority: Priority
    created_at: float = Field(default_factory=time.time)
    attempt: int = 1  # incremented when a job is re-queued after a worker died
    context: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)


class ResultStatus(StrEnum):
    ACCEPTED = "accepted"  # a worker took the job (lets the gateway know who holds it)
    DONE = "done"
    FAILED = "failed"
    REJECTED = "rejected"  # refused by admission control or expired in the queue


class Result(Message):
    """Outcome of a job. Topic: results/{job_id} (QoS 1). job_id is the correlation id."""

    job_id: str
    status: ResultStatus
    task: Task
    priority: Priority
    worker_id: str | None = None
    output: str | None = None
    reason: str | None = None
    created_at: float  # copied from the job, used to measure end-to-end latency
    finished_at: float = Field(default_factory=time.time)
    meta: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def for_job(cls, job: Job, status: ResultStatus, **fields) -> Result:
        """Result for `job`, copying its id, task, class, creation time and meta."""
        meta = {**job.meta, **fields.pop("meta", {})}
        return cls(
            job_id=job.job_id,
            status=status,
            task=job.task,
            priority=job.priority,
            created_at=job.created_at,
            meta=meta,
            **fields,
        )


class WorkerStatus(Message):
    """Heartbeat. Topic: workers/{worker_id}/status (QoS 1, retained, Last Will = offline)."""

    worker_id: str
    state: Literal["online", "offline"]
    slots: int = 0  # how many jobs this worker runs at the same time
    busy: int = 0
    jobs_done: int = 0
    model: str = ""
    device: str = ""
    ts: float = Field(default_factory=time.time)


class GatewayStatus(Message):
    """Snapshot of the scheduler for the dashboard. Topic: gateway/status (retained)."""

    capacity: int
    queued: dict[str, int]
    inflight: dict[str, int]
    done: dict[str, int]
    rejected: dict[str, int]
    workers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)


class CloudReportJob(Message):
    """Building-wide report request. Topic: cloud/jobs/report (QoS 1, over the bridge)."""

    job_id: str = Field(default_factory=new_id)
    date: str  # dataset day to report on, YYYY-MM-DD
    created_at: float = Field(default_factory=time.time)


class CloudReport(Message):
    """Building-wide report. Topic: cloud/results/report/{date} (QoS 1, retained)."""

    job_id: str
    date: str
    status: ResultStatus
    summary: str | None = None
    floor_summaries: dict[str, str] = Field(default_factory=dict)
    floor_stats: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None
    created_at: float
    finished_at: float = Field(default_factory=time.time)


# ----- REST API bodies (gateway) -----


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    room: str | None = None  # optional: focus the answer on one room


class AskResponse(BaseModel):
    job_id: str
    answer: str
    worker_id: str | None
    latency_s: float
