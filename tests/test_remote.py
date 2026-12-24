"""The scraper against a shared database instead of local files."""

import sys
from pathlib import Path

import pytest

import jobstore
from job_scraper.core.db import JobRepository
from job_scraper.core.import_local import import_local
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.stale_sync import sync_stale_markers
from job_scraper.pipeline import run_site

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jobstore" / "tests"))
from conftest import url  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.enable_socket


def posting(listing_id, title="Tester", **kw):
    return JobPosting("pro_act", listing_id, f"https://x/{listing_id}", title, **kw)


class Adapter:
    site_id = "pro_act"
    fetch_strategy = None
    raw_format = "html"
    screenshot_selector = None
    recheck_expiry = False
    partial_listing = False

    def expiry_of(self, listing_id):
        return None

    def __init__(self, ids):
        self.ids = ids

    def list_postings(self):
        return [ListingStub(i, f"https://x/{i}", f"Job {i}") for i in self.ids]

    def gone_check(self, listing_id=""):
        return None

    def parse_detail(self, stub, page):
        return posting(stub.listing_id, stub.title, client="C")


def test_pipeline_writes_only_to_the_database(url, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("job_scraper.pipeline.fetch_page", lambda *a, **k: b"<html/>")
    repo = JobRepository(url)
    first = run_site(Adapter(["1", "2"]), repo, "db://jobs", "2026-01-01T00:00:00",
                     raw_dir="db://raw", today="2026-01-01")
    assert first["written"] == 2
    assert {p.name for p in jobstore.path("db://jobs").glob("*.md")} == {
        "pro_act-1-job-1.md", "pro_act-2-job-2.md"}
    assert (jobstore.path("db://raw/pro_act/pro_act-1-job-1.html")).read_bytes() == b"<html/>"

    second = run_site(Adapter(["1"]), repo, "db://jobs", "2026-01-02T00:00:00", today="2026-01-02")
    assert (second["written"], second["newly_stale"]) == (0, 1)
    assert "- Stale since: 2026-01-02" in jobstore.path("db://jobs/pro_act-2-job-2.md").read_text()
    assert sync_stale_markers(repo, "db://jobs", "2026-01-03")["missing_md"] == 0
    assert not list(tmp_path.glob("jobs")) and not list(tmp_path.glob("raw"))


def test_remote_dedup_matches_within_a_run(url):
    repo = JobRepository(url)
    assert repo.find_duplicate("Tester", None, None, "pro_act", "1") is None
    repo.upsert(posting("1"), "t1")
    original = repo.find_duplicate("  TESTER ", None, None, "pro_act", "2")
    assert original is not None
    assert repo.find_duplicate("Tester", None, None, "pro_act", "1") is None
    repo.upsert(posting("2"), "t1")
    repo.set_duplicate_of("pro_act", "2", original)
    assert repo.find_duplicate("Tester", None, None, "pro_act", "1") is None


def test_import_local(url, tmp_path):
    local = JobRepository(str(tmp_path / "scraper.db"))
    local.upsert(posting("1"), "2026-01-01")
    local.upsert(posting("2"), "2026-01-01")
    local.set_duplicate_of("pro_act", "2", 1)
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "pro_act-1-tester.md").write_text("# Tester")
    (tmp_path / "raw" / "pro_act").mkdir(parents=True)
    (tmp_path / "raw" / "pro_act" / "pro_act-1-tester.html").write_bytes(b"<html/>")

    remote = JobRepository(url)
    remote.upsert(posting("0", "Other"), "2025-01-01")  # shifts the ids
    import_local(url, tmp_path, log=lambda m: None)
    import_local(url, tmp_path, log=lambda m: None)
    rows = {r["listing_id"]: r for r in remote.conn.execute("SELECT * FROM jobs")}
    assert set(rows) == {"0", "1", "2"}
    assert rows["2"]["duplicate_of"] == rows["1"]["id"]
    assert jobstore.path("db://jobs/pro_act-1-tester.md").read_text() == "# Tester"
    assert jobstore.path("db://raw/pro_act/pro_act-1-tester.html").read_bytes() == b"<html/>"


def test_expiry_line_is_listed_in_one_query(url):
    path = jobstore.path("db://jobs/a.md")
    path.write_text("# A\n\n- Expired: 2026-01-02 (http 404)\n\n## Description\n\nx")
    jobstore.path("db://jobs/b.md").write_text("# B\n\n## Description\n\n- Expired: 2026-01-02 (no)")
    assert jobstore.files.expired_values("jobs") == {"a.md": "2026-01-02 (http 404)"}


def test_site_limit_is_kept(url):
    repo = JobRepository(url)
    assert repo.site_limit("s") == (None, None, None, None)
    repo.set_site_limit("s", 12, "2026-01-01T13:00:00", 3600, "2026-01-01T12:00:00")
    repo.set_site_limit("s", 6, "2026-01-02T13:00:00", 7200, "2026-01-02T12:00:00")
    assert JobRepository(url).site_limit("s") == (
        6, "2026-01-02T13:00:00", 7200, "2026-01-02T12:00:00")
