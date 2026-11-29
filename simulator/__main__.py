"""Run the sensor simulator: python -m simulator [--speedup 60] [--config ...]."""

import argparse
import logging
from datetime import UTC, datetime

from common.config import REPO_ROOT, MqttSettings, load_yaml
from common.logging_setup import setup_logging
from common.mqtt import MqttNode
from simulator.alarms import AlarmDetector
from simulator.dataset import iter_rows, load_layout
from simulator.replay import Replayer

log = logging.getLogger("simulator")


def main() -> None:
    setup_logging()
    p = argparse.ArgumentParser(description="Replay the Intel Lab dataset over MQTT")
    p.add_argument("--config", default="config/simulator.yaml")
    p.add_argument("--speedup", type=float, help="override the speed-up factor")
    args = p.parse_args()

    cfg = load_yaml(args.config)
    speedup = args.speedup or float(cfg.get("speedup", 60))
    start = cfg.get("start")
    start_ts = datetime.fromisoformat(start).replace(tzinfo=UTC).timestamp() if start else None
    dataset = REPO_ROOT / cfg.get("dataset", "data/readings.csv")

    node = MqttNode("simulator", MqttSettings.from_env(), logger=log)
    node.start()
    node.wait_connected()

    def publish(topic, msg, qos):
        node.publish(topic, msg, qos=qos)

    replayer = Replayer(publish, load_layout(), AlarmDetector.from_config(cfg["alarms"]), speedup)
    try:
        while True:
            replayer.run(iter_rows(dataset), start_ts)
            # Fresh detector for the next pass: dataset time jumps back to the start.
            replayer.detector = AlarmDetector.from_config(cfg["alarms"])
            if not cfg.get("loop", True):
                break
            log.info("replay_restart")
    except KeyboardInterrupt:
        pass
    finally:
        node.stop()


if __name__ == "__main__":
    main()
