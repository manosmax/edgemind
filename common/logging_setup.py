"""One log format for every component, so the demo logs are easy to follow.

Example line:
    12:03:41.207 gateway    INFO  release job=a3f2c1d0 class=high inflight=2/3

Messages are an event name followed by key=value pairs (see `kv`).
"""

import logging
import os
import sys

FORMAT = "%(asctime)s.%(msecs)03d %(name)-10s %(levelname)-5s %(message)s"
DATEFMT = "%H:%M:%S"


def setup_logging(level: str | None = None) -> None:
    """Configure the root logger once. Level comes from LOG_LEVEL (default INFO)."""
    level = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(FORMAT, DATEFMT))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Library loggers are noisy at INFO; keep them quiet.
    for name in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(name).setLevel(logging.WARNING)


def kv(event: str, **fields) -> str:
    """Format 'event key=value key=value'. Floats get 2 decimals, None is skipped."""
    parts = [event]
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, float):
            value = f"{value:.2f}"
        parts.append(f"{key}={value}")
    return " ".join(parts)
