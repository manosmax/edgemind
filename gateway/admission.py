"""Admission control and priority scheduling for edge LLM jobs.

This module is pure logic: no MQTT, no threads, and the clock is injected, so
every rule can be unit-tested. The scheduler (gateway/scheduler.py) feeds it
events and publishes whatever it decides.

The rules
---------
1. One FIFO queue per class (high, medium, low). Inside the high class,
   alarm explanations go ahead of operator questions (still FIFO among alarms).
2. Admission: a new job is rejected if its class queue already holds
   `max_queued` jobs (operator questions: a smaller limit, so they cannot crowd
   out alarms in the shared high class). Otherwise it is queued.
3. Release: jobs leave the queues in strict priority order (all releasable high
   jobs first, then medium, then low), and only while
       in-flight jobs < capacity (= sum of slots of the online workers).
   So a high job never waits in the queue behind a medium or low job.
4. A running LLM call cannot be interrupted. So that a burst of low jobs cannot
   fill every slot while an alarm arrives, each class has:
       keep_free     - release only while MORE than this many slots are free
                       (slots kept for the classes above it), and
       max_inflight  - at most this many jobs of the class running at once.
5. Expiry: a queued job that waited longer than its class's `max_wait_s` is
   rejected, so the queue cannot grow forever.
6. Failures: when a worker goes offline, the jobs it holds are put back at the
   FRONT of their class queue. A released job that no worker accepts within
   `start_timeout_s` (e.g. no worker was in the group any more) is re-queued too.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from common.schemas import PRIORITY_ORDER, Job, Priority, Task

# Order inside a class queue: lower rank first (alarms before questions).
TASK_RANK = {Task.ALARM_EXPLANATION: 0}


@dataclass(frozen=True)
class ClassLimits:
    max_queued: int
    max_inflight: int | None = None  # None = no limit for this class
    keep_free: int = 0
    max_wait_s: float | None = None  # None = may wait forever


@dataclass
class Decision:
    admitted: bool
    reason: str | None = None
    retry_after_s: int | None = None  # for HTTP 429 Retry-After


@dataclass
class Queued:
    job: Job
    enqueued_at: float


@dataclass
class InFlight:
    job: Job
    released_at: float
    worker_id: str | None = None  # known once the worker sends "accepted"


@dataclass
class WorkerInfo:
    slots: int
    last_seen: float


@dataclass
class TickOutcome:
    expired: list[Job] = field(default_factory=list)  # rejected after max_wait_s
    requeued: list[Job] = field(default_factory=list)  # no worker accepted them in time
    workers_lost: list[str] = field(default_factory=list)  # heartbeat timed out


def counts() -> dict[str, int]:
    return {p.value: 0 for p in PRIORITY_ORDER}


class AdmissionController:
    def __init__(
        self,
        limits: dict[Priority, ClassLimits],
        start_timeout_s: float = 5.0,
        worker_timeout_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.limits = limits
        self.start_timeout_s = start_timeout_s
        self.worker_timeout_s = worker_timeout_s
        self.clock = clock
        self.queues: dict[Priority, deque[Queued]] = {p: deque() for p in PRIORITY_ORDER}
        self.inflight: dict[str, InFlight] = {}
        self.workers: dict[str, WorkerInfo] = {}
        # Statistics for the dashboard and the report.
        self.done = counts()
        self.rejected = counts()
        self.requeued = counts()
        # Average run time per class (exponential moving average), for Retry-After.
        self._avg_run_s = {p: 2.0 for p in PRIORITY_ORDER}

    @classmethod
    def from_config(cls, cfg: dict, clock: Callable[[], float] = time.monotonic):
        limits = {Priority(name): ClassLimits(**values) for name, values in cfg["classes"].items()}
        return cls(
            limits,
            start_timeout_s=float(cfg.get("start_timeout_s", 5)),
            worker_timeout_s=float(cfg.get("worker_timeout_s", 15)),
            clock=clock,
        )

    # ----- capacity -----

    @property
    def capacity(self) -> int:
        return sum(w.slots for w in self.workers.values())

    def free_slots(self) -> int:
        return self.capacity - len(self.inflight)

    def inflight_of(self, priority: Priority) -> int:
        return sum(1 for f in self.inflight.values() if f.job.priority == priority)

    # ----- events -----

    def submit(self, job: Job, queue_limit: int | None = None) -> Decision:
        """A new job arrives. Queue it, or reject it if its class queue is full.

        `queue_limit` lets a caller use only part of the class queue. Operator
        questions use it, so a burst of questions can never fill the high queue
        and push out alarms (which share the high class).
        """
        lim = self.limits[job.priority]
        queue = self.queues[job.priority]
        limit = lim.max_queued if queue_limit is None else min(queue_limit, lim.max_queued)
        if len(queue) >= limit:
            self.rejected[job.priority.value] += 1
            return Decision(False, "queue_full", self.retry_after(job.priority))
        self._insert(queue, Queued(job, self.clock()))
        return Decision(True)

    @staticmethod
    def _insert(queue: deque[Queued], item: Queued) -> None:
        """FIFO, except that alarms go ahead of other jobs of their class.

        Alarms and operator questions are both high priority; an alarm should
        not wait behind a burst of questions. Among alarms the order stays FIFO.
        """
        rank = TASK_RANK.get(item.job.task, 1)
        position = len(queue)
        while position > 0 and TASK_RANK.get(queue[position - 1].job.task, 1) > rank:
            position -= 1
        queue.insert(position, item)

    def release(self) -> list[Job]:
        """Take every job that may start now, in strict priority order."""
        released = []
        for priority in PRIORITY_ORDER:
            lim = self.limits[priority]
            queue = self.queues[priority]
            while queue:
                if self.free_slots() <= lim.keep_free:
                    break  # the remaining slots are kept for higher classes
                if lim.max_inflight is not None and self.inflight_of(priority) >= lim.max_inflight:
                    break
                job = queue.popleft().job
                self.inflight[job.job_id] = InFlight(job, self.clock())
                released.append(job)
        return released

    def on_accepted(self, job_id: str, worker_id: str) -> None:
        """A worker says it took the job: remember who holds it."""
        entry = self.inflight.get(job_id)
        if entry is not None:
            entry.worker_id = worker_id

    def on_finished(self, job_id: str) -> Job | None:
        """A done/failed result arrived. Returns the job, or None for a duplicate.

        A job that was re-queued may still be finished by its first worker (it was
        only slow, not dead). The first result wins, wherever the job is now.
        """
        entry = self.inflight.pop(job_id, None)
        if entry is not None:
            run_s = self.clock() - entry.released_at
            avg = self._avg_run_s[entry.job.priority]
            self._avg_run_s[entry.job.priority] = 0.8 * avg + 0.2 * run_s
            self.done[entry.job.priority.value] += 1
            return entry.job
        for priority, queue in self.queues.items():
            for item in queue:
                if item.job.job_id == job_id:
                    queue.remove(item)
                    self.done[priority.value] += 1
                    return item.job
        return None

    def worker_seen(self, worker_id: str, slots: int) -> bool:
        """Heartbeat from an online worker. Returns True if it is new (or back)."""
        is_new = worker_id not in self.workers
        self.workers[worker_id] = WorkerInfo(slots=slots, last_seen=self.clock())
        return is_new

    def worker_offline(self, worker_id: str) -> list[Job]:
        """A worker went away (Last Will or timeout): re-queue the jobs it held."""
        self.workers.pop(worker_id, None)
        lost = [f.job for f in self.inflight.values() if f.worker_id == worker_id]
        for job in lost:
            del self.inflight[job.job_id]
        return self._requeue_front(lost)

    def tick(self) -> TickOutcome:
        """Periodic checks: expired queue entries, unaccepted jobs, silent workers."""
        now = self.clock()
        out = TickOutcome()
        for priority, queue in self.queues.items():
            max_wait = self.limits[priority].max_wait_s
            if max_wait is None:
                continue
            for item in [q for q in queue if now - q.enqueued_at > max_wait]:
                queue.remove(item)
                self.rejected[priority.value] += 1
                out.expired.append(item.job)
        stuck = [
            f.job
            for f in self.inflight.values()
            if f.worker_id is None and now - f.released_at > self.start_timeout_s
        ]
        for job in stuck:
            del self.inflight[job.job_id]
        out.requeued += self._requeue_front(stuck)
        for worker_id, info in list(self.workers.items()):
            if now - info.last_seen > self.worker_timeout_s:
                out.workers_lost.append(worker_id)
                out.requeued += self.worker_offline(worker_id)
        return out

    # ----- helpers -----

    def _requeue_front(self, jobs: list[Job]) -> list[Job]:
        """Put jobs back at the front of their queue, oldest first, attempt + 1.

        Re-queued jobs skip the max_queued check (they were admitted already) and
        their wait timer restarts.
        """
        requeued = []
        for job in sorted(jobs, key=lambda j: j.created_at, reverse=True):
            again = job.model_copy(update={"attempt": job.attempt + 1})
            self.queues[job.priority].appendleft(Queued(again, self.clock()))
            self.requeued[job.priority.value] += 1
            requeued.append(again)
        return list(reversed(requeued))

    def retry_after(self, priority: Priority) -> int:
        """Rough seconds until the class queue has room: queue length x run time / slots."""
        waiting = len(self.queues[priority]) + 1
        return max(1, math.ceil(waiting * self._avg_run_s[priority] / max(self.capacity, 1)))

    def snapshot(self) -> dict:
        return {
            "capacity": self.capacity,
            "queued": {p.value: len(q) for p, q in self.queues.items()},
            "inflight": {p.value: self.inflight_of(p) for p in PRIORITY_ORDER},
            "done": dict(self.done),
            "rejected": dict(self.rejected),
            "requeued": dict(self.requeued),
        }
