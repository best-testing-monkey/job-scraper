import os

import pytest

import jobstore
from jobstore import files, importer

pytestmark = pytest.mark.enable_socket


def test_rows_and_types(url):
    db = jobstore.shared()
    db.ddl("CREATE TABLE IF NOT EXISTS files (id {pk}, n {bigint}, b {blob}, t TEXT, f REAL)")
    big = 1_790_000_000_123_456_789
    new_id = db.execute(
        "INSERT INTO files (n, b, t, f) VALUES (?, ?, ?, ?) RETURNING id",
        (big, b"\x00\xff", "50% ?é", 0.5),
    ).fetchone()[0]
    row = db.execute("SELECT * FROM files WHERE id = ?", (new_id,)).fetchone()
    assert (row["n"], bytes(row["b"]), row["t"], row["f"]) == (big, b"\x00\xff", "50% ?é", 0.5)
    _, n, *_ = row
    assert n == big
    assert {"id", "n", "b", "t", "f"} <= db.columns("files")
    assert db.executemany("UPDATE files SET t = ? WHERE id = ?", [("a", new_id), ("b", -1)]).rowcount == 1
    assert db.execute("UPDATE files SET t = NULL").rowcount == 1
    assert db.execute(f"SELECT 1 FROM files WHERE t {db.null_safe_eq} ?", (None,)).fetchone()


def test_dbpath_behaves_like_path(url):
    jobs = jobstore.path("db://jobs")
    one = jobs / "pro_act-1-a.md"
    assert not one.exists() and not jobs.exists()
    one.write_text("# A\n\n- Stale since: 2026-01-02\n\n## Description\n\nx")
    assert jobstore.path(str(one)) == one
    assert one.is_file() and jobs.is_dir() and one.stem == "pro_act-1-a"
    assert jobs.glob("pro_act-*.md") == [one] and jobs.glob("hero-*.md") == []
    mtime = one.stat().st_mtime_ns
    one.write_text(one.read_text())
    assert one.stat().st_mtime_ns == mtime  # unchanged content keeps the mtime
    assert files.stale_dates() == {"pro_act-1-a.md": "2026-01-02"}
    one.unlink()
    with pytest.raises(FileNotFoundError):
        one.read_text()


def test_nested_compressed_and_staged(url):
    page = jobstore.path("db://raw") / "hero" / "hero-1.html"
    page.write_bytes(b"<p>" * 1000)
    assert page.read_bytes() == b"<p>" * 1000
    assert (jobstore.path("db://raw") / "hero").iterdir() == [page]
    stored = jobstore.shared().execute("SELECT content FROM files WHERE kind = 'raw'").fetchone()[0]
    assert len(stored) < 100

    shot = jobstore.path("db://screenshots/a.png")
    with files.staged(shot) as target:
        with open(target, "wb") as f:
            f.write(b"one")
    assert shot.read_bytes() == b"one"
    with files.staged(shot) as target:
        os.unlink(target)
    assert not shot.exists()


def test_import_files_is_repeatable_and_keeps_newer(url, tmp_path):
    db = jobstore.shared()
    importer.ensure_schema(db)
    folder = tmp_path / "jobs"
    folder.mkdir()
    (folder / "a.md").write_text("old")
    (folder / "b.md").write_text("b")
    assert importer.import_files(db, "jobs", folder, "*.md", lambda m: None) == 2
    assert importer.import_files(db, "jobs", folder, "*.md", lambda m: None) == 0
    assert files.mtimes("jobs")["a.md"] == (folder / "a.md").stat().st_mtime_ns
    assert importer.imported_paths(db)[str(folder / "a.md")] == "db://jobs/a.md"

    other = tmp_path / "other" / "jobs"
    other.mkdir(parents=True)
    (other / "a.md").write_text("stale copy")
    os.utime(other / "a.md", ns=(1, 1))
    assert importer.import_files(db, "jobs", other, "*.md", lambda m: None) == 0
    assert jobstore.path("db://jobs/a.md").read_text() == "old"


def test_bulk_read_larger_than_one_response(url):
    """libSQL caps a response (10 MB by default); bulk reads must still work."""
    blob = os.urandom(1_000_000)
    jobstore.shared()
    files.ensure_schema(jobstore.shared())
    files.write_many("screenshots", [(f"{i:02}.png", blob, 1) for i in range(16)])
    files.prefetch("screenshots")
    assert [files.read("screenshots", f"{i:02}.png")[0] == blob for i in range(16)] == [True] * 16
