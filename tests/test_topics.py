from common import topics
from common.mqtt import strip_share, topic_matches


def test_topic_builders():
    assert topics.telemetry("1", "1-A", "temperature") == "telemetry/1/1-A/temperature"
    assert topics.job("high") == "jobs/high"
    assert topics.result("abc") == "results/abc"
    assert topics.worker_status("pi1") == "workers/pi1/status"


def test_shared_subscription_matches_plain_topic():
    assert strip_share(topics.JOBS_SHARED) == "jobs/+"
    assert topic_matches(topics.JOBS_SHARED, "jobs/low")
    assert not topic_matches(topics.JOBS_SHARED, "results/abc")
    assert topic_matches(topics.WORKER_STATUS_ALL, "workers/jetson/status")
