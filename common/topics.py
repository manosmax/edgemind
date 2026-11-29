"""All MQTT topic names in one place (see docs/topics.md)."""

from common.schemas import Priority

# Workers join one shared subscription group. The broker gives each job on
# jobs/high, jobs/medium or jobs/low to exactly ONE member of the group.
# One filter (jobs/+) instead of one per class: the broker round-robins per
# filter, so a single filter keeps the rotation fair across all classes.
SHARED_GROUP = "workers"
JOBS_ALL = "jobs/+"
JOBS_SHARED = f"$share/{SHARED_GROUP}/{JOBS_ALL}"

TELEMETRY_ALL = "telemetry/#"
ALARMS_ALL = "alarms/+"
RESULTS_ALL = "results/+"
WORKER_STATUS_ALL = "workers/+/status"
GATEWAY_STATUS = "gateway/status"

CLOUD_REPORT_JOB = "cloud/jobs/report"
CLOUD_REPORT_RESULTS_ALL = "cloud/results/report/+"


def telemetry(floor: str, room: str, sensor: str) -> str:
    return f"telemetry/{floor}/{room}/{sensor}"


def alarm(room: str) -> str:
    return f"alarms/{room}"


def job(priority: Priority | str) -> str:
    return f"jobs/{Priority(priority).value}"


def result(job_id: str) -> str:
    return f"results/{job_id}"


def worker_status(worker_id: str) -> str:
    return f"workers/{worker_id}/status"


def cloud_report_result(date: str) -> str:
    return f"cloud/results/report/{date}"
