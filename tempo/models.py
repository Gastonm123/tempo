"""Datos del dominio que devuelven el store y Tempo (inmutables)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from tempo.sessions import Span


@dataclass(frozen=True, slots=True)
class Client:
    id: int
    name: str
    archived: bool


@dataclass(frozen=True, slots=True)
class Settings:
    """Configuracion del usuario guardada en la base (`tempo config`)."""

    alarm: bool = True  # False: el vencimiento se avisa con un aviso comun
    client_id: int | None = None  # cliente de `tempo start`; None = sin configurar
    work: str | None = None  # trabajo realizado de `tempo start`; None = sin configurar


@dataclass(frozen=True, slots=True)
class Project:
    """Deprecado: las sesiones se registran a un cliente. La tabla `projects`
    se conserva, pero ya no se usa."""

    id: int
    name: str
    client_id: int | None
    client_name: str | None
    description: str
    archived: bool


@dataclass(frozen=True, slots=True)
class Pause(Span):
    id: int
    start: datetime
    end: datetime | None  # None = pausa abierta


@dataclass(frozen=True, slots=True)
class Session:
    id: int
    # Siempre hay cliente: en el esquema la columna es opcional (ver la migracion
    # 0003_sesiones_por_cliente), pero Tempo nunca escribe una sesion sin cliente.
    client_id: int
    client_name: str
    description: str
    start_at: datetime
    duration_s: int
    end_at: datetime | None  # None = sesion abierta
    pauses: tuple[Pause, ...]

    @property
    def is_open(self) -> bool:
        return self.end_at is None
