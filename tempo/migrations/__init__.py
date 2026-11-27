"""Migraciones del esquema, una por modulo, aplicadas en orden por nombre.

Cada modulo se llama `NNNN_descripcion.py` y expone `apply(conn)`. Una migracion
que ya se publico no se modifica: cualquier cambio de esquema o de datos va en una
migracion nueva con el numero siguiente.

La tabla `migrations` (la crea `0002_migrations`) registra las aplicadas y es la
que decide que falta correr. Si todavia no existe, se corren todas desde la
primera; por eso `0001_inicial` es idempotente y no falla sobre una base que ya
tiene el esquema. `PRAGMA user_version` queda con el numero de la ultima
aplicada, solo como dato para inspeccionar la base: no se usa para decidir.
"""

from __future__ import annotations

import importlib
import pkgutil
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

type Migration = tuple[str, Callable[[sqlite3.Connection], None]]


def available() -> list[Migration]:
    """Migraciones del paquete, ordenadas por nombre."""
    names = sorted(info.name for info in pkgutil.iter_modules(__path__))
    return [(name, importlib.import_module(f"{__name__}.{name}").apply) for name in names]


def applied_at_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _has_registry(conn: sqlite3.Connection) -> bool:
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'migrations'"
    ).fetchone()
    return found is not None


def _applied(conn: sqlite3.Connection) -> set[str]:
    if not _has_registry(conn):
        return set()
    return {row[0] for row in conn.execute("SELECT name FROM migrations")}


def migrate(conn: sqlite3.Connection, migrations: list[Migration] | None = None) -> None:
    """Aplica las migraciones pendientes, cada una en su propia transaccion.

    `conn` tiene que estar en autocommit (isolation_level=None). Lo aplicado se
    vuelve a leer dentro de cada transaccion: si otro proceso abre la base al
    mismo tiempo, espera el lock y despues no repite lo que el primero ya aplico.
    """
    for name, apply in available() if migrations is None else migrations:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if name not in _applied(conn):
                apply(conn)
                # Hasta que corre 0002_migrations no hay donde registrarla; esa
                # migracion registra tambien las anteriores.
                if _has_registry(conn):
                    conn.execute("INSERT OR IGNORE INTO migrations(name, applied_at)"
                                 " VALUES (?, ?)", (name, applied_at_now()))
                conn.execute(f"PRAGMA user_version = {int(name[:4])}")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
