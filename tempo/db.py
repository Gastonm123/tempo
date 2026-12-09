"""Persistencia: interfaz `Store` y su implementacion SQLite.

Es el unico modulo que escribe SQL, junto con `tempo.migrations`, que crea y
transforma el esquema. Las fechas se guardan como texto ISO-8601 en UTC (con
fecha, hora y offset): asi se comparan correctamente como texto y no dependen
de cambios de horario. Al leerlas se devuelven con zona horaria;
la conversion a hora local la hace quien las muestra.

Las excepciones de sqlite3 que corresponden a fallas esperables (por ejemplo
la regla de una sola sesion activa) se convierten en `Err` aca. Cualquier otra
excepcion es inesperada y no se atrapa.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from tempo.deprecation import PROJECTS_DEPRECATED, tempo_deprecated
from tempo.migrations import migrate
from tempo.models import Client, Pause, Project, Session, Settings
from tempo.result import (
    ClientNameTaken,
    Err,
    Ok,
    ProjectNameTaken,
    Result,
    SessionAlreadyActive,
)
from tempo.sessions import Span


def to_db(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def from_db(text: str) -> datetime:
    return datetime.fromisoformat(text)


class Store(Protocol):
    def transaction(self) -> AbstractContextManager[None]:
        """Agrupa varias operaciones de forma atomica."""
        ...

    # Clientes
    def add_client(self, name: str) -> Result[Client, ClientNameTaken]: ...
    def get_client(self, client_id: int) -> Client | None: ...
    def find_client(self, name: str) -> Client | None: ...
    def list_clients(self, *, include_archived: bool) -> list[Client]: ...
    def rename_client(self, client_id: int, name: str) -> Result[None, ClientNameTaken]: ...
    def set_client_archived(self, client_id: int, archived: bool) -> None: ...

    # Proyectos (deprecados: las sesiones se registran a un cliente)
    def add_project(
        self, name: str, client_id: int | None, description: str
    ) -> Result[Project, ProjectNameTaken]: ...
    def get_project(self, project_id: int) -> Project | None: ...
    def find_project(self, name: str) -> Project | None: ...
    def list_projects(
        self, *, include_archived: bool, client_id: int | None = None
    ) -> list[Project]: ...
    def update_project(
        self, project_id: int, *, name: str, description: str
    ) -> Result[None, ProjectNameTaken]: ...
    def set_project_archived(self, project_id: int, archived: bool) -> None: ...

    # Sesiones
    def add_session(
        self, client_id: int, description: str, start_at: datetime, duration_s: int
    ) -> Result[Session, SessionAlreadyActive]: ...
    def get_session(self, session_id: int) -> Session | None: ...
    def active_session(self) -> Session | None: ...
    def sessions_between(
        self,
        start: datetime,
        end: datetime,
        client_id: int | None = None,
        limit: int | None = None,
    ) -> list[Session]:
        """Sesiones con inicio en [start, end), ordenadas por inicio."""
        ...
    def update_session(
        self,
        session_id: int,
        *,
        client_id: int,
        description: str,
        start_at: datetime,
        duration_s: int,
        end_at: datetime | None,
    ) -> None: ...
    def delete_session(self, session_id: int) -> None: ...

    # Pausas
    def open_pause(self, session_id: int, start_at: datetime) -> None: ...
    def close_pause(self, session_id: int, end_at: datetime) -> None: ...
    def add_closed_pause(self, session_id: int, start_at: datetime, end_at: datetime) -> None: ...
    def replace_pauses(self, session_id: int, pauses: Sequence[Span]) -> None: ...

    # Reportes guardados
    def add_export(self, month: str, client_id: int, timestamp: datetime) -> None:
        """Registra un export; cada export agrega una fila, aunque se repita el mes."""
        ...
    def is_month_locked(self, month: str) -> bool:
        """Deprecado: los meses exportados ya no se bloquean."""
        ...
    def exported_months(self) -> list[str]:
        """Deprecado. Meses con al menos un reporte guardado, ordenados."""
        ...

    # Configuracion
    def settings(self) -> Settings:
        """Configuracion guardada; lo que no se guardo toma su valor por defecto."""
        ...
    def set_alarm(self, enabled: bool) -> None: ...
    def set_default_client(self, client_id: int) -> None: ...
    def set_default_work(self, text: str) -> None: ...


class SqliteStore(Store):
    def __init__(self, path: Path | str) -> None:
        # isolation_level=None: autocommit fuera de transaction(); las
        # transacciones se abren explicitamente con BEGIN IMMEDIATE.
        self._conn = sqlite3.connect(str(path), isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if str(path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        migrate(self._conn)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        if self._conn.in_transaction:
            yield  # ya hay una transaccion abierta: se une a ella
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def transaction(self) -> AbstractContextManager[None]:
        return self._transaction()

    # --- Clientes -----------------------------------------------------------

    @staticmethod
    def _client(row: sqlite3.Row) -> Client:
        return Client(id=row["id"], name=row["name"], archived=bool(row["archived"]))

    def add_client(self, name: str) -> Result[Client, ClientNameTaken]:
        try:
            cursor = self._conn.execute("INSERT INTO clients(name) VALUES (?)", (name,))
        except sqlite3.IntegrityError as error:
            if "clients.name" in str(error):
                return Err(ClientNameTaken(name))
            raise
        assert cursor.lastrowid is not None
        return Ok(Client(id=cursor.lastrowid, name=name, archived=False))

    def get_client(self, client_id: int) -> Client | None:
        row = self._conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        return None if row is None else self._client(row)

    def find_client(self, name: str) -> Client | None:
        row = self._conn.execute("SELECT * FROM clients WHERE name = ?", (name,)).fetchone()
        return None if row is None else self._client(row)

    def list_clients(self, *, include_archived: bool) -> list[Client]:
        sql = "SELECT * FROM clients"
        if not include_archived:
            sql += " WHERE archived = 0"
        return [self._client(row) for row in self._conn.execute(sql + " ORDER BY name")]

    def rename_client(self, client_id: int, name: str) -> Result[None, ClientNameTaken]:
        try:
            self._conn.execute("UPDATE clients SET name = ? WHERE id = ?", (name, client_id))
        except sqlite3.IntegrityError as error:
            if "clients.name" in str(error):
                return Err(ClientNameTaken(name))
            raise
        return Ok(None)

    def set_client_archived(self, client_id: int, archived: bool) -> None:
        self._conn.execute(
            "UPDATE clients SET archived = ? WHERE id = ?", (int(archived), client_id)
        )

    # --- Proyectos ----------------------------------------------------------

    _PROJECT_SELECT = """
        SELECT p.*, c.name AS client_name
        FROM projects p LEFT JOIN clients c ON c.id = p.client_id
    """

    @staticmethod
    def _project(row: sqlite3.Row) -> Project:
        return Project(
            id=row["id"],
            name=row["name"],
            client_id=row["client_id"],
            client_name=row["client_name"],
            description=row["description"],
            archived=bool(row["archived"]),
        )

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def add_project(
        self, name: str, client_id: int | None, description: str
    ) -> Result[Project, ProjectNameTaken]:
        try:
            cursor = self._conn.execute(
                "INSERT INTO projects(name, client_id, description) VALUES (?, ?, ?)",
                (name, client_id, description),
            )
        except sqlite3.IntegrityError as error:
            if "projects.name" in str(error):
                return Err(ProjectNameTaken(name))
            raise
        assert cursor.lastrowid is not None
        project = self.get_project(cursor.lastrowid)
        assert project is not None
        return Ok(project)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def get_project(self, project_id: int) -> Project | None:
        row = self._conn.execute(
            self._PROJECT_SELECT + " WHERE p.id = ?", (project_id,)
        ).fetchone()
        return None if row is None else self._project(row)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def find_project(self, name: str) -> Project | None:
        row = self._conn.execute(self._PROJECT_SELECT + " WHERE p.name = ?", (name,)).fetchone()
        return None if row is None else self._project(row)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def list_projects(
        self, *, include_archived: bool, client_id: int | None = None
    ) -> list[Project]:
        conditions: list[str] = []
        params: list[object] = []
        if not include_archived:
            conditions.append("p.archived = 0")
        if client_id is not None:
            conditions.append("p.client_id = ?")
            params.append(client_id)
        sql = self._PROJECT_SELECT
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        return [self._project(row) for row in self._conn.execute(sql + " ORDER BY p.name", params)]

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def update_project(
        self, project_id: int, *, name: str, description: str
    ) -> Result[None, ProjectNameTaken]:
        try:
            self._conn.execute(
                "UPDATE projects SET name = ?, description = ? WHERE id = ?",
                (name, description, project_id),
            )
        except sqlite3.IntegrityError as error:
            if "projects.name" in str(error):
                return Err(ProjectNameTaken(name))
            raise
        return Ok(None)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def set_project_archived(self, project_id: int, archived: bool) -> None:
        self._conn.execute(
            "UPDATE projects SET archived = ? WHERE id = ?", (int(archived), project_id)
        )

    # --- Sesiones -----------------------------------------------------------

    _SESSION_SELECT = """
        SELECT s.*, c.name AS client_name
        FROM sessions s
        LEFT JOIN clients c ON c.id = s.client_id
    """

    def _sessions(self, rows: list[sqlite3.Row]) -> list[Session]:
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        marks = ",".join("?" * len(ids))
        pauses: dict[int, list[Pause]] = {}
        for pause in self._conn.execute(
            f"SELECT * FROM pauses WHERE session_id IN ({marks}) ORDER BY start_at", ids
        ):
            pauses.setdefault(pause["session_id"], []).append(
                Pause(
                    id=pause["id"],
                    start=from_db(pause["start_at"]),
                    end=None if pause["end_at"] is None else from_db(pause["end_at"]),
                )
            )
        return [
            Session(
                id=row["id"],
                client_id=row["client_id"],
                client_name=row["client_name"],
                description=row["description"],
                start_at=from_db(row["start_at"]),
                duration_s=row["duration_s"],
                end_at=None if row["end_at"] is None else from_db(row["end_at"]),
                pauses=tuple(pauses.get(row["id"], [])),
            )
            for row in rows
        ]

    def add_session(
        self, client_id: int, description: str, start_at: datetime, duration_s: int
    ) -> Result[Session, SessionAlreadyActive]:
        try:
            cursor = self._conn.execute(
                "INSERT INTO sessions(client_id, description, start_at, duration_s)"
                " VALUES (?, ?, ?, ?)",
                (client_id, description, to_db(start_at), duration_s),
            )
        except sqlite3.IntegrityError as error:
            if "one_active" in str(error):
                active = self.active_session()
                assert active is not None
                return Err(SessionAlreadyActive(active.id))
            raise
        assert cursor.lastrowid is not None
        session = self.get_session(cursor.lastrowid)
        assert session is not None
        return Ok(session)

    def get_session(self, session_id: int) -> Session | None:
        rows = self._conn.execute(
            self._SESSION_SELECT + " WHERE s.id = ?", (session_id,)
        ).fetchall()
        sessions = self._sessions(rows)
        return sessions[0] if sessions else None

    def active_session(self) -> Session | None:
        rows = self._conn.execute(self._SESSION_SELECT + " WHERE s.end_at IS NULL").fetchall()
        sessions = self._sessions(rows)
        return sessions[0] if sessions else None

    def sessions_between(
        self,
        start: datetime,
        end: datetime,
        client_id: int | None = None,
        limit: int | None = None,
    ) -> list[Session]:
        sql = self._SESSION_SELECT + " WHERE s.start_at >= ? AND s.start_at < ?"
        params: list[object] = [to_db(start), to_db(end)]
        if client_id is not None:
            sql += " AND s.client_id = ?"
            params.append(client_id)
        if limit is not None:
            # Las mas recientes, devueltas en orden cronologico.
            sql = f"SELECT * FROM ({sql} ORDER BY s.start_at DESC LIMIT ?) ORDER BY start_at"
            params.append(limit)
        else:
            sql += " ORDER BY s.start_at"
        return self._sessions(self._conn.execute(sql, params).fetchall())

    def update_session(
        self,
        session_id: int,
        *,
        client_id: int,
        description: str,
        start_at: datetime,
        duration_s: int,
        end_at: datetime | None,
    ) -> None:
        self._conn.execute(
            "UPDATE sessions SET client_id = ?, description = ?, start_at = ?,"
            " duration_s = ?, end_at = ? WHERE id = ?",
            (
                client_id,
                description,
                to_db(start_at),
                duration_s,
                None if end_at is None else to_db(end_at),
                session_id,
            ),
        )

    def delete_session(self, session_id: int) -> None:
        self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    # --- Pausas -------------------------------------------------------------

    def open_pause(self, session_id: int, start_at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO pauses(session_id, start_at) VALUES (?, ?)",
            (session_id, to_db(start_at)),
        )

    def close_pause(self, session_id: int, end_at: datetime) -> None:
        self._conn.execute(
            "UPDATE pauses SET end_at = ? WHERE session_id = ? AND end_at IS NULL",
            (to_db(end_at), session_id),
        )

    def add_closed_pause(self, session_id: int, start_at: datetime, end_at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO pauses(session_id, start_at, end_at) VALUES (?, ?, ?)",
            (session_id, to_db(start_at), to_db(end_at)),
        )

    def replace_pauses(self, session_id: int, pauses: Sequence[Span]) -> None:
        self._conn.execute("DELETE FROM pauses WHERE session_id = ?", (session_id,))
        for pause in pauses:
            self._conn.execute(
                "INSERT INTO pauses(session_id, start_at, end_at) VALUES (?, ?, ?)",
                (
                    session_id,
                    to_db(pause.start),
                    None if pause.end is None else to_db(pause.end),
                ),
            )

    # --- Reportes guardados -------------------------------------------------

    def add_export(self, month: str, client_id: int, timestamp: datetime) -> None:
        self._conn.execute(
            "INSERT INTO exports(month, client_id, timestamp) VALUES (?, ?, ?)",
            (month, client_id, to_db(timestamp)),
        )

    @tempo_deprecated("los meses exportados ya no se bloquean")
    def is_month_locked(self, month: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM exports WHERE month = ? LIMIT 1", (month,))
        return row.fetchone() is not None

    @tempo_deprecated("los meses exportados ya no se bloquean")
    def exported_months(self) -> list[str]:
        rows = self._conn.execute("SELECT DISTINCT month FROM exports ORDER BY month")
        return [row["month"] for row in rows]

    # --- Configuracion ------------------------------------------------------

    def settings(self) -> Settings:
        values = {row["key"]: row["value"] for row in self._conn.execute(
            "SELECT key, value FROM settings")}
        client = values.get("client")
        return Settings(alarm=values.get("alarm", "on") == "on",
                        client_id=None if client is None else int(client),
                        work=values.get("work"))

    def _set(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def set_alarm(self, enabled: bool) -> None:
        self._set("alarm", "on" if enabled else "off")

    def set_default_client(self, client_id: int) -> None:
        self._set("client", str(client_id))

    def set_default_work(self, text: str) -> None:
        self._set("work", text)
