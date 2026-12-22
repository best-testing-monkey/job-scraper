"""Helpers for the one-time import of local data into the database.

Each tool imports its own data. Nothing local is changed or deleted. A marker
per (host, source) stops repeats; an interrupted import is simply run again.
"""

import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from jobstore import files

BATCH_FILES = 50
BATCH_BYTES = 8_000_000


def host() -> str:
    return socket.gethostname()


def read_sqlite(db_file: Path, query: str) -> list[dict]:
    """Rows of a local SQLite file, opened read-only. No schema migration runs,
    so older files may lack columns: use row.get()."""
    conn = sqlite3.connect(Path(db_file).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(query)]
    finally:
        conn.close()


def ensure_schema(db) -> None:
    files.ensure_schema(db)
    db.ddl(
        "CREATE TABLE IF NOT EXISTS imports (host TEXT NOT NULL, source TEXT NOT NULL, "
        "imported_at TEXT NOT NULL, PRIMARY KEY (host, source))"
    )
    db.ddl(
        "CREATE TABLE IF NOT EXISTS imported_paths (host TEXT NOT NULL, "
        "local_path TEXT NOT NULL, ref TEXT NOT NULL, PRIMARY KEY (host, local_path))"
    )


def done(db, source: Path) -> bool:
    return db.execute(
        "SELECT 1 FROM imports WHERE host = ? AND source = ?",
        (host(), str(Path(source).resolve())),
    ).fetchone() is not None


def mark(db, source: Path) -> None:
    db.execute(
        "INSERT INTO imports (host, source, imported_at) VALUES (?, ?, ?) "
        "ON CONFLICT (host, source) DO UPDATE SET imported_at = excluded.imported_at",
        (host(), str(Path(source).resolve()), datetime.now(timezone.utc).isoformat()),
    )


def record_paths(db, pairs: list[tuple[str, str]]) -> None:
    """Remember which database reference each local file became."""
    db.executemany(
        "INSERT INTO imported_paths (host, local_path, ref) VALUES (?, ?, ?) "
        "ON CONFLICT (host, local_path) DO UPDATE SET ref = excluded.ref",
        [(host(), local, ref) for local, ref in pairs],
    )


def imported_paths(db) -> dict[str, str]:
    rows = db.execute("SELECT local_path, ref FROM imported_paths WHERE host = ?", (host(),))
    return {r[0]: r[1] for r in rows}


def import_files(db, kind: str, folder: Path, pattern: str = "*", log=print) -> int:
    """Upload folder/pattern as db://<kind>/<relative name>, keeping mtimes.

    A file already in the database with the same or a newer mtime is left
    alone, so this is safe to repeat and to run from a second machine.
    """
    folder = Path(folder)
    if not folder.is_dir() or done(db, folder):
        return 0
    have = files.mtimes(kind)
    batch, size, count, pairs = [], 0, 0, []
    for local in sorted(p for p in folder.glob(pattern) if p.is_file()):
        name = local.relative_to(folder).as_posix()
        mtime_ns = local.stat().st_mtime_ns
        pairs.append((str(local.resolve()), f"db://{kind}/{name}"))
        if name in have and have[name] >= mtime_ns:
            continue
        data = local.read_bytes()
        batch.append((name, data, mtime_ns))
        size += len(data)
        if len(batch) >= BATCH_FILES or size >= BATCH_BYTES:
            files.write_many(kind, batch)
            count += len(batch)
            log(f"import: {count} {kind} files uploaded")
            batch, size = [], 0
    if batch:
        files.write_many(kind, batch)
        count += len(batch)
        log(f"import: {count} {kind} files uploaded")
    record_paths(db, pairs)
    mark(db, folder)
    return count
