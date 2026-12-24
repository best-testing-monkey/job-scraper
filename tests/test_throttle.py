from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from job_scraper.core import throttle
from job_scraper.core.db import JobRepository
from job_scraper.core.models import JobPosting
from job_scraper.core.throttle import RateLimited, SiteLimit
from job_scraper.pipeline import check, run
from job_scraper.sites import base
from job_scraper.sites.base import FetchStrategy, SiteAdapter, fetch_page

TOO_MANY = SimpleNamespace(status=429, headers={}, body=b"slow down", url="https://x.test/")
FINE = SimpleNamespace(status=200, headers={}, body=b"<html/>", url="https://x.test/")


class Time:
    def __init__(self):
        self.moment = datetime(2026, 1, 1, 12)
        self.seconds = 0.0
        self.slept = []

    def now(self):
        return self.moment

    def clock(self):
        return self.seconds

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.seconds += seconds


@pytest.fixture
def repo(tmp_path):
    return JobRepository(str(tmp_path / "t.db"))


def limit_for(repo, time):
    return SiteLimit(repo, "board", now=time.now, clock=time.clock, sleep=time.sleep)


def hit(limit, response=TOO_MANY):
    with pytest.raises(RateLimited):
        limit.after(response)


def test_429_pauses_the_site_and_lowers_its_pace(repo):
    time = Time()
    limit = limit_for(repo, time)
    limit.before()
    limit.before()
    assert time.slept == []  # no limit until the site asks for one
    hit(limit)
    with pytest.raises(RateLimited):
        limit_for(repo, time).before()  # also a later run

    time.moment += timedelta(minutes=15, seconds=1)
    later = limit_for(repo, time)
    later.before()
    later.before()
    assert (later.per_minute, time.slept) == (12, [5.0])

    hit(later)  # again: twice as long, half as fast
    again = limit_for(repo, time)
    assert again.per_minute == 6
    assert again.paused_until() == (time.moment + timedelta(minutes=30)).isoformat()


def test_retry_after_is_obeyed(repo):
    time = Time()
    hit(limit_for(repo, time),
        SimpleNamespace(status=429, headers={"Retry-After": "7200"}))
    assert limit_for(repo, time).paused_until() == "2026-01-01T14:00:00"


def test_429_page_is_never_returned(monkeypatch, repo):
    monkeypatch.setattr(base, "_send", lambda *a, **k: TOO_MANY)
    with pytest.raises(RateLimited):
        fetch_page(FetchStrategy.STATIC, "https://x.test/")
    with throttle.limited(SiteLimit(repo, "board")):
        with pytest.raises(RateLimited):
            fetch_page(FetchStrategy.STATIC, "https://x.test/")


class Board(SiteAdapter):
    site_id = "board"
    base_url = "https://x.test"

    def list_postings(self):
        return []

    def parse_detail(self, stub, page):
        raise AssertionError("nothing is parsed by a check")


def test_check_stops_at_429_and_then_leaves_the_site_alone(monkeypatch, repo, tmp_path):
    for i in "123":
        repo.upsert(JobPosting("board", i, f"https://x.test/jobs/{i}", f"Job {i}", client=i),
                    "2020-01-01T00:00:00")
    asked = []
    replies = iter([FINE, TOO_MANY, FINE])

    def send(strategy, url, **kwargs):
        asked.append(url)
        return SimpleNamespace(**{**vars(next(replies)), "url": url})

    monkeypatch.setattr(base, "_send", send)
    monkeypatch.setattr("job_scraper.pipeline.check_posting", base.check_posting)
    monkeypatch.setattr("job_scraper.pipeline.SITE_REGISTRY", {"board": Board})
    monkeypatch.setattr("job_scraper.pipeline.robots_allowed", lambda url: True)

    first = check(["board"], repo, str(tmp_path))["board"]
    assert len(asked) == 2 and first["rate_limited_until"]
    assert first["expired"] == 0 and "error" not in first
    open_rows = repo.conn.execute(
        "SELECT listing_id FROM jobs WHERE checked_at IS NULL ORDER BY 1").fetchall()
    assert [r[0] for r in open_rows] == ["2", "3"]  # unchanged, to be checked later

    assert run(["board"], repo, str(tmp_path))["board"] == {
        "rate_limited_until": first["rate_limited_until"]}
    assert len(asked) == 2  # not asked at all while paused


def test_check_reports_failed_checks(monkeypatch, repo, tmp_path):
    repo.upsert(JobPosting("board", "1", "https://x.test/jobs/1", "Job"), "2020-01-01T00:00:00")
    monkeypatch.setattr("job_scraper.pipeline.check_posting",
                        lambda *a: ("unknown", "http 403"))
    monkeypatch.setattr("job_scraper.pipeline.SITE_REGISTRY", {"board": Board})
    monkeypatch.setattr("job_scraper.pipeline.robots_allowed", lambda url: True)
    counters = check(["board"], repo, str(tmp_path))["board"]
    assert (counters["check_failed"], counters["failures"]) == (1, {"http 403": 1})


@pytest.mark.parametrize("url, db, jobs", [
    (None, "scraper.db", "jobs/"),
    ("sqlite:///{}/remote.db", "sqlite:///{}/remote.db", "db://jobs"),
])
def test_check_command_knows_where_to_store(monkeypatch, tmp_path, url, db, jobs):
    from job_scraper import cli

    monkeypatch.chdir(tmp_path)
    url, db = url and url.format(tmp_path), db.format(tmp_path)
    args = ["job_scraper", "check"] + (["--database-url", url] if url else [])
    monkeypatch.setattr("sys.argv", args)
    monkeypatch.setattr(cli, "import_local", lambda url: None)
    seen = []
    monkeypatch.setattr(cli, "JobRepository", lambda path: seen.append(path))
    monkeypatch.setattr(cli, "check", lambda ids, repo, jobs_dir, **kw: seen.append(jobs_dir) or {})
    cli.main()
    assert seen == [db, jobs]
    if url:
        monkeypatch.delenv("JOBHUNTER_DATABASE_URL")  # --database-url set it
