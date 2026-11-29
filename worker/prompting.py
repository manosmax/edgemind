"""Build the prompt for a job from the templates in worker/prompts/.

Each task has one template file (<task>.txt) with {placeholders} that are filled
from job.context. A missing placeholder becomes "n/a" instead of crashing, so a
gateway that sends less context still gets an answer. All tasks share system.txt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from common.schemas import Job, Task

PROMPT_DIR = Path(__file__).parent / "prompts"

# Answer length budget per task (tokens). Short answers keep the edge fast.
MAX_TOKENS: dict[str, int] = {
    Task.ALARM_EXPLANATION: 80,
    Task.OPERATOR_QUESTION: 100,
    Task.ROOM_SUMMARY: 80,
    Task.GAP_FILL: 160,
    Task.JSON_EXPORT: 160,
    "floor_summary": 120,
    "building_report": 250,
}


@dataclass
class Prompt:
    """Everything an LLM backend needs. The mock backend also looks at task/context."""

    task: str
    system: str
    user: str
    max_tokens: int
    context: dict[str, Any] = field(default_factory=dict)


class _Defaults(dict):
    def __missing__(self, key):
        return "n/a"


@cache
def load_template(name: str) -> str:
    return (PROMPT_DIR / f"{name}.txt").read_text(encoding="utf-8").strip()


def render(name: str, context: dict[str, Any]) -> Prompt:
    """Fill template `name` (a task name or a cloud step like 'floor_summary')."""
    values = _Defaults({k: _fmt(v) for k, v in context.items()})
    return Prompt(
        task=name,
        system=load_template("system"),
        user=load_template(name).format_map(values),
        max_tokens=MAX_TOKENS.get(name, 120),
        context=context,
    )


def build_prompt(job: Job) -> Prompt:
    return render(job.task.value, job.context)


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, list):
        return "[" + ", ".join("null" if v is None else _fmt(v) for v in value) + "]"
    return str(value)
