"""Run the cloud service: python -m cloud --config config/workers/cloud.yaml

It connects to the CLOUD broker, which receives telemetry and report jobs from
the edge broker over the MQTT bridge. Two threads:
- archiver: stores every reading in SQLite (batched once per second),
- reporter: builds building reports (cloud/report.py) one at a time and
  publishes them retained on cloud/results/report/{date}.
"""

import argparse
import logging
import multiprocessing
import os
import queue
import signal
import threading
import time
from concurrent.futures import ProcessPoolExecutor

from cloud.report import ReportBuilder
from cloud.storage import Storage
from common import topics
from common.building import load_building
from common.config import REPO_ROOT, MqttSettings, load_yaml
from common.logging_setup import kv, setup_logging
from common.mqtt import MqttNode
from common.schemas import CloudReport, CloudReportJob, Reading, ResultStatus
from worker.llm import make_llm

log = logging.getLogger("cloud")


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="EdgeMind cloud service")
    p.add_argument("--config", default="config/workers/cloud.yaml")
    args = p.parse_args()
    cfg = load_yaml(args.config)

    db_path = os.environ.get("CLOUD_DB") or cfg.get("db", str(REPO_ROOT / "runs" / "cloud.db"))
    storage = Storage(db_path)
    db_lock = threading.Lock()  # archiver and reporter share one SQLite connection
    llm = make_llm(cfg.get("llm", {"backend": "mock"}))
    if hasattr(llm, "wait_ready"):
        llm.wait_ready()
    pool = ProcessPoolExecutor(
        max_workers=int(cfg.get("processes", 3)),  # one per floor
        mp_context=multiprocessing.get_context("forkserver"),
        initializer=setup_logging,
    )

    class LockedStorage:  # gives the report builder locked access to the DB
        def readings_of_day(self, date):
            with db_lock:
                return storage.readings_of_day(date)

    builder = ReportBuilder(LockedStorage(), llm, load_building(), pool)
    readings: queue.Queue[Reading] = queue.Queue()
    jobs: queue.Queue[CloudReportJob] = queue.Queue()
    stop = threading.Event()

    node = MqttNode("cloud", MqttSettings.from_env(), logger=log)
    node.on(topics.TELEMETRY_ALL, lambda t, m: readings.put(Reading.from_json(m)), qos=0)
    node.on(topics.CLOUD_REPORT_JOB, lambda t, m: jobs.put(CloudReportJob.from_json(m)), qos=1)

    def archiver() -> None:
        last_log, stored = time.monotonic(), 0
        while not stop.wait(1.0):
            batch = []
            while not readings.empty():
                batch.append(readings.get_nowait())
            if batch:
                with db_lock:
                    storage.add_readings(batch)
                stored += len(batch)
            if time.monotonic() - last_log >= 30:
                with db_lock:
                    total = storage.count()
                log.info(kv("archive", new=stored, total=total))
                last_log, stored = time.monotonic(), 0

    def reporter() -> None:
        while not stop.is_set():
            try:
                job = jobs.get(timeout=1)
            except queue.Empty:
                continue
            log.info(kv("report_job", job=job.job_id, date=job.date))
            try:
                report = builder.build(job)
            except Exception as exc:
                log.exception(kv("report_failed", job=job.job_id))
                report = CloudReport(
                    job_id=job.job_id, date=job.date, status=ResultStatus.FAILED,
                    reason=str(exc), created_at=job.created_at,
                )  # fmt: skip
            with db_lock:
                storage.save_report(report)
            node.publish(topics.cloud_report_result(job.date), report, qos=1, retain=True)

    for target in (archiver, reporter):
        threading.Thread(target=target, name=target.__name__, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    node.start()
    log.info(kv("cloud_ready", db=db_path, model=llm.name))
    stop.wait()
    pool.shutdown(cancel_futures=True)
    node.stop()


if __name__ == "__main__":
    main()
