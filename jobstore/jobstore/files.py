"""Files kept in the database: listings, screenshots, raw pages and resumes.

A file is addressed as db://<kind>/<name>. DbPath offers the parts of the
pathlib.Path interface the three tools use, so their file code is unchanged.
"""

import contextlib
import gzip
import io
import re
import tempfile
import threading
import time
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import jobstore

SCHEME = "db://"
_COMPRESSED = {"raw"}
_STALE_RE = re.compile(r"^- Stale since:\s*(\d{4}-\d{2}-\d{2})\s*$")
_EXPIRED_RE = re.compile(r"^- Expired:\s*(\d{4}-\d{2}-\d{2}.*?)\s*$")
_ready: set[tuple[int, str]] = set()
_local = threading.local()


def _cache() -> dict:
    """Prefetched files, per thread so one reader's snapshot is not another's."""
    if not hasattr(_local, "files"):
        _local.files = {}
    return _local.files


def forget() -> None:
    """Drop this thread's prefetched files."""
    _cache().clear()


def _db():
    db = jobstore.shared()
    key = (id(db), jobstore.database_url())
    if key not in _ready:
        ensure_schema(db)
        _ready.add(key)
    return db


def ensure_schema(db) -> None:
    db.ddl(
        "CREATE TABLE IF NOT EXISTS files (kind TEXT NOT NULL, name TEXT NOT NULL, "
        "content {blob} NOT NULL, mtime_ns {bigint} NOT NULL, stale_since TEXT, "
        "expired TEXT, PRIMARY KEY (kind, name))"
    )
    if "expired" not in db.columns("files"):
        db.execute("ALTER TABLE files ADD COLUMN expired TEXT")


def _header_value(kind: str, data: bytes, pattern: re.Pattern) -> str | None:
    """A listing's header bullet, kept as a column so lists need one query."""
    if kind != "jobs":
        return None
    for line in data.decode("utf-8", "replace").split("\n"):
        if line.startswith("## "):
            break
        match = pattern.match(line)
        if match:
            return match.group(1)
    return None


def _pack(kind: str, data: bytes) -> bytes:
    return gzip.compress(data, mtime=0) if kind in _COMPRESSED else data


def _unpack(kind: str, data) -> bytes:
    data = bytes(data)
    return gzip.decompress(data) if kind in _COMPRESSED else data


_UPSERT = (
    "INSERT INTO files (kind, name, content, mtime_ns, stale_since, expired) VALUES (?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (kind, name) DO UPDATE SET content = excluded.content, "
    "mtime_ns = excluded.mtime_ns, stale_since = excluded.stale_since, "
    "expired = excluded.expired"
)


def read(kind: str, name: str) -> tuple[bytes, int] | None:
    """(content, mtime_ns), or None when there is no such file."""
    cached = _cache().get((jobstore.database_url(), kind, name))
    if cached is not None:
        return cached
    row = _db().execute(
        "SELECT content, mtime_ns FROM files WHERE kind = ? AND name = ?", (kind, name)
    ).fetchone()
    if row is None:
        return None
    return _unpack(kind, row[0]), row[1]


def write(kind: str, name: str, data: bytes, mtime_ns: int | None = None) -> None:
    """Create or replace a file. Unchanged content keeps its old mtime, so
    anything cached against it stays valid."""
    if mtime_ns is None:
        old = read(kind, name)
        if old is not None and old[0] == data:
            return
        mtime_ns = time.time_ns()
    _cache().pop((jobstore.database_url(), kind, name), None)
    _db().execute(_UPSERT, (kind, name, _pack(kind, data), mtime_ns, _header_value(kind, data, _STALE_RE),
                           _header_value(kind, data, _EXPIRED_RE)))


def write_many(kind: str, items: list[tuple[str, bytes, int]]) -> None:
    """Bulk create or replace of (name, content, mtime_ns)."""
    for name, _, _ in items:
        _cache().pop((jobstore.database_url(), kind, name), None)
    _db().executemany(
        _UPSERT,
        [(kind, n, _pack(kind, d), m, _header_value(kind, d, _STALE_RE),
          _header_value(kind, d, _EXPIRED_RE)) for n, d, m in items],
    )


def mtimes(kind: str) -> dict[str, int]:
    rows = _db().execute("SELECT name, mtime_ns FROM files WHERE kind = ?", (kind,))
    return {r[0]: r[1] for r in rows}


def names(kind: str, prefix: str = "") -> list[str]:
    rows = _db().execute("SELECT name FROM files WHERE kind = ? ORDER BY name", (kind,))
    return [r[0] for r in rows if r[0].startswith(prefix)]


def prefetch(kind: str, page: int = 500) -> None:
    """Load every file of a kind into memory (for one-shot bulk readers)."""
    url, last = jobstore.database_url(), ""
    while True:
        rows = _db().execute(
            "SELECT name, content, mtime_ns FROM files WHERE kind = ? AND name > ? "
            f"ORDER BY name LIMIT {int(page)}",
            (kind, last),
        ).fetchall()
        for name, content, mtime_ns in rows:
            _cache()[(url, kind, name)] = (_unpack(kind, content), mtime_ns)
        if len(rows) < page:
            return
        last = rows[-1][0]


def stale_dates(kind: str = "jobs") -> dict[str, str | None]:
    """{name: stale_since} for every file of a kind, in one query."""
    rows = _db().execute("SELECT name, stale_since FROM files WHERE kind = ?", (kind,))
    return {r[0]: r[1] for r in rows}


def expired_values(kind: str = "jobs") -> dict[str, str | None]:
    """{name: "date (reason)"} of the expired files of a kind, in one query."""
    rows = _db().execute(
        "SELECT name, expired FROM files WHERE kind = ? AND expired IS NOT NULL", (kind,)
    )
    return {r[0]: r[1] for r in rows}


def delete(kind: str, name: str) -> bool:
    _cache().pop((jobstore.database_url(), kind, name), None)
    return _db().execute(
        "DELETE FROM files WHERE kind = ? AND name = ?", (kind, name)
    ).rowcount > 0


class DbPath:
    """db://<kind>[/<name>]: a file, or the directory of a kind."""

    def __init__(self, ref: str) -> None:
        if not ref.startswith(SCHEME):
            raise ValueError(f"not a database path: {ref}")
        kind, _, name = ref[len(SCHEME):].strip("/").partition("/")
        if not kind:
            raise ValueError(f"missing kind in database path: {ref}")
        self.kind, self.key = kind, name

    def __str__(self):
        return f"{SCHEME}{self.kind}/{self.key}" if self.key else f"{SCHEME}{self.kind}"

    def __repr__(self):
        return f"DbPath({str(self)!r})"

    def __eq__(self, other):
        return isinstance(other, DbPath) and str(self) == str(other)

    def __hash__(self):
        return hash(str(self))

    def __lt__(self, other):
        return str(self) < str(other)

    def __truediv__(self, other):
        return DbPath(f"{str(self)}/{other}")

    @property
    def name(self) -> str:
        return PurePosixPath(self.key or self.kind).name

    @property
    def stem(self) -> str:
        return PurePosixPath(self.name).stem

    @property
    def suffix(self) -> str:
        return PurePosixPath(self.name).suffix

    @property
    def parent(self) -> "DbPath":
        head = self.key.rpartition("/")[0]
        return DbPath(f"{SCHEME}{self.kind}/{head}")

    def resolve(self) -> "DbPath":
        return self

    def mkdir(self, parents=False, exist_ok=False) -> None:
        pass

    def is_file(self) -> bool:
        if not self.key:
            return False
        return _db().execute(
            "SELECT 1 FROM files WHERE kind = ? AND name = ?", (self.kind, self.key)
        ).fetchone() is not None

    def is_dir(self) -> bool:
        return not self.is_file() and bool(names(self.kind, self._prefix()))

    def exists(self) -> bool:
        return self.is_file() or self.is_dir()

    def _prefix(self) -> str:
        return f"{self.key}/" if self.key else ""

    def _found(self) -> tuple[bytes, int]:
        found = read(self.kind, self.key)
        if found is None:
            raise FileNotFoundError(str(self))
        return found

    def read_bytes(self) -> bytes:
        return self._found()[0]

    def read_text(self, encoding: str | None = None) -> str:
        return self.read_bytes().decode(encoding or "utf-8")

    def write_bytes(self, data: bytes) -> int:
        write(self.kind, self.key, bytes(data))
        return len(data)

    def write_text(self, text: str, encoding: str | None = None) -> int:
        self.write_bytes(text.encode(encoding or "utf-8"))
        return len(text)

    def open(self, mode: str = "rb"):
        if mode != "rb":
            raise ValueError("database files can only be opened for binary reading")
        return io.BytesIO(self.read_bytes())

    def stat(self) -> SimpleNamespace:
        data, mtime_ns = self._found()
        return SimpleNamespace(st_mtime_ns=mtime_ns, st_mtime=mtime_ns / 1e9, st_size=len(data))

    def unlink(self, missing_ok: bool = False) -> None:
        if not delete(self.kind, self.key) and not missing_ok:
            raise FileNotFoundError(str(self))

    def glob(self, pattern: str) -> list["DbPath"]:
        prefix = self._prefix()
        return [
            self / rest
            for rest in (n[len(prefix):] for n in names(self.kind, prefix))
            if "/" not in rest and fnmatchcase(rest, pattern)
        ]

    def iterdir(self) -> list["DbPath"]:
        return self.glob("*")


@contextlib.contextmanager
def staged(target):
    """A real file path for tools that can only write to disk (the browser).

    For a database path the current content is copied to a temporary file,
    and whatever is there afterwards (or its removal) is written back.
    """
    target = path(target)
    if not isinstance(target, DbPath):
        yield str(target)
        return
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / target.name
        existed = target.is_file()
        if existed:
            local.write_bytes(target.read_bytes())
        yield str(local)
        if local.is_file():
            target.write_bytes(local.read_bytes())
        elif existed:
            target.unlink(missing_ok=True)


def path(value):
    """pathlib.Path for a filesystem path, DbPath for a db:// reference."""
    if isinstance(value, (DbPath, Path)):
        return value
    text = str(value)
    return DbPath(text) if text.startswith(SCHEME) else Path(text)
