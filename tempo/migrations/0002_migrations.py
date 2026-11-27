"""Registro de migraciones aplicadas.

Crea la tabla `migrations` y registra esta migracion y la anterior, que corrio
antes de que existiera donde anotarla.
"""

from __future__ import annotations

import sqlite3

from tempo.migrations import applied_at_now


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    now = applied_at_now()
    conn.executemany(
        "INSERT INTO migrations(name, applied_at) VALUES (?, ?)",
        [("0001_inicial", now), ("0002_migrations", now)],
    )
