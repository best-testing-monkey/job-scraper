"""Database URLs to test against. SQLite always; the others when their URL is
set (TEST_POSTGRES_URL, TEST_LIBSQL_URL). The databases are wiped."""

import os

import jobstore

TABLES = ("matches", "resumes", "jobs", "files", "imports", "imported_paths",
          "embedding_sections")


def urls(tmp_path):
    found = {"sqlite": f"sqlite:///{tmp_path}/shared.db"}
    for name in ("postgres", "libsql"):
        if os.environ.get(f"TEST_{name.upper()}_URL"):
            found[name] = os.environ[f"TEST_{name.upper()}_URL"]
    return found


def wipe(url):
    db = jobstore.connect(url)
    for table in TABLES:
        db.execute(f"DROP TABLE IF EXISTS {table}")
    db.close()
    jobstore.release()
    jobstore._idle.clear()
    jobstore.files._ready.clear()
    jobstore.files.forget()
