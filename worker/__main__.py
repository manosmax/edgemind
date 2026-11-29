"""Run an LLM worker: python -m worker --config config/workers/mock.yaml

Environment overrides (handy in Docker Compose, where several workers share a config):
    WORKER_ID, WORKER_SLOTS, WORKER_DEVICE, MOCK_SPEED
"""

import argparse
import logging
import os
import signal
import threading

from common.config import MqttSettings, load_yaml
from common.logging_setup import setup_logging
from common.mqtt import MqttNode
from worker.llm import make_llm
from worker.worker import Worker


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="EdgeMind LLM worker")
    p.add_argument("--config", default="config/workers/mock.yaml")
    args = p.parse_args()

    cfg = load_yaml(args.config)
    worker_id = os.environ.get("WORKER_ID") or cfg["worker_id"]
    slots = int(os.environ.get("WORKER_SLOTS") or cfg.get("slots", 1))
    device = os.environ.get("WORKER_DEVICE") or cfg.get("device", "")
    llm_cfg = cfg.get("llm", {"backend": "mock"})
    if os.environ.get("MOCK_SPEED"):
        llm_cfg.setdefault("mock", {})["speed"] = float(os.environ["MOCK_SPEED"])

    log = logging.getLogger(worker_id)
    node = MqttNode(
        f"worker-{worker_id}", MqttSettings.from_env(), will=Worker.last_will(worker_id), logger=log
    )
    worker = Worker(
        worker_id, node, make_llm(llm_cfg), slots=slots, device=device,
        heartbeat_s=float(cfg.get("heartbeat_s", 5)),
    )  # fmt: skip

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    llm = worker.llm
    if hasattr(llm, "wait_ready"):  # llama-server: do not take jobs before the model is loaded
        llm.wait_ready()
    node.start()
    node.wait_connected()
    worker.start()
    stop.wait()
    worker.stop()
    node.stop()


if __name__ == "__main__":
    main()
