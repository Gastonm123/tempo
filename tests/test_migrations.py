import sqlite3
import unittest
import warnings

from tempo.db import SqliteStore
from tempo.deprecation import tempo_deprecated
from tempo.migrations import available, migrate

# Esquema que tenian las bases antes de que existiera la tabla `migrations`.
LEGACY_SCHEMA = """
CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)));
CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    client_id INTEGER REFERENCES clients(id), description TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)));
CREATE TRIGGER project_client_immutable BEFORE UPDATE OF client_id ON projects
WHEN OLD.client_id IS NOT NEW.client_id
BEGIN SELECT RAISE(ABORT, 'project client is immutable'); END;
CREATE TABLE sessions (id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    description TEXT NOT NULL DEFAULT '', start_at TEXT NOT NULL,
    duration_s INTEGER NOT NULL CHECK (duration_s > 0), end_at TEXT,
    CHECK (end_at IS NULL OR end_at >= start_at));
CREATE UNIQUE INDEX one_active ON sessions((1)) WHERE end_at IS NULL;
CREATE INDEX sessions_start ON sessions(start_at);
CREATE TABLE pauses (id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    start_at TEXT NOT NULL, end_at TEXT, CHECK (end_at IS NULL OR end_at >= start_at));
CREATE UNIQUE INDEX one_open_pause ON pauses(session_id) WHERE end_at IS NULL;
CREATE TABLE exports (id INTEGER PRIMARY KEY, month TEXT NOT NULL, exported_at TEXT NOT NULL);
CREATE INDEX exports_month ON exports(month);
PRAGMA user_version = 1;
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def applied(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT name FROM migrations ORDER BY name")]


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


class MigrateTest(unittest.TestCase):
    def test_empty_database_gets_every_migration(self) -> None:
        conn = connect()
        migrate(conn)
        names = [name for name, _ in available()]
        self.assertEqual(applied(conn), names)
        self.assertEqual(user_version(conn), int(names[-1][:4]))

    def test_legacy_database_keeps_its_data(self) -> None:
        conn = connect()
        conn.executescript(LEGACY_SCHEMA)
        conn.execute("INSERT INTO clients(name) VALUES ('Acme')")
        conn.execute("INSERT INTO projects(name, client_id) VALUES ('web', 1)")
        conn.execute("INSERT INTO projects(name) VALUES ('suelto')")
        for project_id in (1, 2):
            conn.execute("INSERT INTO sessions(project_id, start_at, duration_s, end_at)"
                         " VALUES (?, '2026-11-09T13:00:00+00:00', 3600,"
                         " '2026-11-09T14:00:00+00:00')", (project_id,))
        conn.execute("INSERT INTO pauses(session_id, start_at, end_at)"
                     " VALUES (1, '2026-11-09T13:10:00+00:00', '2026-11-09T13:20:00+00:00')")
        conn.execute("INSERT INTO exports(month, exported_at)"
                     " VALUES ('2026-10', '2026-11-01T12:00:00+00:00')")
        migrate(conn)
        self.assertEqual(applied(conn), [name for name, _ in available()])
        # Cada sesion toma el cliente de su proyecto; la del proyecto sin cliente va a
        # "Sin cliente". Las pausas siguen apuntando a su sesion.
        sessions = conn.execute("SELECT s.id, c.name FROM sessions s"
                                " JOIN clients c ON c.id = s.client_id ORDER BY s.id").fetchall()
        self.assertEqual(sessions, [(1, "Acme"), (2, "Sin cliente")])
        self.assertEqual(conn.execute("SELECT session_id FROM pauses").fetchall(), [(1,)])
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
        self.assertNotIn("project_id", columns)
        exports = conn.execute("SELECT month, client_id, timestamp FROM exports").fetchall()
        self.assertEqual(exports, [("2026-10", None, "2026-11-01T12:00:00+00:00")])

    def test_new_database_has_the_fallback_client(self) -> None:
        conn = connect()
        migrate(conn)
        self.assertEqual(conn.execute("SELECT name FROM clients").fetchall(), [("Sin cliente",)])

    def test_second_run_applies_nothing(self) -> None:
        conn = connect()
        migrate(conn)
        calls: list[str] = []
        migrate(conn, [("0001_inicial", lambda c: calls.append("0001_inicial"))])
        self.assertEqual(calls, [])

    def test_failed_migration_rolls_back(self) -> None:
        conn = connect()
        migrate(conn)

        def broken(c: sqlite3.Connection) -> None:
            c.execute("CREATE TABLE half (id INTEGER)")
            raise RuntimeError("falla")

        with self.assertRaises(RuntimeError):
            migrate(conn, [("9999_rota", broken)])
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("half", tables)
        self.assertNotIn("9999_rota", applied(conn))

    def test_store_opens_through_the_runner(self) -> None:
        store = SqliteStore(":memory:")
        self.assertEqual(applied(store._conn), [name for name, _ in available()])


class DeprecatedTest(unittest.TestCase):
    def test_warns_and_still_runs(self) -> None:
        @tempo_deprecated("usar otra cosa")
        def old(x: int) -> int:
            return x + 1

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertEqual(old(1), 2)
        [warning] = caught
        self.assertIs(warning.category, DeprecationWarning)
        self.assertIn("usar otra cosa", str(warning.message))
        self.assertEqual(getattr(old, "__deprecated__"), "usar otra cosa")


if __name__ == "__main__":
    unittest.main()
