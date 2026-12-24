import pytest


@pytest.fixture(autouse=True)
def no_remote_database(monkeypatch):
    """Tests must never touch a database configured in the caller's shell."""
    monkeypatch.delenv("JOBHUNTER_DATABASE_URL", raising=False)


@pytest.fixture(autouse=True)
def no_real_rechecks(monkeypatch):
    """Tests that move the clock must not fetch their made-up stored postings."""
    monkeypatch.setattr("job_scraper.pipeline.check_posting",
                        lambda *a, **k: ("unknown", "not stubbed"))
