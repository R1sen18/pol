from polscan.config import Settings


def test_defaults():
    s = Settings(_env_file=None)
    assert s.ingest_overlap_seconds == 300
    assert s.ingest_page_limit == 1000
    assert s.data_api_base.endswith("/v2")
    assert s.retention_months is None
    assert s.web_host == "127.0.0.1"


def test_env_override(monkeypatch):
    monkeypatch.setenv("POLSCAN_INGEST_POLL_SECONDS", "5")
    assert Settings(_env_file=None).ingest_poll_seconds == 5
