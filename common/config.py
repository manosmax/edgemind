"""Configuration helpers: YAML files under config/ and MQTT settings from env vars."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"


def load_yaml(path: str | Path) -> dict:
    """Load a YAML file. Relative paths are resolved against the repository root."""
    path = Path(path)
    if not path.is_absolute():
        path = REPO_ROOT / path
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class MqttSettings:
    """How to reach the broker. TLS is used when `ca` is set (from M8 on)."""

    host: str = "localhost"
    port: int = 1883
    keepalive: int = 5  # seconds; the Last Will fires ~1.5x this after a device vanishes
    ca: str | None = None  # CA certificate (enables TLS)
    cert: str | None = None  # client certificate (mutual TLS)
    key: str | None = None  # client private key
    username: str | None = None
    password: str | None = None

    @classmethod
    def from_env(cls, prefix: str = "MQTT_") -> MqttSettings:
        """Read MQTT_HOST, MQTT_PORT, MQTT_KEEPALIVE, MQTT_CA, MQTT_CERT, MQTT_KEY, ..."""

        def get(name: str) -> str | None:
            return os.environ.get(prefix + name) or None

        return cls(
            host=get("HOST") or cls.host,
            port=int(get("PORT") or cls.port),
            keepalive=int(get("KEEPALIVE") or cls.keepalive),
            ca=get("CA"),
            cert=get("CERT"),
            key=get("KEY"),
            username=get("USERNAME"),
            password=get("PASSWORD"),
        )
