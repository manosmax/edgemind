"""Check the LLM output of tasks that must return JSON.

Small models sometimes add text around the JSON or return something invalid.
For gap filling and JSON export we extract and validate the JSON; if that fails we
fall back to a deterministic answer (linear interpolation / values from the
statistics) and mark the result with method="fallback", so it is never silently
wrong.
"""

from __future__ import annotations

import json
import re

from common.schemas import Job, Task
from preprocess.fill import linear_fill

EXPORT_KEYS = {"room", "period", "temperature_avg", "humidity_avg", "light_avg", "status", "note"}


def postprocess(job: Job, raw: str) -> tuple[str, str]:
    """Return (output, method) where method is 'llm' or 'fallback'."""
    raw = raw.strip()
    if job.task == Task.GAP_FILL:
        return _gap_fill(job, raw)
    if job.task == Task.JSON_EXPORT:
        return _export(job, raw)
    return raw, "llm"


def _gap_fill(job: Job, raw: str) -> tuple[str, str]:
    series = job.context.get("series", [])
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    try:
        values = json.loads(match.group(0)) if match else None
        ok = (
            isinstance(values, list)
            and len(values) == len(series)
            and all(isinstance(v, int | float) for v in values)
            # known values must be kept as they were
            and all(s is None or abs(s - v) < 1e-6 for s, v in zip(series, values, strict=True))
        )
    except (json.JSONDecodeError, TypeError):
        ok = False
    if ok:
        return json.dumps([round(float(v), 3) for v in values]), "llm"
    return json.dumps(linear_fill(series)), "fallback"


def _export(job: Job, raw: str) -> tuple[str, str]:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        obj = json.loads(match.group(0)) if match else None
        ok = isinstance(obj, dict) and EXPORT_KEYS <= obj.keys() and _values_match(job, obj)
    except json.JSONDecodeError:
        ok = False
    if ok:
        return json.dumps({k: obj[k] for k in sorted(EXPORT_KEYS)}), "llm"
    c = job.context
    fallback = {
        "room": c.get("room"),
        "period": c.get("period"),
        "temperature_avg": c.get("temperature_mean"),
        "humidity_avg": c.get("humidity_mean"),
        "light_avg": c.get("light_mean"),
        "status": "check" if c.get("anomaly_count") else "ok",
        "note": "generated from statistics (model output was invalid)",
    }
    return json.dumps(fallback), "fallback"


def _values_match(job: Job, obj: dict) -> bool:
    """The model must copy the room and the averages, not invent them."""
    c = job.context
    if "room" in c and obj.get("room") != c["room"]:
        return False
    pairs = [("temperature_avg", "temperature_mean"), ("humidity_avg", "humidity_mean"),
             ("light_avg", "light_mean")]  # fmt: skip
    for key, ctx_key in pairs:
        if ctx_key in c:
            try:
                if abs(float(obj[key]) - float(c[ctx_key])) > 0.051:
                    return False
            except (TypeError, ValueError):
                return False
    return True
