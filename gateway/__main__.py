"""Run the edge gateway: python -m gateway  (REST API on port 8000)."""

import argparse
import logging

import uvicorn

from common.building import load_building
from common.config import MqttSettings, load_yaml
from common.logging_setup import setup_logging
from common.mqtt import MqttNode
from gateway.admission import AdmissionController
from gateway.api import create_app
from gateway.scheduler import Scheduler

log = logging.getLogger("gateway")


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="EdgeMind edge gateway")
    p.add_argument("--admission", default="config/admission.yaml")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()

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
    node.start()

    app = create_app(scheduler, ask_timeout_s=float(rest.get("ask_timeout_s", 30)))
    # log_config=None keeps our log format instead of uvicorn's.
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)
    scheduler.stop()
    node.stop()


if __name__ == "__main__":
    main()
