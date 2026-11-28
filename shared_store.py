"""Transactional shared schedule state for local SQLite or hosted PostgreSQL."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from threading import Lock


class StoreUnavailable(RuntimeError):
    pass


class SharedScheduleStore:
    """One authoritative staffing workspace, initialized lazily on first use."""

    def __init__(self, *, database_url=None, sqlite_path=None):
        if bool(database_url) == bool(sqlite_path):
            raise ValueError("Configure exactly one database")
        if database_url and (not isinstance(database_url, str)
                             or not database_url.startswith(("postgresql://", "postgres://"))):
            raise ValueError("Shared hosting requires a PostgreSQL connection URI")
        self._database_url = database_url
        self._sqlite_path = Path(sqlite_path).resolve() if sqlite_path else None
        self._param = "%s" if database_url else "?"
        self._ready = False
        self._init_lock = Lock()
        self._connection_errors = (sqlite3.Error, OSError)
        if database_url:
            import psycopg
            self._pg = psycopg
            self._connection_errors = (psycopg.Error, OSError)

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            if self._database_url:
                with self._pg.connect(self._database_url, connect_timeout=8, prepare_threshold=None) as conn:
                    conn.execute("SET LOCAL lock_timeout = '10s'")
                    conn.execute("SET LOCAL statement_timeout = '15s'")
                    yield conn
            else:
                self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(str(self._sqlite_path), timeout=10)) as conn, conn:
                    if write:
                        conn.execute("BEGIN IMMEDIATE")
                    yield conn
        except self._connection_errors:
            raise StoreUnavailable("共享数据库暂不可用，请稍后重试。") from None

    def initialize(self, seed, upgrade=None):
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            with self._transaction(write=True) as conn:
                if self._database_url:
                    # Coordinate schema creation and first bootstrap across app replicas.
                    conn.execute("SELECT pg_advisory_xact_lock(6830761820344827)")
                conn.execute("""CREATE TABLE IF NOT EXISTS shixun_workspace (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    revision BIGINT NOT NULL CHECK (revision >= 0),
                    document TEXT NOT NULL
                )""")
                query = "SELECT revision, document FROM shixun_workspace WHERE id = 1"
                if self._database_url:
                    query += " FOR UPDATE"
                current = conn.execute(query).fetchone()
                if current is None:
                    document = dict(state=seed(), history=[])
                    conn.execute("INSERT INTO shixun_workspace (id, revision, document) VALUES (1, %s, %s)"
                                 % (self._param, self._param),
                                 (document["state"]["version"], self._encode(document)))
                elif upgrade is not None:
                    revision, raw = current
                    document = json.loads(raw)
                    if upgrade(document["state"]):
                        document["state"]["version"] = revision + 1
                        self._save(conn, document)
            self._ready = True

    @staticmethod
    def _encode(document):
        return json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @staticmethod
    def _required(row):
        if row is None:
            raise StoreUnavailable("未找到共享排班记录，请联系维护者。")
        return row

    def revision(self):
        with self._transaction() as conn:
            return self._required(conn.execute(
                "SELECT revision FROM shixun_workspace WHERE id = 1").fetchone())[0]

    def read(self):
        with self._transaction() as conn:
            raw, = self._required(conn.execute(
                "SELECT document FROM shixun_workspace WHERE id = 1").fetchone())
            return json.loads(raw)

    def read_if_changed(self, known_revision=None):
        with self._transaction() as conn:
            raw, = self._required(conn.execute(
                "SELECT CASE WHEN revision = %s THEN NULL ELSE document END "
                "FROM shixun_workspace WHERE id = 1" % self._param, (known_revision,)
            ).fetchone())
            return json.loads(raw) if raw is not None else None

    def _save(self, conn, document):
        conn.execute("UPDATE shixun_workspace SET revision = %s, document = %s WHERE id = 1"
                     % (self._param, self._param),
                     (document["state"]["version"], self._encode(document)))

    def update(self, operation):
        """Read the latest state under a lock, apply once, and commit atomically."""
        with self._transaction(write=True) as conn:
            query = "SELECT revision, document FROM shixun_workspace WHERE id = 1"
            if self._database_url:
                query += " FOR UPDATE"
            revision, raw = self._required(conn.execute(query).fetchone())
            document, response = operation(json.loads(raw))
            next_revision = document["state"]["version"]
            if next_revision != revision:
                if next_revision != revision + 1:
                    raise ValueError("Shared schedule revision must advance exactly once")
                self._save(conn, document)
        return response
