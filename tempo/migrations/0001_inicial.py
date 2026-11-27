"""Esquema inicial: clientes, proyectos, sesiones, pausas y reportes guardados.

Idempotente (todo con IF NOT EXISTS): las bases creadas antes de que existiera la
tabla `migrations` ya tienen este esquema, y el runner vuelve a correr esta
migracion sobre ellas sin cambiar nada.
"""

from __future__ import annotations

import sqlite3

STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS clients (
        id       INTEGER PRIMARY KEY,
        name     TEXT    NOT NULL UNIQUE,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS projects (
        id          INTEGER PRIMARY KEY,
        name        TEXT    NOT NULL UNIQUE,
        client_id   INTEGER REFERENCES clients(id),
        description TEXT    NOT NULL DEFAULT '',
        archived    INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    )
    """,
    # El cliente de un proyecto se fija al crearlo y no se puede cambiar.
    """
    CREATE TRIGGER IF NOT EXISTS project_client_immutable
    BEFORE UPDATE OF client_id ON projects
    WHEN OLD.client_id IS NOT NEW.client_id
    BEGIN
        SELECT RAISE(ABORT, 'project client is immutable');
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL REFERENCES projects(id),
        description TEXT    NOT NULL DEFAULT '',
        start_at    TEXT    NOT NULL,
        duration_s  INTEGER NOT NULL CHECK (duration_s > 0),
        end_at      TEXT,
        CHECK (end_at IS NULL OR end_at >= start_at)
    )
    """,
    # Como maximo una sesion abierta.
    "CREATE UNIQUE INDEX IF NOT EXISTS one_active ON sessions((1)) WHERE end_at IS NULL",
    "CREATE INDEX IF NOT EXISTS sessions_start ON sessions(start_at)",
    """
    CREATE TABLE IF NOT EXISTS pauses (
        id         INTEGER PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        start_at   TEXT    NOT NULL,
        end_at     TEXT,
        CHECK (end_at IS NULL OR end_at >= start_at)
    )
    """,
    # Como maximo una pausa abierta por sesion.
    "CREATE UNIQUE INDEX IF NOT EXISTS one_open_pause ON pauses(session_id) WHERE end_at IS NULL",
    # Una fila por reporte guardado.
    """
    CREATE TABLE IF NOT EXISTS exports (
        id          INTEGER PRIMARY KEY,
        month       TEXT NOT NULL,
        exported_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS exports_month ON exports(month)",
)


def apply(conn: sqlite3.Connection) -> None:
    for statement in STATEMENTS:
        conn.execute(statement)
