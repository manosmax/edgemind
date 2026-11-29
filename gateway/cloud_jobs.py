"""Building-wide reports run in the cloud; the gateway only sends and tracks them.

They are low-priority, long jobs. They do not use edge worker slots, so they are
not in the edge queues; instead at most `max_pending` may be outstanding at once
(more requests are rejected: HTTP 429 on the REST API). A request travels:
    gateway -> cloud/jobs/report (edge broker) -> bridge -> cloud broker -> cloud service
and the report comes back retained on cloud/results/report/{date} the same way.
"""

from __future__ import annotations

import logging
import threading
import time

from common import topics
from common.logging_setup import kv
from common.schemas import CloudReport, CloudReportJob

log = logging.getLogger("gateway")


class CloudReports:
    def __init__(self, node, max_pending: int = 2, timeout_s: float = 600):
        self.node = node
        self.max_pending = max_pending
        self.timeout_s = timeout_s
        self.pending: dict[str, tuple[CloudReportJob, float]] = {}
        self.latest: dict[str, CloudReport] = {}  # date -> newest report
        self._lock = threading.Lock()

    def start(self) -> None:
        self.node.on(topics.CLOUD_REPORT_RESULTS_ALL, self._on_report, qos=1)

    def request(self, date: str) -> tuple[CloudReportJob | None, str | None]:
        """Send a report job, or return (None, reason) when too many are pending."""
        with self._lock:
            self._expire()
            if len(self.pending) >= self.max_pending:
                log.warning(kv("REJECT", task="building_report", date=date, reason="cloud_busy"))
                return None, "cloud_busy"
            job = CloudReportJob(date=date)
            self.pending[job.job_id] = (job, time.monotonic())
        self.node.publish(topics.CLOUD_REPORT_JOB, job, qos=1)
        log.info(kv("cloud_job_sent", job=job.job_id, date=date, pending=len(self.pending)))
        return job, None

    def _on_report(self, topic: str, payload: bytes) -> None:
        report = CloudReport.from_json(payload)
        with self._lock:
            self.latest[report.date] = report
            sent = self.pending.pop(report.job_id, None)
        if sent is not None:  # (retained reports from earlier runs are not pending)
            log.info(kv("cloud_report", job=report.job_id, date=report.date,
                        status=report.status.value,
                        took=f"{time.monotonic() - sent[1]:.1f}s"))  # fmt: skip

    def _expire(self) -> None:
        now = time.monotonic()
        for job_id, (job, sent) in list(self.pending.items()):
            if now - sent > self.timeout_s:
                del self.pending[job_id]
                log.warning(kv("cloud_job_timeout", job=job_id, date=job.date))
