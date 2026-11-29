from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from cloud.report import ReportBuilder
from cloud.storage import Storage
from common.building import load_building
from common.schemas import CloudReport, CloudReportJob, Reading, ResultStatus
from gateway.cloud_jobs import CloudReports
from simulator.dataset import iter_rows
from tests.fakes import FakeNode
from worker.mock_llm import MockLLM

SAMPLE = Path(__file__).parent / "data" / "sample_readings.csv"


def filled_storage(tmp_path) -> Storage:
    storage = Storage(tmp_path / "cloud.db")
    places = load_building().mote_places()
    readings = [
        Reading(mote=row.mote, floor=places[row.mote].floor, room=places[row.mote].room,
                sensor=s, value=v, ts=row.ts)
        for row in iter_rows(SAMPLE) for s, v in row.values.items()
    ]  # fmt: skip
    storage.add_readings(readings)
    return storage


def test_report_is_split_by_floor_and_merged(tmp_path):
    storage = filled_storage(tmp_path)
    llm = MockLLM(distribution="fixed", median_s=0, sleep=lambda s: None)
    with ProcessPoolExecutor(3) as pool:
        report = ReportBuilder(storage, llm, load_building(), pool).build(
            CloudReportJob(date="2004-03-01")
        )
    assert report.status == ResultStatus.DONE
    assert sorted(report.floor_summaries) == ["1", "2", "3"]
    assert "2004-03-01" in report.summary
    assert report.floor_stats["2"]["means"]["temperature"]["n"] > 0
    storage.save_report(report)
    assert storage.reports()[0]["job_id"] == report.job_id


def test_report_for_a_day_without_data_fails_cleanly(tmp_path):
    storage = Storage(tmp_path / "empty.db")
    llm = MockLLM(distribution="fixed", median_s=0, sleep=lambda s: None)
    report = ReportBuilder(storage, llm, load_building(), pool=None).build(
        CloudReportJob(date="2004-03-09")
    )
    assert report.status == ResultStatus.FAILED and "no archived" in report.reason


def test_gateway_limits_pending_cloud_reports():
    node = FakeNode()
    reports = CloudReports(node, max_pending=1)
    reports.start()
    job, _ = reports.request("2004-03-01")
    assert job is not None and node.calls[-1][1] == "cloud/jobs/report"
    assert reports.request("2004-03-02") == (None, "cloud_busy")
    done = CloudReport(job_id=job.job_id, date="2004-03-01", status=ResultStatus.DONE,
                       summary="ok", created_at=job.created_at)  # fmt: skip
    node.deliver("cloud/results/report/+", "cloud/results/report/2004-03-01", done)
    assert reports.pending == {} and reports.latest["2004-03-01"].summary == "ok"
    assert reports.request("2004-03-02")[0] is not None
