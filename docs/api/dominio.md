# Dominio: `Tempo`

`core.Tempo` es la API estable de la aplicación. La CLI es una capa delgada encima y los tests la usan directamente.

```python
Tempo(
    store: Store,
    clock: Clock,
    supervisor: Supervisor,
    *,
    saved_reports: ReportStore,   # destino por defecto de los exports (reports/)
    loose_reports: ReportStore,   # exports con --output
)
```

Contrato:

- No pregunta ni imprime. Las decisiones del usuario llegan como parámetros (el cliente de una sesión, el destino de un export).
- Las fallas esperables se devuelven como `Err` con un tipo concreto. Ver la tabla al final.
- Cada operación que escribe corre completa, validación incluida, en una transacción `BEGIN IMMEDIATE` (`@atomic_write`) y valida antes de la primera escritura. Ver [concurrencia](persistencia.md#concurrencia).
- Después de cada operación que escribe llama a `supervisor.sync()`, para que el proceso de aviso relea la base. Las lecturas no lo llaman; para eso está `ensure_notifier()`.
- La hora local es la zona del reloj inyectado (`clock.now().tzinfo`), no la del sistema. En los tests eso hace los resultados independientes de la máquina.

Los detalles de comportamiento de cada operación están en [sesiones.md](../sesiones.md) y [reportes.md](../reportes.md); acá van las firmas y lo que devuelven. Lo marcado como deprecado lleva `@tempo_deprecated` y el código vivo no lo llama (ver [arquitectura](../arquitectura.md#deprecación)).

## Proceso de aviso

| Método | |
|---|---|
| `ensure_notifier() -> None` | `supervisor.sync()` sin escribir nada. La CLI lo llama al inicio de cada comando, así un proceso de aviso caído se relanza también con una lectura |

## Tiempo

| Método | |
|---|---|
| `now() -> datetime` | `clock.now()` |
| `local(moment) -> datetime` | Convierte a la zona del reloj |
| `month_of(moment) -> str` | `AAAA-MM` del momento en hora local |
| `worked_s(session) -> int` | Trabajado hasta el fin, o hasta ahora si sigue abierta |
| `paused_s(session) -> int` | Pausado hasta el fin, o hasta ahora |

## Sesión activa

```python
@dataclass(frozen=True)
class ActiveStatus:
    session: Session
    state: SessionState   # kind, worked_s, remaining_s, expires_at, paused_since
```

| Método | Ok | Err |
|---|---|---|
| `status()` | `ActiveStatus` | `NoActiveSession` |
| `start(client_id, duration_s, description)` | `ActiveStatus` | `ClientNotFound`, `ClientArchived`, `EmptyDescription`, `SessionAlreadyActive` |
| `pause()` | `ActiveStatus` | `NoActiveSession`, `SessionExpired`, `AlreadyPaused` |
| `resume()` | `ActiveStatus` | `NoActiveSession`, `NotPaused` |
| `extend(seconds)` | `ActiveStatus` | `NoActiveSession` |
| `stop(description \| None)` | `Session` cerrada | `NoActiveSession`, `EmptyDescription` |

## Sesiones

| Método | Ok | Err |
|---|---|---|
| `list_sessions(since, client_id=None, limit=None)` | `list[Session]` con inicio en `[since, ahora + 1 d)` | — |
| `sessions_between(start, end, client_id=None)` | `list[Session]` | — |
| `get_session(id)` | `Session` | `SessionNotFound` |
| `edit_session(id, *, client_id, description, start_at, end_at)` | `Session` | `SessionNotFound`, `SessionIsActive`, `InvalidInterval`, `ClientNotFound`, `EmptyDescription` |
| `delete_session(id)` | `None` | `SessionNotFound` |
| `is_month_locked(month)` | deprecado | — |

## Clientes

| Método | Ok | Err |
|---|---|---|
| `add_client(name)` | `Client` | `InvalidName`, `ClientNameTaken` |
| `get_client(id)` | `Client` | `ClientNotFound` |
| `find_client(name)` | `Client` (incluye archivados) | `ClientNotFound` |
| `list_clients(*, include_archived=False)` | `list[Client]` | — |
| `edit_client(id, name)` | `None` | `ClientNotFound`, `InvalidName`, `ClientNameTaken` |
| `archive_client(id)` | `()` | `ClientNotFound`, `ClientArchived` |
| `unarchive_client(id)` | `None` | `ClientNotFound`, `ClientNotArchived` |
| `client_locked_month(id)` | deprecado | — |
| `client_projects(id)` | deprecado | — |

`archive_client(id, cascade=...)` está deprecado: con `cascade` archivaba también los proyectos activos del cliente y los devolvía, o fallaba con `ClientHasActiveProjects`.

## Proyectos (deprecados)

Todos llevan `@tempo_deprecated`. `project_locked_month` lanza `NotImplementedError`, porque las sesiones ya no guardan proyecto.

| Método | Ok | Err |
|---|---|---|
| `add_project(name, client_id \| None, description)` | `Project` | `InvalidName`, `ClientNotFound`, `ClientArchived`, `ProjectNameTaken` |
| `find_project(name)` | `Project` (incluye archivados) | `ProjectNotFound` |
| `find_projects(names)` | `list[Project]` en el orden pedido | `ProjectNotFound` del primero que falte |
| `list_projects(*, include_archived=False)` | `list[Project]` | — |
| `project_locked_month(id)` | `str \| None`: primer mes exportado con sesiones del proyecto | — |
| `edit_project(id, *, name, description)` | `None` | `ProjectNotFound`, `InvalidName`, `ProjectNameTaken` |
| `archive_project(id)` | `None` | `ProjectNotFound`, `ProjectArchived` |
| `unarchive_project(id, *, with_client)` | `None` | `ProjectNotFound`, `ProjectNotArchived`, `ClientArchived` |

## Reportes

| Método | Ok | Err |
|---|---|---|
| `report(start, end, client)` | `Report` de las sesiones cerradas del cliente con inicio en `[start, end)` | — |
| `month_report(month, client)` | `Report` del mes, cualquiera sea | `OpenSessionInMonth`, `EmptyMonth` |
| `check_month_closed(month)` | deprecado: los meses en curso también se exportan | — |
| `export_month(month, client_id, fmt, output)` | `Path` del archivo escrito | `ClientNotFound`, las de `month_report` |
| `export_month_filtered(...)` | deprecado; lanza `NotImplementedError` | — |

`fmt` es `Literal["csv", "md"]`. `output=None` escribe `reports/tempo-AAAA-MM-<cliente>.<fmt>` (`core.report_file_name`); con una ruta, escribe ahí. En los dos casos se sobrescribe. `core.output_format(path, requested)` deduce el formato de la extensión de `output` y da `InvalidOutput` o `FormatMismatch`.

## Configuración

| Método | Ok | Err |
|---|---|---|
| `settings()` | `Settings` (no es `Result`) | — |
| `set_alarm(enabled)` | `None`; avisa al supervisor | — (`Never`) |
| `set_default_client(name)` | `Client` guardado como cliente de `start`; avisa al supervisor | `InvalidName`, `ClientNotFound`, `ClientArchived` |
| `default_client()` | `Client \| None` (`None` = sin configurar); incluye archivados | `DefaultClientMissing` |
| `set_default_work(text)` | `str` guardado, sin espacios en los extremos; avisa al supervisor | `EmptyDescription` |

## Fallas

Todas son dataclasses `frozen` en `result.py`; `DomainError` es su unión.

| Tipo | Campos | Origen |
|---|---|---|
| `InvalidDuration` | `text` | `durations.parse` |
| `InvalidDate` | `text` | parseo de fechas en la CLI |
| `InvalidMonth` | `text` | `report.parse_month` |
| `InvalidName` | `text` | nombre vacío |
| `ProjectNameTaken` | `name` | `UNIQUE` de proyectos |
| `ClientNameTaken` | `name` | `UNIQUE` de clientes |
| `EmptyDescription` | — | trabajo realizado vacío al iniciar, cerrar o editar una sesión |
| `SessionAlreadyActive` | `session_id` | `one_active` |
| `NoActiveSession` | — | |
| `SessionNotFound` | `session_id` | |
| `SessionIsActive` | `session_id` | edición de una sesión abierta |
| `AlreadyPaused` | `since` | |
| `NotPaused` | — | |
| `SessionExpired` | `expired_at` | pausa sobre una sesión vencida |
| `ProjectNotFound` | `name` (o el id como texto) | |
| `ProjectArchived` | `name` | archivar de nuevo un proyecto (deprecado) |
| `ProjectNotArchived` | `name` | desarchivar un proyecto activo |
| `ClientNotFound` | `name` (o el id como texto) | |
| `DefaultClientMissing` | `client_id` | el cliente por defecto guardado ya no existe |
| `ClientArchived` | `name` | iniciar en un cliente archivado o archivarlo de nuevo |
| `ClientNotArchived` | `name` | desarchivar un cliente activo |
| `ClientHasActiveProjects` | `projects: tuple[str, ...]` | `archive_client(cascade=False)`, deprecado |
| `InvalidInterval` | `start`, `end` | `end <= start` al editar |
| `MonthLocked` | `month` | ya no se produce: los meses exportados no se bloquean |
| `MonthNotClosed` | `month` | ya no se produce: se exporta cualquier mes |
| `OpenSessionInMonth` | `month`, `session_id` | |
| `EmptyMonth` | `month` | |
| `FileExists` | `path` | `ReportStore.save` sin `overwrite` sobre un archivo existente; los exports siempre sobrescriben |
| `InvalidOutput` | `path` | `--output` sin extensión `.csv` ni `.md` |
| `FormatMismatch` | `path`, `fmt` | `--output` con una extensión distinta del formato pedido |

`AlertFailed(reason)` también está en `result.py` pero no es parte de `DomainError`: la produce el `Alerter` y solo se registra en el log del proceso de aviso.
