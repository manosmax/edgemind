"""Run the edge gateway: python -m gateway  (REST API on port 8000)."""

import argparse
import logging
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor

import uvicorn

from common.building import load_building
from common.config import MqttSettings, load_yaml
from common.logging_setup import setup_logging
from common.mqtt import MqttNode
from gateway.admission import AdmissionController
from gateway.api import create_app
from gateway.cloud_jobs import CloudReports
from gateway.periodic import PeriodicJobs
from gateway.scheduler import Scheduler

log = logging.getLogger("gateway")


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="EdgeMind edge gateway")
    p.add_argument("--admission", default="config/admission.yaml")
    p.add_argument("--periodic", default="config/periodic.yaml")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()

    token = os.environ.get("EDGEMIND_API_TOKEN")
    if not token:
        raise SystemExit("EDGEMIND_API_TOKEN is not set (run scripts/make_certs.sh)")
    cfg = load_yaml(args.admission)
    node = MqttNode("gateway", MqttSettings.from_env(), logger=log)
    rest = cfg.get("rest", {})
    scheduler = Scheduler(
        node,
        AdmissionController.from_config(cfg),
        load_building(),
        max_queued_questions=rest.get("max_queued_questions"),
    )
    scheduler.start()
    cloud_cfg = cfg.get("cloud", {})
    reports = CloudReports(
        node,
        max_pending=int(cloud_cfg.get("max_pending_reports", 2)),
        timeout_s=float(cloud_cfg.get("report_timeout_s", 600)),
    )
    reports.start()
    node.start()

    # Process pool for preprocessing (one task per room). "forkserver" starts the
    # worker processes from a clean helper process instead of forking this
    # multi-threaded one, which is safer.
    periodic_cfg = load_yaml(args.periodic)
    processes = int(
        os.environ.get("PREPROCESS_PROCESSES") or periodic_cfg.get("processes") or os.cpu_count()
    )
    pool = ProcessPoolExecutor(
        max_workers=processes,
        mp_context=multiprocessing.get_context("forkserver"),
        initializer=setup_logging,
    )
    periodic = PeriodicJobs(scheduler, pool, periodic_cfg, processes, reports)
    periodic.start()

    # Where and how the browser reaches the broker's WebSocket listener
    # (default URL: wss://<same host as the page>:9001).
    dashboard = {
        "mqtt_url": os.environ.get("DASHBOARD_MQTT_URL"),
        "mqtt_username": "dashboard",
        "mqtt_password": os.environ.get("DASHBOARD_MQTT_PASSWORD"),
    }
    app = create_app(
        scheduler, float(rest.get("ask_timeout_s", 30)), dashboard, reports, token, periodic
    )
    # HTTPS when a certificate is configured. log_config=None keeps our log format.
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_config=None,
        ssl_certfile=os.environ.get("GATEWAY_TLS_CERT"),
        ssl_keyfile=os.environ.get("GATEWAY_TLS_KEY"),
    )
    periodic.stop()
    scheduler.stop()
    pool.shutdown(cancel_futures=True)
    node.stop()


if __name__ == "__main__":
    main()
