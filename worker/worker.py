"""The LLM worker: pulls jobs over MQTT, runs them, publishes results and heartbeats.

How a worker gets jobs (pull model)
-----------------------------------
All workers subscribe to the shared subscription $share/workers/jobs/+. The broker
delivers each job to exactly one member of the group, in round-robin order.
The broker does not know if a member is busy, so a worker is a member ONLY while
it has a free slot: when its last slot fills it unsubscribes, and when a job
finishes it subscribes again *before* publishing the result. A faster worker
re-joins sooner, so it pulls more jobs.

Messages a worker publishes
---------------------------
- results/{job_id}  status=accepted   when it receives a job (gateway learns who holds it)
- results/{job_id}  status=done|failed when the job is finished
- workers/{id}/status (retained) heartbeat every few seconds; the Last Will
  (set at connect time) replaces it with state=offline if the worker vanishes.

Threads: paho's network thread calls _on_job; `slots` worker threads run jobs from
a local queue; one heartbeat thread.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

from common import topics
from common.logging_setup import kv
from common.schemas import Job, Result, ResultStatus, WorkerStatus
from worker.llm import LLM
from worker.postprocess import postprocess
from worker.prompting import build_prompt


class Worker:
    def __init__(
        self,
        worker_id: str,
        node,  # common.mqtt.MqttNode (or a fake in tests)
        llm: LLM,
        slots: int = 1,
        device: str = "",
        heartbeat_s: float = 5.0,
    ):
        self.worker_id = worker_id
        self.node = node
        self.llm = llm
        self.slots = slots
        self.device = device
        self.heartbeat_s = heartbeat_s
        self.log = logging.getLogger(worker_id)
        self._jobs: queue.Queue[Job | None] = queue.Queue()
        self._lock = threading.Lock()
        self._assigned = 0  # received and not yet finished (running or waiting locally)
        self._jobs_done = 0
        self._in_group = False
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []

    @staticmethod
    def last_will(worker_id: str) -> tuple[str, bytes]:
        """Retained 'offline' status the broker publishes if this worker vanishes."""
        return topics.worker_status(worker_id), WorkerStatus(
            worker_id=worker_id, state="offline"
        ).to_json()

    # ----- lifecycle -----

    def start(self) -> None:
        self.node.add_handler(topics.JOBS_SHARED, self._on_job)
        for i in range(self.slots):
            t = threading.Thread(target=self._work_loop, name=f"slot-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        hb = threading.Thread(target=self._heartbeat_loop, name="heartbeat", daemon=True)
        hb.start()
        self._threads.append(hb)
        with self._lock:
            self._update_membership()
        self.publish_status()
        self.log.info(kv("worker_ready", slots=self.slots, model=self.llm.name, device=self.device))

    def stop(self) -> None:
        """Clean shutdown: leave the group and publish 'offline' ourselves."""
        self._stopping.set()
        with self._lock:
            self._update_membership()
        for _ in range(self.slots):
            self._jobs.put(None)
        info = self.node.publish(*self.last_will(self.worker_id), qos=1, retain=True)
        if hasattr(info, "wait_for_publish"):
            info.wait_for_publish(timeout=2)
        self.log.info("worker_stopped")

    # ----- receiving jobs (network thread) -----

    def _on_job(self, topic: str, payload: bytes) -> None:
        try:
            job = Job.from_json(payload)
        except ValueError:
            self.log.warning(kv("bad_job_payload", topic=topic))
            return
        self.node.publish(
            topics.result(job.job_id),
            Result.for_job(job, ResultStatus.ACCEPTED, worker_id=self.worker_id),
            qos=1,
        )
        with self._lock:
            self._assigned += 1
            backlog = self._assigned - self.slots
            self._update_membership()
        self.log.info(
            kv(
                "accept",
                job=job.job_id,
                task=job.task.value,
                cls=job.priority.value,
                attempt=job.attempt if job.attempt > 1 else None,
                waited=f"{time.time() - job.created_at:.2f}s",
                local_backlog=backlog if backlog > 0 else None,
            )
        )
        self._jobs.put(job)

    def _update_membership(self) -> None:
        """Join the shared group while a slot is free, leave it when full. Hold _lock."""
        want = self._assigned < self.slots and not self._stopping.is_set()
        if want and not self._in_group:
            self.node.subscribe(topics.JOBS_SHARED, qos=1)
            self._in_group = True
            self.log.debug("join_group")
        elif not want and self._in_group:
            self.node.unsubscribe(topics.JOBS_SHARED)
            self._in_group = False
            self.log.debug("leave_group")

    # ----- running jobs (slot threads) -----

    def _work_loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            self.run_job(job)

    def run_job(self, job: Job) -> Result:
        t0 = time.time()
        try:
            raw = self.llm.complete(build_prompt(job))
            output, method = postprocess(job, raw)
            meta = {"method": method, "model": self.llm.name, "run_s": round(time.time() - t0, 3)}
            result = Result.for_job(
                job, ResultStatus.DONE, worker_id=self.worker_id, output=output, meta=meta
            )
        except Exception as exc:  # the model crashed or timed out: report, do not die
            self.log.exception(kv("job_failed", job=job.job_id))
            result = Result.for_job(
                job, ResultStatus.FAILED, worker_id=self.worker_id, reason=str(exc)
            )
        with self._lock:
            self._assigned -= 1
            self._jobs_done += 1
            # Re-join BEFORE publishing the result: when the gateway sees the result
            # and releases the next job, we are already back in the group.
            self._update_membership()
        self.node.publish(topics.result(job.job_id), result, qos=1)
        self.log.info(
            kv(
                "done" if result.status == ResultStatus.DONE else "failed",
                job=job.job_id,
                task=job.task.value,
                cls=job.priority.value,
                run=f"{time.time() - t0:.2f}s",
                total=f"{time.time() - job.created_at:.2f}s",
                method=result.meta.get("method"),
            )
        )
        self.publish_status()
        return result

    # ----- heartbeat -----

    def status(self) -> WorkerStatus:
        with self._lock:
            return WorkerStatus(
                worker_id=self.worker_id,
                state="online",
                slots=self.slots,
                busy=min(self._assigned, self.slots),
                jobs_done=self._jobs_done,
                model=self.llm.name,
                device=self.device,
            )

    def publish_status(self) -> None:
        if not self._stopping.is_set():
            self.node.publish(
                topics.worker_status(self.worker_id), self.status(), qos=1, retain=True
            )

    def _heartbeat_loop(self) -> None:
        while not self._stopping.wait(self.heartbeat_s):
            self.publish_status()
