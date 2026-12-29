"""One-time import of this machine's scraper data into the remote database."""

from pathlib import Path

from jobstore import importer

from job_scraper.core.db import JobRepository

_COLUMNS = (
    "site_id", "listing_id", "source_url", "title", "client", "category", "level",
    "status", "location", "hours", "rate", "duration", "posted_date", "experience",
    "skills", "description", "scrape_note", "extra_fields", "content_hash",
    "first_seen_at", "last_seen_at", "is_stale", "stale_since",
    "checked_at", "expired_at", "expired_reason", "city", "country", "timezone", "workplace",
)


def _import_jobs(repo: JobRepository, db_file: Path, log) -> None:
    db = repo.conn
    if not db_file.is_file() or importer.done(db, db_file):
        return
    rows = importer.read_sqlite(db_file, "SELECT * FROM jobs ORDER BY id")
    seen = {
        (r[0], r[1]): r[2]
        for r in db.execute("SELECT site_id, listing_id, last_seen_at FROM jobs")
    }
    # Missing rows are added; a row seen more recently here replaces the remote one.
    newer = [
        r for r in rows
        if (r["site_id"], r["listing_id"]) not in seen
        or r["last_seen_at"] > seen[(r["site_id"], r["listing_id"])]
    ]
    updates = ", ".join(f"{c} = excluded.{c}" for c in _COLUMNS[2:])
    db.executemany(
        f"INSERT INTO jobs ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))}) "
        f"ON CONFLICT (site_id, listing_id) DO UPDATE SET {updates}",
        [tuple(r.get(c) for c in _COLUMNS) for r in newer],
    )
    # Row ids differ between databases: remap duplicate_of through the keys.
    ids = {(r[1], r[2]): r[0] for r in db.execute("SELECT id, site_id, listing_id FROM jobs")}
    by_local_id = {r["id"]: (r["site_id"], r["listing_id"]) for r in rows}
    db.executemany(
        "UPDATE jobs SET duplicate_of = ? WHERE id = ?",
        [
            (ids[by_local_id[r["duplicate_of"]]], ids[(r["site_id"], r["listing_id"])])
            for r in newer
            if r["duplicate_of"] in by_local_id and r["duplicate_of"] != r["id"]
        ],
    )
    importer.mark(db, db_file)
    log(f"import: {len(newer)} of {len(rows)} job rows from {db_file}")


def import_local(url: str, root: str | Path = ".", log=print) -> None:
    """Import scraper.db, jobs/, screenshots/ and raw/ found under root."""
    root = Path(root)
    repo = JobRepository(url)
    importer.ensure_schema(repo.conn)
    _import_jobs(repo, root / "scraper.db", log)
    importer.import_files(repo.conn, "jobs", root / "jobs", "*.md", log)
    importer.import_files(repo.conn, "screenshots", root / "screenshots", "*.png", log)
    importer.import_files(repo.conn, "raw", root / "raw", "*/*", log)
