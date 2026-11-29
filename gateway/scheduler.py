"""The gateway scheduler: connects the admission controller to MQTT.

It is the ONLY component that publishes to jobs/{class}. It listens to:
    alarms/+            -> creates a high-priority alarm explanation job
    results/+           -> accepted: remember the worker; done/failed: free the slot
    workers/+/status    -> capacity (online) or re-queue (offline, Last Will)
    telemetry/#         -> recent readings, used as LLM context
and publishes:
    jobs/{class}        released jobs (QoS 1)
    results/{job_id}    status=rejected for refused or expired async jobs
    gateway/status      queue lengths, in-flight, workers (retained, every second)

All admission decisions happen under one lock; MQTT callbacks, the REST API and
the periodic loop all go through it.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time

from common import topics
from common.building import Building
from common.logging_setup import kv
from common.schemas import (
    PRIORITY_ORDER,
    SENSOR_UNITS,
    Alarm,
    GatewayStatus,
    Job,
    Priority,
    Reading,
    Result,
    ResultStatus,
    Sensor,
    Task,
    WorkerStatus,
)
from gateway.admission import AdmissionController, Decision
from gateway.facts import alarm_facts
from gateway.metrics import Metrics
from gateway.telemetry import TelemetryStore

log = logging.getLogger("gateway")


def short(counts: dict[str, int]) -> str:
    """{'high': 1, 'medium': 0, 'low': 5} -> 'h1/m0/l5' for compact log lines."""
    return "/".join(f"{p.value[0]}{counts.get(p.value, 0)}" for p in PRIORITY_ORDER)


class Scheduler:
    def __init__(
        self,
        node,  # common.mqtt.MqttNode (or a fake in tests)
        admission: AdmissionController,
        building: Building,
        max_queued_questions: int | None = None,
        tick_s: float = 0.2,
        status_every_s: float = 1.0,
        log_every_s: float = 10.0,
    ):
        self.node = node
        self.adm = admission
        self.building = building
        self.telemetry = TelemetryStore(building)
        self.metrics = Metrics()
        self.max_queued_questions = max_queued_questions
        self.tick_s = tick_s
        self.status_every_s = status_every_s
        self.log_every_s = log_every_s
        self.workers: dict[str, WorkerStatus] = {}  # last status of every worker seen
        self._waiters: dict[str, concurrent.futures.Future] = {}  # job_id -> REST waiter
        self.latest: dict[tuple[str, str], Result] = {}  # (task, room) -> last done result
        self._lock = threading.RLock()
        self._stop = threading.Event()

    # ----- lifecycle -----

    def start(self) -> None:
        self.node.on(topics.TELEMETRY_ALL, self._on_telemetry, qos=0)
        self.node.on(topics.ALARMS_ALL, self._on_alarm, qos=1)
        self.node.on(topics.RESULTS_ALL, self._on_result, qos=1)
        self.node.on(topics.WORKER_STATUS_ALL, self._on_worker_status, qos=1)
        threading.Thread(target=self._loop, name="scheduler", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    # ----- submitting work -----

    def submit(self, job: Job, queue_limit: int | None = None) -> Decision:
        """Admit or reject a job, then release whatever can run now."""
        with self._lock:
            decision = self.adm.submit(job, queue_limit)
            if decision.admitted:
                # One line per high job; medium/low jobs arrive in batches, so their
                # "queued" lines are DEBUG (their release/result lines stay INFO).
                level = logging.INFO if job.priority == Priority.HIGH else logging.DEBUG
                log.log(
                    level,
                    kv(
                        "queued",
                        job=job.job_id,
                        task=job.task.value,
                        cls=job.priority.value,
                        queue=short(self.adm.snapshot()["queued"]),
                    ),
                )
            else:
                self._reject(job, decision.reason)
            self._release()
        return decision

    def ask(self, question: str, room: str | None = None):
        """Operator question (REST). Returns (decision, job, future-or-None)."""
        job = Job(
            task=Task.OPERATOR_QUESTION,
            priority=Priority.HIGH,
            context={"question": question, "state": self.telemetry.state_text(room)},
            meta={"room": room} if room else {},
        )
        future: concurrent.futures.Future = concurrent.futures.Future()
        with self._lock:
            self._waiters[job.job_id] = future
            decision = self.submit(job, self.max_queued_questions)
            if not decision.admitted:
                self._waiters.pop(job.job_id, None)
                return decision, job, None
        return decision, job, future

    def forget(self, job_id: str) -> None:
        """The REST client gave up waiting; the result (if any) will be ignored."""
        with self._lock:
            self._waiters.pop(job_id, None)

    def _reject(self, job: Job, reason: str) -> None:
        log.warning(kv("REJECT", job=job.job_id, task=job.task.value, cls=job.priority.value,
                       reason=reason))  # fmt: skip
        result = Result.for_job(job, ResultStatus.REJECTED, reason=reason)
        self.node.publish(topics.result(job.job_id), result, qos=1)
        waiter = self._waiters.pop(job.job_id, None)
        if waiter is not None:
            waiter.set_result(result)

    def _release(self) -> None:
        """Publish every job the admission controller lets go. Call with the lock held."""
        for job in self.adm.release():
            self.node.publish(topics.job(job.priority), job, qos=1)
            log.info(
                kv(
                    "release",
                    job=job.job_id,
                    task=job.task.value,
                    cls=job.priority.value,
                    attempt=job.attempt if job.attempt > 1 else None,
                    waited=f"{time.time() - job.created_at:.2f}s",
                    inflight=f"{len(self.adm.inflight)}/{self.adm.capacity}",
                )
            )

    # ----- MQTT handlers (network thread) -----

    def _on_telemetry(self, topic: str, payload: bytes) -> None:
        self.telemetry.add(Reading.from_json(payload))

    def _on_alarm(self, topic: str, payload: bytes) -> None:
        alarm = Alarm.from_json(payload)
        room = self.building.rooms.get(alarm.room)
        log.info(kv("alarm_in", id=alarm.alarm_id, room=alarm.room, sensor=alarm.sensor.value,
                    value=round(alarm.value, 2)))  # fmt: skip
        recent = [round(v, 2) if v is not None else None
                  for v in self.telemetry.recent(alarm.mote, alarm.sensor, 6)]  # fmt: skip
        voltage = self.telemetry.latest(alarm.mote, Sensor.VOLTAGE)
        context = {
            "room": alarm.room,
            "room_name": room.name if room else alarm.room,
            "floor": alarm.floor,
            "mote": alarm.mote,
            "sensor": alarm.sensor.value,
            "value": round(alarm.value, 2),
            "unit": SENSOR_UNITS[alarm.sensor],
            "direction": alarm.direction,
            "threshold": alarm.threshold,
            "recent": recent,
            "voltage": voltage,
            "facts": alarm_facts(alarm, recent, voltage),
        }
        meta = {"alarm_id": alarm.alarm_id, "room": alarm.room, "sensor": alarm.sensor.value,
                "value": round(alarm.value, 2)}  # fmt: skip
        self.submit(Job(task=Task.ALARM_EXPLANATION, priority=Priority.HIGH,
                        context=context, meta=meta))  # fmt: skip

    def _on_result(self, topic: str, payload: bytes) -> None:
        result = Result.from_json(payload)
        if result.status == ResultStatus.REJECTED:
            return  # our own rejection message coming back
        with self._lock:
            if result.status == ResultStatus.ACCEPTED:
                self.adm.on_accepted(result.job_id, result.worker_id)
                return
            job = self.adm.on_finished(result.job_id)
            if job is None:
                log.debug(kv("duplicate_result", job=result.job_id, worker=result.worker_id))
                return
            latency = self.metrics.record(result, time.time())
            if result.status == ResultStatus.DONE:
                self.latest[(result.task.value, result.meta.get("room", ""))] = result
            log.info(
                kv(
                    "result",
                    job=result.job_id,
                    task=result.task.value,
                    cls=result.priority.value,
                    status=result.status.value,
                    worker=result.worker_id,
                    latency=f"{latency:.2f}s",
                )
            )
            waiter = self._waiters.pop(result.job_id, None)
            if waiter is not None:
                waiter.set_result(result)
            self._release()

    def _on_worker_status(self, topic: str, payload: bytes) -> None:
        status = WorkerStatus.from_json(payload)
        with self._lock:
            self.workers[status.worker_id] = status
            if status.state == "online":
                if self.adm.worker_seen(status.worker_id, status.slots):
                    log.info(kv("worker_online", worker=status.worker_id, slots=status.slots,
                                model=status.model, capacity=self.adm.capacity))  # fmt: skip
            elif status.worker_id in self.adm.workers:
                requeued = self.adm.worker_offline(status.worker_id)
                log.warning(kv("WORKER_OFFLINE", worker=status.worker_id,
                               capacity=self.adm.capacity, requeued=len(requeued)))  # fmt: skip
                self._log_requeued(requeued, f"offline:{status.worker_id}")
            self._release()

    def _log_requeued(self, jobs: list[Job], reason: str) -> None:
        for job in jobs:
            log.warning(kv("REQUEUE", job=job.job_id, task=job.task.value,
                           cls=job.priority.value, attempt=job.attempt, why=reason))  # fmt: skip

    # ----- periodic loop -----

    def _loop(self) -> None:
        last_status = last_log = 0.0
        while not self._stop.wait(self.tick_s):
            with self._lock:
                out = self.adm.tick()
                for job in out.expired:
                    self._reject(job, "max_wait_exceeded")
                for worker_id in out.workers_lost:
                    log.warning(kv("WORKER_OFFLINE", worker=worker_id, why="heartbeat_timeout"))
                    if worker_id in self.workers:
                        self.workers[worker_id].state = "offline"
                self._log_requeued(out.requeued, "not_accepted_or_worker_lost")
                self._release()
            now = time.monotonic()
            if now - last_status >= self.status_every_s:
                self.node.publish(topics.GATEWAY_STATUS, self.status(), qos=0, retain=True)
                last_status = now
            if now - last_log >= self.log_every_s:
                s = self.adm.snapshot()
                log.info(
                    kv(
                        "status",
                        capacity=s["capacity"],
                        queued=short(s["queued"]),
                        inflight=short(s["inflight"]),
                        done=short(s["done"]),
                        rejected=short(s["rejected"]),
                        requeued=short(s["requeued"]),
                    )
                )
                last_log = now

    def status(self) -> GatewayStatus:
        with self._lock:
            s = self.adm.snapshot()
            workers = {w: st.model_dump(exclude={"v"}) for w, st in self.workers.items()}
        return GatewayStatus(
            capacity=s["capacity"],
            queued=s["queued"],
            inflight=s["inflight"],
            done=s["done"],
            rejected=s["rejected"],
            workers=workers,
        )
