"""Tabla `settings`: configuracion del usuario que se cambia desde la CLI.

Cada fila es una clave y su valor como texto. Una clave sin fila toma su valor
por defecto (ver `SqliteStore.settings`), asi que la tabla nace vacia.
"""

from __future__ import annotations

import sqlite3


def apply(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
