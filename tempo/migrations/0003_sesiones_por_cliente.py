"""Las sesiones y los reportes guardados pasan a pertenecer a un cliente.

`sessions.client_id` reemplaza a `sessions.project_id`: cada sesion toma el
cliente de su proyecto, y las de proyectos sin cliente quedan en el cliente
"Sin cliente", que se crea aca. Al terminar ninguna sesion queda sin cliente.

`client_id` es opcional en el esquema porque SQLite no permite agregar con
ADD COLUMN una columna NOT NULL con REFERENCES; `Tempo` lo exige al escribir.
Las columnas se agregan y se quitan en el lugar, sin recrear las tablas.
La tabla `projects` no cambia.
"""

from __future__ import annotations

import sqlite3

FALLBACK_CLIENT = "Sin cliente"


def apply(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT OR IGNORE INTO clients(name) VALUES (?)", (FALLBACK_CLIENT,))
    (fallback_id,) = conn.execute(
        "SELECT id FROM clients WHERE name = ?", (FALLBACK_CLIENT,)
    ).fetchone()
    conn.execute("ALTER TABLE sessions ADD COLUMN client_id INTEGER REFERENCES clients(id)")
    conn.execute(
        "UPDATE sessions SET client_id = COALESCE("
        " (SELECT client_id FROM projects WHERE projects.id = sessions.project_id), ?)",
        (fallback_id,),
    )
    conn.execute("ALTER TABLE sessions DROP COLUMN project_id")
    # Los reportes guardados antes de esta migracion eran de todos los proyectos:
    # quedan con client_id NULL.
    conn.execute("ALTER TABLE exports ADD COLUMN client_id INTEGER REFERENCES clients(id)")
    conn.execute("ALTER TABLE exports RENAME COLUMN exported_at TO timestamp")
