"""Transactional shared schedule state for local SQLite or hosted PostgreSQL."""

from collections import Counter
from contextlib import closing, contextmanager
import json
import re
from pathlib import Path
import sqlite3
from threading import Lock


def _valid_employee_hash(encoded):
    return re.fullmatch(r"pbkdf2_sha256\$[0-9a-f]{32}\$[0-9a-f]{64}", encoded) is not None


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
        if database_url:
            roster = "jsonb_array_elements(w.document::jsonb -> 'state' -> 'employees') AS roster(employee)"
            roster_id = "roster.employee ->> 'id'"
        else:
            roster = "json_each(w.document, '$.state.employees') AS roster"
            roster_id = "json_extract(roster.value, '$.id')"
        self._active_employee_account = (
            "FROM shixun_workspace w JOIN shixun_employee_credentials c "
            f"ON c.employee_id = {self._param} AND c.enabled "
            f"WHERE w.id = 1 AND 1 = (SELECT COUNT(*) FROM {roster} WHERE {roster_id} = c.employee_id)"
        )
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

    def initialize(self, seed, upgrade=None, *, legacy_credentials=None):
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
                else:
                    revision, raw = current
                    document = json.loads(raw)
                    if upgrade is not None and upgrade(document["state"]):
                        document["state"]["version"] = revision + 1
                        self._save(conn, document)
                self._initialize_credentials(conn, document["state"], legacy_credentials)
            self._ready = True

    def _initialize_credentials(self, conn, state, legacy_credentials):
        conn.execute("""CREATE TABLE IF NOT EXISTS shixun_employee_credentials (
            employee_id TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT TRUE
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS shixun_migrations (
            name TEXT PRIMARY KEY
        )""")
        if self._database_url:
            # Supabase's public schema may be exposed through its Data API.
            conn.execute("ALTER TABLE shixun_employee_credentials ENABLE ROW LEVEL SECURITY")
            conn.execute("ALTER TABLE shixun_migrations ENABLE ROW LEVEL SECURITY")
        if not legacy_credentials:
            return
        imported = conn.execute(
            "INSERT INTO shixun_migrations (name) VALUES ('employee_credentials_from_secrets') "
            "ON CONFLICT (name) DO NOTHING"
        )
        if not imported.rowcount:
            return
        roster_ids = Counter(employee["id"] for employee in state["employees"])
        statement = ("INSERT INTO shixun_employee_credentials (employee_id, password_hash) "
                     "VALUES (%s, %s) ON CONFLICT (employee_id) DO NOTHING") % (self._param, self._param)
        for employee_id, encoded in legacy_credentials.items():
            if roster_ids[employee_id] == 1 and _valid_employee_hash(encoded):
                conn.execute(statement, (employee_id, encoded))

    def employee_credential(self, employee_id):
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT c.password_hash {self._active_employee_account}", (employee_id,)
            ).fetchone()
            return row[0] if row else None

    def set_employee_credential(self, employee_id, encoded):
        if encoded is not None and not _valid_employee_hash(encoded):
            raise ValueError("只能存入 PBKDF2 密码哈希。")
        with self._transaction(write=True) as conn:
            if encoded is None:
                return bool(conn.execute(
                    "UPDATE shixun_employee_credentials SET enabled = FALSE WHERE employee_id = %s"
                    % self._param, (employee_id,)
                ).rowcount)
            query = "SELECT document FROM shixun_workspace WHERE id = 1"
            if self._database_url:
                query += " FOR UPDATE"
            raw, = self._required(conn.execute(query).fetchone())
            employees = json.loads(raw)["state"]["employees"]
            if sum(row["id"] == employee_id for row in employees) != 1:
                return False
            conn.execute(
                ("INSERT INTO shixun_employee_credentials (employee_id, password_hash, enabled) "
                 "VALUES (%s, %s, TRUE) ON CONFLICT (employee_id) DO UPDATE "
                 "SET password_hash = excluded.password_hash, enabled = TRUE") % (self._param, self._param),
                (employee_id, encoded)
            )
            return True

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

    def read_employee_view(self, employee_id, known_revision):
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT CASE WHEN w.revision = {self._param} THEN NULL ELSE w.document END, "
                f"c.password_hash {self._active_employee_account}",
                (known_revision, employee_id)
            ).fetchone()
            return row if row else (None, None)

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
