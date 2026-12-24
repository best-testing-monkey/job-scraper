import json
import re
from collections.abc import Sequence

import jobstore
from job_scraper.core.models import JobPosting


class JobRepository:
    """The jobs table, in a local SQLite file or (given a database URL) in the
    shared remote database."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self.remote = "://" in db_path
        self.conn = jobstore.connect(db_path) if self.remote else jobstore.connect_sqlite(db_path)
        # Remote only: {id: (site_id, listing_id, title, client, location)} of
        # non-duplicate rows, so dedup does not download the table per posting.
        self._dedup: dict[int, tuple] | None = None
        self._create_table()

    def _create_table(self) -> None:
        self.conn.ddl("""
            CREATE TABLE IF NOT EXISTS jobs (
                id {pk},
                site_id TEXT NOT NULL,
                listing_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                title TEXT NOT NULL,
                client TEXT, category TEXT, level TEXT, status TEXT,
                location TEXT, hours TEXT, rate TEXT, duration TEXT,
                posted_date TEXT, experience TEXT, skills TEXT,
                description TEXT, scrape_note TEXT,
                extra_fields TEXT,
                content_hash TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                is_stale INTEGER NOT NULL DEFAULT 0,
                stale_since TEXT,
                duplicate_of {bigint} REFERENCES jobs(id),
                checked_at TEXT,
                expired_at TEXT,
                expired_reason TEXT,
                UNIQUE(site_id, listing_id)
            )
        """)
        if "stale_since" not in self.conn.columns("jobs"):
            self.conn.execute("ALTER TABLE jobs ADD COLUMN stale_since TEXT")
        for column in ("checked_at", "expired_at", "expired_reason"):
            if column not in self.conn.columns("jobs"):
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
        self.conn.execute("UPDATE jobs SET duplicate_of = NULL WHERE duplicate_of = id")
        self.conn.ddl("""
            CREATE TABLE IF NOT EXISTS site_limits (
                site_id TEXT PRIMARY KEY,
                per_minute INTEGER,
                paused_until TEXT,
                paused_seconds INTEGER,
                last_429_at TEXT
            )
        """)
        # Listings dropped by the exclusion filter have no jobs row; remembering
        # them keeps their detail page from being fetched on every run.
        self.conn.ddl("""
            CREATE TABLE IF NOT EXISTS excluded (
                site_id TEXT NOT NULL,
                listing_id TEXT NOT NULL,
                excluded_at TEXT NOT NULL,
                UNIQUE(site_id, listing_id)
            )
        """)

    def site_limit(self, site_id: str) -> tuple:
        """(per_minute, paused_until, paused_seconds, last_429_at), Nones if never limited."""
        row = self.conn.execute(
            "SELECT per_minute, paused_until, paused_seconds, last_429_at "
            "FROM site_limits WHERE site_id = ?",
            (site_id,),
        ).fetchone()
        return tuple(row) if row else (None, None, None, None)

    def set_site_limit(
        self, site_id: str, per_minute: int, paused_until: str, paused_seconds: int,
        last_429_at: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO site_limits (site_id, per_minute, paused_until, paused_seconds, "
            "last_429_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(site_id) DO UPDATE SET "
            "per_minute = excluded.per_minute, paused_until = excluded.paused_until, "
            "paused_seconds = excluded.paused_seconds, last_429_at = excluded.last_429_at",
            (site_id, per_minute, paused_until, paused_seconds, last_429_at),
        )

    def known_listings(self, site_id: str) -> dict[str, tuple[str, bool]]:
        """{listing_id: (title, is_duplicate)} of this site's non-stale rows."""
        cursor = self.conn.execute(
            "SELECT listing_id, title, duplicate_of FROM jobs "
            "WHERE site_id = ? AND is_stale = 0",
            (site_id,),
        )
        return {r[0]: (r[1], r[2] is not None) for r in cursor.fetchall()}

    def excluded_listings(self, site_id: str) -> set[str]:
        cursor = self.conn.execute(
            "SELECT listing_id FROM excluded WHERE site_id = ?", (site_id,)
        )
        return {r[0] for r in cursor.fetchall()}

    def add_excluded(self, site_id: str, listing_id: str, seen_at: str) -> None:
        self.conn.execute(
            "INSERT INTO excluded (site_id, listing_id, excluded_at) VALUES (?, ?, ?) "
            "ON CONFLICT(site_id, listing_id) DO NOTHING",
            (site_id, listing_id, seen_at),
        )

    def remove_excluded(self, site_id: str, listing_id: str) -> None:
        self.conn.execute(
            "DELETE FROM excluded WHERE site_id = ? AND listing_id = ?",
            (site_id, listing_id),
        )

    def upsert(self, posting: JobPosting, seen_at: str) -> bool:
        """Insert or update the row for (posting.site_id, posting.listing_id).
        Returns True if this was a new row OR content_hash changed;
        False if nothing about the content changed."""
        content_hash = posting.content_hash()

        row = self.conn.execute(
            "SELECT id, content_hash FROM jobs WHERE site_id = ? AND listing_id = ?",
            (posting.site_id, posting.listing_id),
        ).fetchone()

        if row is None:
            new_id = self.conn.execute(
                """
                INSERT INTO jobs (
                    site_id, listing_id, source_url, title, client, category,
                    level, status, location, hours, rate, duration,
                    posted_date, experience, skills, description, scrape_note,
                    extra_fields, content_hash, first_seen_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    posting.site_id,
                    posting.listing_id,
                    posting.source_url,
                    posting.title,
                    posting.client,
                    posting.category,
                    posting.level,
                    posting.status,
                    posting.location,
                    posting.hours,
                    posting.rate,
                    posting.duration,
                    posting.posted_date,
                    posting.experience,
                    json.dumps(posting.skills),
                    posting.description,
                    posting.scrape_note,
                    json.dumps(posting.extra_fields),
                    content_hash,
                    seen_at,
                    seen_at,
                ),
            ).fetchone()[0]
            self._remember(new_id, posting)
            return True

        existing_id, existing_hash = row
        if content_hash != existing_hash:
            self.conn.execute(
                """
                UPDATE jobs
                SET source_url = ?, title = ?, client = ?, category = ?,
                    level = ?, status = ?, location = ?, hours = ?, rate = ?,
                    duration = ?, posted_date = ?, experience = ?, skills = ?,
                    description = ?, scrape_note = ?, extra_fields = ?,
                    content_hash = ?, last_seen_at = ?, is_stale = 0,
                    stale_since = NULL
                WHERE site_id = ? AND listing_id = ?
                """,
                (
                    posting.source_url,
                    posting.title,
                    posting.client,
                    posting.category,
                    posting.level,
                    posting.status,
                    posting.location,
                    posting.hours,
                    posting.rate,
                    posting.duration,
                    posting.posted_date,
                    posting.experience,
                    json.dumps(posting.skills),
                    posting.description,
                    posting.scrape_note,
                    json.dumps(posting.extra_fields),
                    content_hash,
                    seen_at,
                    posting.site_id,
                    posting.listing_id,
                ),
            )
            if self._dedup is not None and existing_id in self._dedup:
                self._remember(existing_id, posting)
            return True

        self.conn.execute(
            "UPDATE jobs SET last_seen_at = ?, is_stale = 0, stale_since = NULL WHERE id = ?",
            (seen_at, existing_id),
        )
        return False

    def mark_stale_not_seen_since(
        self, site_id: str, run_started_at: str, stale_on: str | None = None
    ) -> int:
        """Set is_stale=1 for every row of this site_id whose last_seen_at
        is earlier than run_started_at. If stale_on is given, also set
        stale_since (never overwriting an existing date).
        Returns the number of rows updated."""
        if stale_on is None:
            cursor = self.conn.execute(
                "UPDATE jobs SET is_stale = 1 WHERE site_id = ? AND last_seen_at < ?",
                (site_id, run_started_at),
            )
        else:
            cursor = self.conn.execute(
                "UPDATE jobs SET is_stale = 1, stale_since = COALESCE(stale_since, ?) "
                "WHERE site_id = ? AND last_seen_at < ?",
                (stale_on, site_id, run_started_at),
            )
        return cursor.rowcount

    def list_newly_stale(self, site_id: str, run_started_at: str) -> list[tuple[str, str]]:
        """(listing_id, title) of live, non-duplicate rows not seen since run_started_at."""
        cursor = self.conn.execute(
            "SELECT listing_id, title FROM jobs WHERE site_id = ? AND is_stale = 0 "
            "AND last_seen_at < ? AND duplicate_of IS NULL ORDER BY listing_id",
            (site_id, run_started_at),
        )
        return [(r[0], r[1]) for r in cursor.fetchall()]

    def list_stale_state(self) -> list[tuple[str, str, str, int, str | None]]:
        """(site_id, listing_id, title, is_stale, stale_since) for non-duplicate rows."""
        cursor = self.conn.execute(
            "SELECT site_id, listing_id, title, is_stale, stale_since FROM jobs "
            "WHERE duplicate_of IS NULL ORDER BY site_id, listing_id"
        )
        return [tuple(r) for r in cursor.fetchall()]

    def set_stale_state(
        self, site_id: str, listing_id: str, is_stale: int, stale_since: str | None
    ) -> None:
        self.conn.execute(
            "UPDATE jobs SET is_stale = ?, stale_since = ? WHERE site_id = ? AND listing_id = ?",
            (is_stale, stale_since, site_id, listing_id),
        )

    def set_stale_since(self, site_id: str, listing_id: str, stale_since: str | None) -> None:
        self.conn.execute(
            "UPDATE jobs SET stale_since = ? WHERE site_id = ? AND listing_id = ?",
            (stale_since, site_id, listing_id),
        )

    def touch_seen(self, site_id: str, listing_ids: Sequence[str], seen_at: str) -> int:
        """Update last_seen_at for the given listing_ids without changing is_stale,
        stale_since or any content. Returns the number of rows updated."""
        if not listing_ids:
            return 0
        params = [(seen_at, site_id, lid) for lid in listing_ids]
        cursor = self.conn.executemany(
            "UPDATE jobs SET last_seen_at = ? WHERE site_id = ? AND listing_id = ?",
            params,
        )
        return cursor.rowcount

    def find_duplicate(
        self,
        title: str,
        client: str | None,
        location: str | None,
        site_id: str | None = None,
        listing_id: str | None = None,
    ) -> int | None:
        """Case-insensitive, whitespace-normalized match against existing rows'
        (title, client, location). Returns the matching row's id, or None if no match.
        Rows that are themselves duplicates (duplicate_of IS NOT NULL) are not matched against.
        The row with the given (site_id, listing_id) is never returned."""
        normalized_title = self._normalize_string(title)
        normalized_client = self._normalize_string(client) if client else None
        normalized_location = self._normalize_string(location) if location else None

        if self.remote:
            if self._dedup is None:
                self._dedup = {
                    r[0]: tuple(r[1:])
                    for r in self.conn.execute(
                        "SELECT id, site_id, listing_id, title, client, location "
                        "FROM jobs WHERE duplicate_of IS NULL ORDER BY id"
                    )
                }
            rows = [
                (row_id, *row[2:])
                for row_id, row in self._dedup.items()
                if row[:2] != (site_id, listing_id)
            ]
        else:
            eq = self.conn.null_safe_eq
            rows = self.conn.execute(
                "SELECT id, title, client, location FROM jobs WHERE duplicate_of IS NULL "
                f"AND NOT (site_id {eq} ? AND listing_id {eq} ?)",
                (site_id, listing_id),
            ).fetchall()

        for row_id, row_title, row_client, row_location in rows:
            row_norm_title = self._normalize_string(row_title)
            row_norm_client = self._normalize_string(row_client) if row_client else None
            row_norm_location = self._normalize_string(row_location) if row_location else None

            if (
                row_norm_title == normalized_title
                and row_norm_client == normalized_client
                and row_norm_location == normalized_location
            ):
                return row_id

        return None

    def set_duplicate_of(self, site_id: str, listing_id: str, original_id: int) -> None:
        """Set duplicate_of on the row identified by (site_id, listing_id)."""
        self.conn.execute(
            "UPDATE jobs SET duplicate_of = ? WHERE site_id = ? AND listing_id = ?",
            (original_id, site_id, listing_id),
        )
        if self._dedup is not None:
            for row_id, row in list(self._dedup.items()):
                if row[:2] == (site_id, listing_id):
                    del self._dedup[row_id]

    def _remember(self, row_id: int, posting: JobPosting) -> None:
        if self._dedup is not None:
            self._dedup[row_id] = (
                posting.site_id, posting.listing_id, posting.title,
                posting.client, posting.location,
            )

    def due_for_check(self, site_id: str, checked_before: str, stale_from: str) -> list[tuple[str, str, str]]:
        """(listing_id, title, source_url) of open postings whose detail page was
        last fetched at or before checked_before. Open: not expired, not a
        duplicate, and not delisted before stale_from."""
        cursor = self.conn.execute(
            "SELECT listing_id, title, source_url FROM jobs WHERE site_id = ? "
            "AND expired_at IS NULL AND duplicate_of IS NULL "
            "AND (is_stale = 0 OR stale_since >= ?) "
            "AND COALESCE(checked_at, first_seen_at) <= ? ORDER BY listing_id",
            (site_id, stale_from, checked_before),
        )
        return [(r[0], r[1], r[2]) for r in cursor.fetchall()]

    def title_of(self, site_id: str, listing_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT title FROM jobs WHERE site_id = ? AND listing_id = ? AND duplicate_of IS NULL",
            (site_id, listing_id),
        ).fetchone()
        return row[0] if row else None

    def mark_checked(self, site_id: str, listing_id: str, checked_at: str) -> None:
        """The detail page was fetched and the posting is open."""
        self.conn.execute(
            "UPDATE jobs SET checked_at = ?, expired_at = NULL, expired_reason = NULL "
            "WHERE site_id = ? AND listing_id = ?",
            (checked_at, site_id, listing_id),
        )

    def mark_expired(
        self, site_id: str, listing_id: str, checked_at: str, expired_at: str, reason: str
    ) -> None:
        self.conn.execute(
            "UPDATE jobs SET checked_at = ?, expired_at = COALESCE(expired_at, ?), "
            "expired_reason = ? WHERE site_id = ? AND listing_id = ?",
            (checked_at, expired_at, reason, site_id, listing_id),
        )

    def list_expired(self) -> list[tuple[str, str, str, str, str]]:
        """(site_id, listing_id, title, expired_at, expired_reason)."""
        cursor = self.conn.execute(
            "SELECT site_id, listing_id, title, expired_at, expired_reason FROM jobs "
            "WHERE expired_at IS NOT NULL AND duplicate_of IS NULL ORDER BY site_id, listing_id"
        )
        return [tuple(r) for r in cursor.fetchall()]

    def site_rows(self, site_id: str) -> list:
        return self.conn.execute(
            "SELECT listing_id, title, source_url, last_seen_at, duplicate_of, is_stale, "
            "stale_since FROM jobs WHERE site_id = ?",
            (site_id,),
        ).fetchall()

    @staticmethod
    def _normalize_string(s: str | None) -> str | None:
        """Normalize a string: lowercase and collapse multiple spaces."""
        if s is None:
            return None
        s = s.lower()
        s = re.sub(r"\s+", " ", s).strip()
        return s
