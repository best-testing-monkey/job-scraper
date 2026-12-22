"""Optional remote storage shared by the scraper, matcher and web app.

With no database configured nothing here changes behaviour: path() returns a
plain pathlib.Path and each tool keeps using its local files.
"""

import os
import threading

from jobstore.database import Database, DatabaseError, connect, connect_sqlite

ENV_URL = "JOBHUNTER_DATABASE_URL"
ENV_TOKEN = "JOBHUNTER_DATABASE_TOKEN"

_local = threading.local()
_idle: dict[str, list] = {}
_idle_lock = threading.Lock()


def database_url() -> str | None:
    return os.environ.get(ENV_URL) or None


def configure(url: str) -> None:
    """Use `url` for this process and the subprocesses it starts."""
    os.environ[ENV_URL] = url


def is_remote() -> bool:
    return database_url() is not None


def shared() -> Database:
    """This thread's connection to the configured database (see release())."""
    url = database_url()
    if url is None:
        raise DatabaseError(f"no database configured (set {ENV_URL})")
    cache = getattr(_local, "cache", None)
    if cache is None:
        cache = _local.cache = {}
    if url not in cache:
        with _idle_lock:
            db = _idle.get(url, []).pop() if _idle.get(url) else None
        cache[url] = db or connect(url)
    return cache[url]


def release() -> None:
    """Hand this thread's connections back, for servers that use a thread per
    request and would otherwise reconnect every time."""
    cache = getattr(_local, "cache", None) or {}
    with _idle_lock:
        for url, db in cache.items():
            _idle.setdefault(url, []).append(db)
    cache.clear()


from jobstore.files import DbPath, path  # noqa: E402

__all__ = [
    "Database", "DatabaseError", "DbPath", "ENV_TOKEN", "ENV_URL", "configure",
    "connect", "connect_sqlite", "database_url", "is_remote", "path", "release", "shared",
]
