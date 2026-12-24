import pytest
from job_scraper.core.filters import apply_dedup
from job_scraper.core.models import JobPosting
from job_scraper.core.db import JobRepository


class TestApplyDedup:
    def test_apply_dedup_finds_existing_match(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        existing_posting = JobPosting(
            site_id="site1",
            listing_id="existing1",
            source_url="http://test.com/1",
            title="Senior Tester",
            client="Acme BV",
            location="Den Haag",
            description="Test job",
        )
        repo.upsert(existing_posting, "2025-01-01T00:00:00Z")

        new_posting = JobPosting(
            site_id="site2",
            listing_id="new1",
            source_url="http://test.com/2",
            title="  SENIOR   tester ",
            client="acme bv",
            location="den haag",
            description="Another test job",
        )

        result_posting, duplicate_id = apply_dedup(new_posting, repo)

        assert result_posting is new_posting
        assert duplicate_id is not None
        assert duplicate_id == 1

    def test_apply_dedup_no_match(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        existing_posting = JobPosting(
            site_id="site1",
            listing_id="existing1",
            source_url="http://test.com/1",
            title="Senior Tester",
            client="Acme BV",
            location="Den Haag",
            description="Test job",
        )
        repo.upsert(existing_posting, "2025-01-01T00:00:00Z")

        new_posting = JobPosting(
            site_id="site2",
            listing_id="new1",
            source_url="http://test.com/2",
            title="Junior Developer",
            client="Different Company",
            location="Amsterdam",
            description="A different job",
        )

        result_posting, duplicate_id = apply_dedup(new_posting, repo)

        assert result_posting is new_posting
        assert duplicate_id is None

    def test_apply_dedup_empty_database(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        posting = JobPosting(
            site_id="site1",
            listing_id="new1",
            source_url="http://test.com/1",
            title="Senior Tester",
            client="Acme BV",
            location="Den Haag",
            description="Test job",
        )

        result_posting, duplicate_id = apply_dedup(posting, repo)

        assert result_posting is posting
        assert duplicate_id is None

    def test_apply_dedup_whitespace_normalization(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        existing_posting = JobPosting(
            site_id="site1",
            listing_id="existing1",
            source_url="http://test.com/1",
            title="Test    Job",
            client="Company  Name",
            location="City",
            description="Test job",
        )
        repo.upsert(existing_posting, "2025-01-01T00:00:00Z")

        new_posting = JobPosting(
            site_id="site2",
            listing_id="new1",
            source_url="http://test.com/2",
            title="   test   job   ",
            client="   company   name   ",
            location="   city   ",
            description="Another test job",
        )

        result_posting, duplicate_id = apply_dedup(new_posting, repo)

        assert duplicate_id is not None
        assert duplicate_id == 1

    def test_apply_dedup_null_client_location(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        existing_posting = JobPosting(
            site_id="site1",
            listing_id="existing1",
            source_url="http://test.com/1",
            title="Senior Tester",
            client=None,
            location=None,
            description="Test job",
        )
        repo.upsert(existing_posting, "2025-01-01T00:00:00Z")

        new_posting = JobPosting(
            site_id="site2",
            listing_id="new1",
            source_url="http://test.com/2",
            title="  SENIOR   tester ",
            client=None,
            location=None,
            description="Another test job",
        )

        result_posting, duplicate_id = apply_dedup(new_posting, repo)

        assert duplicate_id is not None
        assert duplicate_id == 1

    def test_apply_dedup_returns_original_posting(self, tmp_path) -> None:
        db_path = str(tmp_path / "test.db")
        repo = JobRepository(db_path)

        posting = JobPosting(
            site_id="site1",
            listing_id="new1",
            source_url="http://test.com/1",
            title="Senior Tester",
            client="Acme BV",
            location="Den Haag",
            description="Test job",
        )

        result_posting, _ = apply_dedup(posting, repo)

        assert result_posting is posting
