from types import SimpleNamespace

import pytest

from job_scraper.core.db import JobRepository
from job_scraper.core.gone import GoneCheck, gone_reason
from job_scraper.core.models import JobPosting, ListingStub
from job_scraper.core.stale_sync import sync_stale_markers
from job_scraper.pipeline import run_site
from job_scraper.sites import base
from job_scraper.sites.base import FetchStrategy, SiteAdapter, check_posting
from job_scraper.sites.working_nomads import WorkingNomadsAdapter

NOTICE = (b'<div class="jd-expired-notice"><strong>The job listing has expired. '
          b'Unfortunately, the hiring company is no longer accepting new applications.'
          b'</strong></div>')
LIVE = b'<div class="jd-description">Our old certificate has expired; renew it.</div>'
CHECK = GoneCheck("7", ("/jobs",), (), ("div.jd-expired-notice",))


def response(status=200, body=LIVE, url="https://x.test/jobs/a-job"):
    return SimpleNamespace(status=status, body=body, url=url)


def test_notice_element_counts_and_the_word_alone_does_not():
    url = "https://x.test/jobs/a-job"
    assert gone_reason(200, url, url, NOTICE, CHECK) == "notice 'The job listing has expired'"
    assert gone_reason(200, url, url, LIVE, CHECK) is None


@pytest.mark.parametrize("given, state", [
    (response(), "live"),
    (response(404), "gone"),
    (response(410), "gone"),
    (response(body=NOTICE), "gone"),
    (response(url="https://x.test/jobs"), "gone"),
    (response(403), "unknown"),
    (response(503, url="https://x.test/"), "unknown"),
    (response(body=b"<title>Just a moment...</title>"), "unknown"),
    (TimeoutError("slow"), "unknown"),
])
def test_check_posting(monkeypatch, given, state):
    def get(*args, **kwargs):
        if isinstance(given, Exception):
            raise given
        return given

    monkeypatch.setattr(base, "_get", get)
    assert check_posting(FetchStrategy.STATIC, "https://x.test/jobs/a-job", CHECK)[0] == state


class Board(SiteAdapter):
    site_id = "board"
    base_url = "https://x.test"

    def __init__(self, ids):
        self.ids = ids

    def list_postings(self):
        return [ListingStub(i, f"https://x.test/jobs/{i}", f"Job {i}") for i in self.ids]

    def parse_detail(self, stub, page):
        return JobPosting("board", stub.listing_id, stub.detail_url, stub.title,
                          client=stub.listing_id)


@pytest.fixture
def board(tmp_path, monkeypatch):
    """Stored postings, and `scrape(when, states)` to scrape them again."""
    repo = JobRepository(str(tmp_path / "t.db"))
    jobs = tmp_path / "jobs"
    checked = []
    states = {}
    monkeypatch.setattr("job_scraper.pipeline.fetch_page", lambda *a, **k: b"<html/>")

    def check(strategy, url, gone_check):
        checked.append(url.rsplit("/", 1)[1])
        return states.get(checked[-1], ("live", None))

    monkeypatch.setattr("job_scraper.pipeline.check_posting", check)

    def scrape(ids, when):
        checked.clear()
        return run_site(Board(ids), repo, str(jobs), f"{when}:00", today=when[:10])

    def markdown(listing_id):
        return (jobs / f"board-{listing_id}-job-{listing_id}.md").read_text()

    def row(listing_id):
        return tuple(repo.conn.execute(
            "SELECT checked_at, expired_at, expired_reason FROM jobs WHERE listing_id = ?",
            (listing_id,)).fetchone())

    return SimpleNamespace(repo=repo, jobs=jobs, scrape=scrape, checked=checked,
                           states=states, markdown=markdown, row=row)


def test_rechecks_only_after_24_hours(board):
    board.scrape(["1"], "2026-01-01T12:00")
    assert board.scrape(["1"], "2026-01-02T11:59")["rechecked"] == 0
    assert board.scrape(["1"], "2026-01-02T12:00")["rechecked"] == 1
    assert board.scrape(["1"], "2026-01-02T13:00")["rechecked"] == 0


def test_expired_posting_still_listed_is_marked_once(board):
    board.scrape(["1", "2"], "2026-01-01T12:00")
    board.states["1"] = ("gone", "notice 'The job listing has expired'")
    counters = board.scrape(["1", "2"], "2026-01-03T12:00")
    assert counters["expired"] == 1
    assert board.row("1")[1:] == ("2026-01-03", "notice 'The job listing has expired'")
    assert "- Expired: 2026-01-03 (notice 'The job listing has expired')" in board.markdown("1")
    assert "- Expired:" not in board.markdown("2")
    board.scrape(["1", "2"], "2026-01-05T12:00")
    assert board.checked == ["2"]


def test_failed_check_changes_nothing(board):
    board.scrape(["1"], "2026-01-01T12:00")
    before = board.row("1"), board.markdown("1")
    board.states["1"] = ("unknown", "timeout")
    assert board.scrape(["1"], "2026-01-03T12:00")["check_failed"] == 1
    assert (board.row("1"), board.markdown("1")) == before


def test_mass_404_is_not_believed_but_notices_are(board):
    ids = [str(i) for i in range(10, 22)]
    board.scrape(ids, "2026-01-01T12:00")
    board.states.update({i: ("gone", "http 404") for i in ids[:-1]})
    board.states[ids[-1]] = ("gone", "notice 'over'")
    counters = board.scrape(ids, "2026-01-03T12:00")
    assert (counters["expired"], counters["expired_suppressed"]) == (1, 11)


def test_stale_sync_restores_the_line(board):
    board.scrape(["1"], "2026-01-01T12:00")
    board.states["1"] = ("gone", "http 404")
    board.scrape(["1"], "2026-01-03T12:00")
    path = board.jobs / "board-1-job-1.md"
    path.write_text(path.read_text().replace("\n- Expired: 2026-01-03 (http 404)", ""))
    assert sync_stale_markers(board.repo, str(board.jobs), "2026-01-04")["expired_written"] == 1
    assert "- Expired: 2026-01-03 (http 404)" in path.read_text()


def test_new_working_nomads_listing_already_expired_is_not_stored(tmp_path, monkeypatch):
    # The API still lists it and its link leads off-site; only the human page knows.
    human = "https://www.workingnomads.com/jobs/qa-engineer-acme"
    page = f'<link rel="canonical" href="{human}">'.encode() + NOTICE
    api = (b'[{"url": "https://www.workingnomads.com/job/go/5/", "title": "QA Engineer",'
           b' "company_name": "Acme", "description": "x"}]')

    def fetch(strategy, url, **kwargs):
        return api if "exposed_jobs" in url else page if url == human else b"<html/>"

    monkeypatch.setattr("job_scraper.pipeline.fetch_page", fetch)
    monkeypatch.setattr("job_scraper.sites.working_nomads.fetch_page", fetch)
    repo = JobRepository(str(tmp_path / "t.db"))
    counters = run_site(WorkingNomadsAdapter(), repo, str(tmp_path / "jobs"),
                        "2026-01-01T12:00:00", today="2026-01-01")
    assert counters["written"] == 0
    assert repo.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
