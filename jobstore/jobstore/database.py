"""A minimal common interface over SQLite, Postgres and libSQL.

SQL uses '?' placeholders, every statement commits on its own, and rows can be
read by position or by column name.
"""

import base64
import http.client
import json
import os
import sqlite3
from collections.abc import Iterable, Sequence
from urllib.parse import urlsplit


class DatabaseError(Exception):
    pass


class Row(tuple):
    """A result row: row[0], row["name"] and tuple unpacking all work."""

    def __new__(cls, names: Sequence[str], values: Iterable):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                key = self._names.index(key)
            except ValueError:
                raise KeyError(key) from None
        return super().__getitem__(key)

    def keys(self) -> list[str]:
        return list(self._names)


class Result:
    def __init__(self, rows: list[Row], rowcount: int) -> None:
        self.rows = rows
        self.rowcount = rowcount

    def fetchone(self) -> Row | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[Row]:
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class Database:
    dialect = "sqlite"
    types = {"pk": "INTEGER PRIMARY KEY", "blob": "BLOB", "bigint": "INTEGER"}
    null_safe_eq = "IS"

    def execute(self, sql: str, params: Sequence = ()) -> Result:
        raise NotImplementedError

    def executemany(self, sql: str, rows: Iterable[Sequence]) -> Result:
        return Result([], sum(self.execute(sql, r).rowcount for r in rows))

    def ddl(self, sql: str) -> None:
        """Run a schema statement written with {pk}, {blob} and {bigint}."""
        self.execute(sql.format(**self.types))

    def columns(self, table: str) -> set[str]:
        return {r["name"] for r in self.execute(f"PRAGMA table_info({table})")}

    def commit(self) -> None:
        """Statements commit on their own; kept for sqlite3 compatibility."""

    def close(self) -> None:
        pass


class SQLiteDatabase(Database):
    def __init__(self, db_path: str) -> None:
        # Pooled connections move between threads, one user at a time.
        self.conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        # Another thread or process may be writing: wait instead of failing.
        self.conn.execute("PRAGMA busy_timeout = 5000")

    def cursor(self) -> sqlite3.Cursor:
        """The plain sqlite3 cursor, for code that only ever runs locally."""
        return self.conn.cursor()

    def execute(self, sql, params=()):
        cursor = self.conn.execute(sql, tuple(params))
        if cursor.description is None:
            return Result([], cursor.rowcount)
        names = [d[0] for d in cursor.description]
        rows = [Row(names, r) for r in cursor.fetchall()]
        return Result(rows, cursor.rowcount)

    def executemany(self, sql, rows):
        self.conn.execute("BEGIN")
        try:
            cursor = self.conn.executemany(sql, [tuple(r) for r in rows])
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")
        return Result([], cursor.rowcount)

    def close(self):
        self.conn.close()


class PostgresDatabase(Database):
    dialect = "postgres"
    types = {"pk": "BIGSERIAL PRIMARY KEY", "blob": "BYTEA", "bigint": "BIGINT"}
    null_safe_eq = "IS NOT DISTINCT FROM"

    def __init__(self, url: str) -> None:
        try:
            import psycopg
        except ImportError as e:
            raise DatabaseError(
                "a postgresql:// database needs psycopg: pip install 'psycopg[binary]'"
            ) from e
        self._psycopg = psycopg
        self.url = url
        self._connect()

    def _connect(self):
        # prepare_threshold=None: works behind transaction-mode poolers.
        self.conn = self._psycopg.connect(
            self.url, autocommit=True, prepare_threshold=None,
            client_encoding="utf8",  # else a SQL_ASCII server returns bytes
        )

    @staticmethod
    def _translate(sql: str, params: Sequence):
        if not params:
            return sql, None
        return sql.replace("%", "%%").replace("?", "%s"), tuple(params)

    def execute(self, sql, params=()):
        query, args = self._translate(sql, params)
        try:
            cursor = self.conn.execute(query, args)
        except self._psycopg.OperationalError:
            # A dropped idle connection: reads are safe to repeat.
            if not (self.conn.closed and sql.lstrip().upper().startswith("SELECT")):
                raise
            self._connect()
            cursor = self.conn.execute(query, args)
        if cursor.description is None:
            return Result([], cursor.rowcount)
        names = [d.name for d in cursor.description]
        return Result([Row(names, r) for r in cursor.fetchall()], cursor.rowcount)

    def executemany(self, sql, rows):
        rows = [tuple(r) for r in rows]
        if not rows:
            return Result([], 0)
        query, _ = self._translate(sql, rows[0])
        with self.conn.transaction(), self.conn.cursor() as cursor:
            cursor.executemany(query, rows)
            return Result([], cursor.rowcount)

    def columns(self, table):
        rows = self.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            (table,),
        )
        return {r[0] for r in rows}

    def close(self):
        self.conn.close()


def _encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode()}
    raise TypeError(f"unsupported parameter type: {type(value).__name__}")


def _decode(cell):
    kind = cell["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind == "blob":
        data = cell["base64"]
        return base64.b64decode(data + "=" * (-len(data) % 4))
    return cell["value"]


class LibSQLDatabase(Database):
    """libSQL / Turso over the Hrana HTTP protocol, standard library only."""

    BATCH_ROWS = 200
    BATCH_BYTES = 4_000_000

    def __init__(self, url: str, token: str | None = None) -> None:
        parts = urlsplit(url)
        self.secure = parts.scheme in ("libsql", "https")
        self.netloc = parts.netloc
        self.path = parts.path.rstrip("/") + "/v2/pipeline"
        self.headers = {"Content-Type": "application/json"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self._conn = None
        self.execute("SELECT 1")

    def _post(self, body: bytes) -> dict:
        for attempt in (1, 2):
            reused = self._conn is not None
            if self._conn is None:
                cls = http.client.HTTPSConnection if self.secure else http.client.HTTPConnection
                self._conn = cls(self.netloc, timeout=120)
            try:
                self._conn.request("POST", self.path, body, self.headers)
                response = self._conn.getresponse()
                data = response.read()
                break
            except (http.client.HTTPException, OSError) as e:
                self.close()
                # Only a stale kept-alive connection is worth a second try.
                stale = isinstance(e, (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError))
                if not (reused and stale and attempt == 1):
                    raise DatabaseError(f"cannot reach {self.netloc}: {e}") from e
        if response.status != 200:
            raise DatabaseError(f"{self.netloc}: HTTP {response.status}: {data[:300]!r}")
        return json.loads(data)

    def _run(self, statements: list[tuple[str, Sequence]]) -> list[dict]:
        requests = [
            {"type": "execute", "stmt": {"sql": sql, "args": [_encode(p) for p in params]}}
            for sql, params in statements
        ]
        requests.append({"type": "close"})
        reply = self._post(json.dumps({"baton": None, "requests": requests}).encode())
        results = []
        for item in reply["results"][: len(statements)]:
            if item["type"] != "ok":
                raise DatabaseError(item["error"]["message"])
            results.append(item["response"]["result"])
        return results

    def execute(self, sql, params=()):
        try:
            return self._fetch(sql, params)
        except DatabaseError as e:
            # The server caps the size of one response: read a SELECT in pages.
            if "too large" not in str(e).lower() or not sql.lstrip().upper().startswith("SELECT"):
                raise
        return self._fetch_paged(sql, params)

    def _fetch(self, sql, params):
        result = self._run([(sql, params)])[0]
        names = [c["name"] for c in result["cols"]]
        rows = [Row(names, [_decode(c) for c in r]) for r in result["rows"]]
        return Result(rows, result["affected_row_count"])

    def _fetch_paged(self, sql, params):
        rows, size = [], 64
        while True:
            try:
                page = self._fetch(
                    f"SELECT * FROM ({sql}) LIMIT {size} OFFSET {len(rows)}", params
                ).rows
            except DatabaseError as e:
                if "too large" not in str(e).lower() or size == 1:
                    raise
                size //= 2
                continue
            rows += page
            if len(page) < size:
                return Result(rows, -1)

    def executemany(self, sql, rows):
        total, batch, size = 0, [], 0
        for row in rows:
            batch.append((sql, tuple(row)))
            size += sum(len(v) for v in row if isinstance(v, (str, bytes)))
            if len(batch) >= self.BATCH_ROWS or size >= self.BATCH_BYTES:
                total += sum(r["affected_row_count"] for r in self._run(batch))
                batch, size = [], 0
        if batch:
            total += sum(r["affected_row_count"] for r in self._run(batch))
        return Result([], total)

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def connect_sqlite(db_path: str) -> Database:
    return SQLiteDatabase(db_path)


def connect(url: str, token: str | None = None) -> Database:
    scheme = url.split("://", 1)[0].lower()
    if scheme in ("postgres", "postgresql"):
        return PostgresDatabase(url)
    if scheme in ("libsql", "http", "https"):
        return LibSQLDatabase(url, token or os.environ.get("JOBHUNTER_DATABASE_TOKEN"))
    if url.startswith("sqlite:///"):
        return SQLiteDatabase(url[len("sqlite://"):])
    raise DatabaseError(
        "unsupported database URL (use postgresql://, libsql://, http(s):// or sqlite:///)"
    )
