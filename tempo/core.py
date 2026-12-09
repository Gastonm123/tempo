"""Tempo: la API estable con la logica de negocio.

No pregunta ni imprime nada. Las decisiones llegan como parametros
obligatorios y las fallas esperables se devuelven como `Err`. Despues de cada
escritura avisa al supervisor para que el proceso de aviso relea la base.

Regla interna: cada operacion valida todo antes de escribir, asi nunca queda
una escritura a medias que haya que deshacer.
"""

from __future__ import annotations

import functools
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Concatenate, Literal, Never

from tempo import sessions as calc
from tempo.clock import Clock
from tempo.db import Store
from tempo.deprecation import PROJECTS_DEPRECATED, tempo_deprecated
from tempo.models import Client, Project, Session, Settings
from tempo.report import (
    CsvRenderer,
    MarkdownRenderer,
    Renderer,
    Report,
    build_report,
    month_bounds,
    render_to_text,
    slug,
)
from tempo.result import (
    AlreadyPaused,
    ClientArchived,
    ClientHasActiveProjects,
    ClientNameTaken,
    ClientNotArchived,
    ClientNotFound,
    DefaultClientMissing,
    EmptyDescription,
    EmptyMonth,
    Err,
    FileExists,
    FormatMismatch,
    InvalidInterval,
    InvalidName,
    InvalidOutput,
    MonthNotClosed,
    NoActiveSession,
    NotPaused,
    Ok,
    OpenSessionInMonth,
    ProjectArchived,
    ProjectNameTaken,
    ProjectNotArchived,
    ProjectNotFound,
    Result,
    SessionAlreadyActive,
    SessionExpired,
    SessionIsActive,
    SessionNotFound,
)
from tempo.sessions import Interval, SessionState
from tempo.store_files import ReportStore
from tempo.supervisor import Supervisor

type StartError = SessionAlreadyActive | ClientNotFound | ClientArchived | EmptyDescription
type PauseError = NoActiveSession | AlreadyPaused | SessionExpired
type EditError = (SessionNotFound | SessionIsActive | InvalidInterval | ClientNotFound
                  | EmptyDescription)
type DeleteError = SessionNotFound
type ExportError = OpenSessionInMonth | EmptyMonth
type Format = Literal["csv", "md"]

RENDERERS: dict[Format, Renderer] = {"csv": CsvRenderer(), "md": MarkdownRenderer()}


@dataclass(frozen=True, slots=True)
class ActiveStatus:
    session: Session
    state: SessionState


def clean_name(text: str) -> Result[str, InvalidName]:
    name = text.strip()
    return Ok(name) if name else Err(InvalidName(text))


def clean_description(text: str) -> Result[str, EmptyDescription]:
    description = text.strip()
    return Ok(description) if description else Err(EmptyDescription())


def output_format(
    path: str, requested: Format | None
) -> Result[Format, InvalidOutput | FormatMismatch]:
    """Formato de un export a `path`: lo define la extension (.csv o .md). Si
    ademas se pidio un formato, tiene que coincidir con ella."""
    suffix = Path(path).suffix.lower()
    if suffix not in (".csv", ".md"):
        return Err(InvalidOutput(path))
    fmt: Format = "csv" if suffix == ".csv" else "md"
    if requested is not None and requested != fmt:
        return Err(FormatMismatch(path, requested))
    return Ok(fmt)


def report_file_name(month: str, client: str, fmt: Format) -> str:
    """Nombre del reporte guardado en reports/: tempo-AAAA-MM-<cliente>.<formato>."""
    return f"tempo-{month}-{slug(client)}.{fmt}"


def atomic_write[**P, T, E](
    method: Callable[Concatenate[Tempo, P], Result[T, E]],
) -> Callable[Concatenate[Tempo, P], Result[T, E]]:
    """Escritura atomica de Tempo: transaccion y aviso al supervisor, en ese orden.

    Corre el metodo completo (lectura, validacion y escritura) en una sola transaccion.

    BEGIN IMMEDIATE toma el lock de escritura antes de leer: lo validado no puede
    cambiar hasta el COMMIT, porque SQLite admite un solo escritor. Las fallas se
    devuelven antes de escribir, asi que un Err hace COMMIT de una transaccion vacia.
    El supervisor se avisa despues del COMMIT y solo si hubo Ok: con WAL, el proceso
    de aviso solo ve lo confirmado.

    Las dos responsabilidades van juntas a proposito, para forzar ese orden. Si
    estuvieran en decoradores separados, el orden dependeria de como se apilan en
    cada metodo, y apilarlos al reves (SIGHUP antes del COMMIT) haria que el
    proceso de aviso relea el estado viejo sin que nada lo detecte.
    """

    def wrapper(self: Tempo, /, *args: P.args, **kwargs: P.kwargs) -> Result[T, E]:
        with self._store.transaction():
            result = method(self, *args, **kwargs)
        match result:
            case Ok():
                self._supervisor.sync()
            case Err():
                pass
        return result

    functools.update_wrapper(wrapper, method)  # nombre y docstring; el tipo no cambia
    return wrapper


class Tempo:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        supervisor: Supervisor,
        *,
        saved_reports: ReportStore,
        loose_reports: ReportStore,
    ) -> None:
        """`saved_reports`: destino por defecto de los exports (reports/).
        `loose_reports`: exports con una salida elegida, relativa al directorio
        actual o absoluta."""
        self._store = store
        self._clock = clock
        self._supervisor = supervisor
        self._saved_reports = saved_reports
        self._loose_reports = loose_reports

    # --- Utilidades de tiempo ---------------------------------------------

    def now(self) -> datetime:
        return self._clock.now()

    @property
    def _tz(self) -> tzinfo | None:
        return self._clock.now().tzinfo

    def local(self, moment: datetime) -> datetime:
        """Convierte un momento a la zona horaria local del reloj."""
        return moment.astimezone(self._tz)

    def month_of(self, moment: datetime) -> str:
        """Mes 'AAAA-MM' (hora local) al que pertenece un momento."""
        return self.local(moment).strftime("%Y-%m")

    def worked_s(self, session: Session) -> int:
        """Segundos trabajados: hasta el fin, o hasta ahora si sigue abierta."""
        if session.end_at is None:
            now = self._clock.now()
            return calc.session_state(
                session.start_at, session.duration_s, session.pauses, now
            ).worked_s
        return calc.worked_seconds(session.start_at, session.pauses, session.end_at)

    def paused_s(self, session: Session) -> int:
        until = session.end_at if session.end_at is not None else self._clock.now()
        return calc.paused_seconds(session.pauses, until)

    # --- Proceso de aviso ---------------------------------------------------

    def ensure_notifier(self) -> None:
        """Asegura que el proceso de aviso este vivo, aunque no haya escrituras.

        La CLI lo llama al inicio de cada comando: asi un proceso que murio (por
        ejemplo al reiniciar WSL) se relanza tambien con `status`, `list` o `report`.
        """
        self._supervisor.sync()

    # --- Sesion activa ------------------------------------------------------

    def _active(self) -> Result[ActiveStatus, NoActiveSession]:
        session = self._store.active_session()
        if session is None:
            return Err(NoActiveSession())
        state = calc.session_state(
            session.start_at, session.duration_s, session.pauses, self._clock.now()
        )
        return Ok(ActiveStatus(session, state))

    def _status_of(self, session_id: int) -> ActiveStatus:
        session = self._store.get_session(session_id)
        assert session is not None
        state = calc.session_state(
            session.start_at, session.duration_s, session.pauses, self._clock.now()
        )
        return ActiveStatus(session, state)

    def status(self) -> Result[ActiveStatus, NoActiveSession]:
        return self._active()

    @atomic_write
    def start(
        self, client_id: int, duration_s: int, description: str
    ) -> Result[ActiveStatus, StartError]:
        # El esquema admite sessions.client_id NULL (ver la migracion
        # 0003_sesiones_por_cliente); el cliente es obligatorio y se valida aca.
        client = self._store.get_client(client_id)
        if client is None:
            return Err(ClientNotFound(str(client_id)))
        if client.archived:
            return Err(ClientArchived(client.name))
        match clean_description(description):
            case Err() as empty:
                return empty
            case Ok(clean):
                pass
        added = self._store.add_session(client_id, clean, self._clock.now(), duration_s)
        match added:
            case Err():
                return added
            case Ok(session):
                return Ok(self._status_of(session.id))

    @atomic_write
    def pause(self) -> Result[ActiveStatus, PauseError]:
        match self._active():
            case Err() as missing:
                return missing
            case Ok(active):
                pass
        if active.state.kind == "expired":
            assert active.state.expires_at is not None
            return Err(SessionExpired(active.state.expires_at))
        if active.state.kind == "paused":
            assert active.state.paused_since is not None
            return Err(AlreadyPaused(active.state.paused_since))
        self._store.open_pause(active.session.id, self._clock.now())
        return Ok(self._status_of(active.session.id))

    @atomic_write
    def resume(self) -> Result[ActiveStatus, NoActiveSession | NotPaused]:
        match self._active():
            case Err() as missing:
                return missing
            case Ok(active):
                pass
        if active.state.kind != "paused":
            return Err(NotPaused())
        self._store.close_pause(active.session.id, self._clock.now())
        return Ok(self._status_of(active.session.id))

    @atomic_write
    def extend(self, seconds: int) -> Result[ActiveStatus, NoActiveSession]:
        """Suma tiempo en cualquier estado. Si ya vencio, el hueco no cuenta."""
        match self._active():
            case Err() as missing:
                return missing
            case Ok(active):
                pass
        session = active.session
        now = self._clock.now()
        if active.state.kind == "expired":
            assert active.state.expires_at is not None
            self._store.add_closed_pause(session.id, active.state.expires_at, now)
        self._store.update_session(
            session.id,
            client_id=session.client_id,
            description=session.description,
            start_at=session.start_at,
            duration_s=session.duration_s + seconds,
            end_at=None,
        )
        return Ok(self._status_of(session.id))

    @atomic_write
    def stop(
        self, description: str | None
    ) -> Result[Session, NoActiveSession | EmptyDescription]:
        """Cierra la sesion. Fin = ahora, o el vencimiento si ya vencio.

        `description` None conserva la descripcion cargada al iniciar.
        """
        match self._active():
            case Err() as missing:
                return missing
            case Ok(active):
                pass
        session = active.session
        final_description = session.description
        if description is not None:
            match clean_description(description):
                case Err() as empty:
                    return empty
                case Ok(final_description):
                    pass
        end = calc.effective_end(
            session.start_at, session.duration_s, session.pauses, self._clock.now()
        )
        if active.state.kind == "paused":
            self._store.close_pause(session.id, end)
        self._store.update_session(
            session.id,
            client_id=session.client_id,
            description=final_description,
            start_at=session.start_at,
            duration_s=session.duration_s,
            end_at=end,
        )
        stopped = self._store.get_session(session.id)
        assert stopped is not None
        return Ok(stopped)

    # --- Sesiones pasadas ---------------------------------------------------

    def list_sessions(
        self, since: datetime, client_id: int | None = None, limit: int | None = None
    ) -> list[Session]:
        until = self._clock.now() + timedelta(days=1)
        return self._store.sessions_between(since, until, client_id, limit)

    def sessions_between(
        self, start: datetime, end: datetime, client_id: int | None = None
    ) -> list[Session]:
        return self._store.sessions_between(start, end, client_id)

    def get_session(self, session_id: int) -> Result[Session, SessionNotFound]:
        session = self._store.get_session(session_id)
        return Err(SessionNotFound(session_id)) if session is None else Ok(session)

    @tempo_deprecated("los meses exportados ya no se bloquean")
    def is_month_locked(self, month: str) -> bool:
        return self._store.is_month_locked(month)

    @atomic_write
    def edit_session(
        self,
        session_id: int,
        *,
        client_id: int,
        description: str,
        start_at: datetime,
        end_at: datetime,
    ) -> Result[Session, EditError]:
        """Edita una sesion cerrada. Puede quedar en un cliente archivado (por
        ejemplo, al conservar el que ya tenia)."""
        session = self._store.get_session(session_id)
        if session is None:
            return Err(SessionNotFound(session_id))
        if session.is_open:
            return Err(SessionIsActive(session_id))
        if end_at <= start_at:
            return Err(InvalidInterval(start_at, end_at))
        # Cliente obligatorio aunque el esquema lo admita NULL (ver `start`).
        if self._store.get_client(client_id) is None:
            return Err(ClientNotFound(str(client_id)))
        match clean_description(description):
            case Err() as empty:
                return empty
            case Ok(clean):
                pass
        # Las pausas se recortan al nuevo intervalo; las que quedan afuera se descartan.
        pauses = [
            Interval(max(p.start, start_at), min(p.end, end_at))
            for p in session.pauses
            if p.end is not None and p.end > start_at and p.start < end_at
        ]
        self._store.update_session(
            session_id,
            client_id=client_id,
            description=clean,
            start_at=start_at,
            duration_s=session.duration_s,
            end_at=end_at,
        )
        self._store.replace_pauses(session_id, pauses)
        edited = self._store.get_session(session_id)
        assert edited is not None
        return Ok(edited)

    @atomic_write
    def delete_session(self, session_id: int) -> Result[None, DeleteError]:
        session = self._store.get_session(session_id)
        if session is None:
            return Err(SessionNotFound(session_id))
        self._store.delete_session(session_id)
        return Ok(None)

    # --- Clientes -----------------------------------------------------------

    @atomic_write
    def add_client(self, name: str) -> Result[Client, InvalidName | ClientNameTaken]:
        match clean_name(name):
            case Err() as invalid:
                return invalid
            case Ok(clean):
                pass
        written = self._store.add_client(clean)
        return written

    def get_client(self, client_id: int) -> Result[Client, ClientNotFound]:
        client = self._store.get_client(client_id)
        return Err(ClientNotFound(str(client_id))) if client is None else Ok(client)

    def find_client(self, name: str) -> Result[Client, ClientNotFound]:
        client = self._store.find_client(name.strip())
        return Err(ClientNotFound(name)) if client is None else Ok(client)

    def list_clients(self, *, include_archived: bool = False) -> list[Client]:
        return self._store.list_clients(include_archived=include_archived)

    @tempo_deprecated("los meses exportados ya no se bloquean")
    def client_locked_month(self, client_id: int) -> str | None:
        """Primer mes exportado con sesiones del cliente. None = ninguno."""
        for month in self._store.exported_months():
            start, end = month_bounds(month, self._tz)
            if self._store.sessions_between(start, end, client_id, limit=1):
                return month
        return None

    @atomic_write
    def edit_client(
        self, client_id: int, name: str
    ) -> Result[None, ClientNotFound | InvalidName | ClientNameTaken]:
        """Cambia el nombre."""
        if self._store.get_client(client_id) is None:
            return Err(ClientNotFound(str(client_id)))
        match clean_name(name):
            case Err() as invalid:
                return invalid
            case Ok(clean):
                pass
        written = self._store.rename_client(client_id, clean)
        return written

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def client_projects(self, client_id: int) -> list[Project]:
        """Proyectos activos de un cliente."""
        return self._store.list_projects(include_archived=False, client_id=client_id)

    @atomic_write
    def archive_client(
        self, client_id: int, *, cascade: bool | None = None
    ) -> Result[tuple[Project, ...], ClientNotFound | ClientArchived | ClientHasActiveProjects]:
        """Archiva solo el cliente y devuelve una tupla vacia.

        `cascade` esta deprecado: con True archivaba tambien los proyectos activos
        del cliente y los devolvia; con False fallaba si tenia proyectos activos.
        """
        client = self._store.get_client(client_id)
        if client is None:
            return Err(ClientNotFound(str(client_id)))
        if client.archived:
            return Err(ClientArchived(client.name))
        if cascade is None:
            self._store.set_client_archived(client_id, True)
            return Ok(())
        warnings.warn(f"archive_client(cascade=...) esta deprecado: {PROJECTS_DEPRECATED}",
                      DeprecationWarning, stacklevel=3)
        projects = tuple(self.client_projects(client_id))
        if projects and not cascade:
            return Err(ClientHasActiveProjects(tuple(p.name for p in projects)))
        for project in projects:
            self._store.set_project_archived(project.id, True)
        self._store.set_client_archived(client_id, True)
        return Ok(projects)

    @atomic_write
    def unarchive_client(self, client_id: int) -> Result[None, ClientNotFound | ClientNotArchived]:
        """Desarchiva el cliente."""
        client = self._store.get_client(client_id)
        if client is None:
            return Err(ClientNotFound(str(client_id)))
        if not client.archived:
            return Err(ClientNotArchived(client.name))
        self._store.set_client_archived(client_id, False)
        return Ok(None)

    # --- Proyectos ----------------------------------------------------------

    @tempo_deprecated(PROJECTS_DEPRECATED)
    @atomic_write
    def add_project(
        self, name: str, client_id: int | None, description: str
    ) -> Result[Project, InvalidName | ProjectNameTaken | ClientNotFound | ClientArchived]:
        match clean_name(name):
            case Err() as invalid:
                return invalid
            case Ok(clean):
                pass
        if client_id is not None:
            client = self._store.get_client(client_id)
            if client is None:
                return Err(ClientNotFound(str(client_id)))
            if client.archived:
                return Err(ClientArchived(client.name))
        written = self._store.add_project(clean, client_id, description.strip())
        return written

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def find_project(self, name: str) -> Result[Project, ProjectNotFound]:
        project = self._store.find_project(name.strip())
        return Err(ProjectNotFound(name)) if project is None else Ok(project)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def find_projects(self, names: Sequence[str]) -> Result[list[Project], ProjectNotFound]:
        found: list[Project] = []
        for name in names:
            match self.find_project(name):
                case Err() as missing:
                    return missing
                case Ok(project):
                    found.append(project)
        return Ok(found)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def list_projects(self, *, include_archived: bool = False) -> list[Project]:
        return self._store.list_projects(include_archived=include_archived)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def _locked_month(self, project_ids: Sequence[int]) -> str | None:
        """Primer mes exportado con sesiones de esos proyectos. Ya no tiene
        respuesta: las sesiones no guardan proyecto."""
        raise NotImplementedError("las sesiones no guardan proyecto")

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def project_locked_month(self, project_id: int) -> str | None:
        """Primer mes exportado con sesiones del proyecto. None = se puede editar."""
        return self._locked_month([project_id])

    @tempo_deprecated(PROJECTS_DEPRECATED)
    @atomic_write
    def edit_project(
        self, project_id: int, *, name: str, description: str
    ) -> Result[None, ProjectNotFound | InvalidName | ProjectNameTaken]:
        """Cambia nombre y descripcion; el cliente no cambia nunca."""
        if self._store.get_project(project_id) is None:
            return Err(ProjectNotFound(str(project_id)))
        match clean_name(name):
            case Err() as invalid:
                return invalid
            case Ok(clean):
                pass
        updated = self._store.update_project(project_id, name=clean,
                                             description=description.strip())
        return updated

    @tempo_deprecated(PROJECTS_DEPRECATED)
    @atomic_write
    def archive_project(self, project_id: int) -> Result[None, ProjectNotFound | ProjectArchived]:
        project = self._store.get_project(project_id)
        if project is None:
            return Err(ProjectNotFound(str(project_id)))
        if project.archived:
            return Err(ProjectArchived(project.name))
        self._store.set_project_archived(project_id, True)
        return Ok(None)

    @tempo_deprecated(PROJECTS_DEPRECATED)
    @atomic_write
    def unarchive_project(
        self, project_id: int, *, with_client: bool
    ) -> Result[None, ProjectNotFound | ProjectNotArchived | ClientArchived]:
        """Desarchiva un proyecto. Si su cliente esta archivado, solo procede con
        with_client=True, que desarchiva tambien al cliente."""
        project = self._store.get_project(project_id)
        if project is None:
            return Err(ProjectNotFound(str(project_id)))
        if not project.archived:
            return Err(ProjectNotArchived(project.name))
        client = None if project.client_id is None else self._store.get_client(project.client_id)
        if client is not None and client.archived and not with_client:
            return Err(ClientArchived(client.name))
        if client is not None and client.archived:
            self._store.set_client_archived(client.id, False)
        self._store.set_project_archived(project_id, False)
        return Ok(None)

    # --- Configuracion ------------------------------------------------------

    def settings(self) -> Settings:
        return self._store.settings()

    @atomic_write
    def set_alarm(self, enabled: bool) -> Result[None, Never]:
        """Activa o desactiva la alarma de vencimiento; el proceso de aviso la
        relee enseguida y, si se desactiva mientras suena, la corta."""
        self._store.set_alarm(enabled)
        return Ok(None)

    @atomic_write
    def set_default_client(
        self, name: str
    ) -> Result[Client, InvalidName | ClientNotFound | ClientArchived]:
        """Guarda el cliente de `tempo start` por id: renombrarlo no lo pierde."""
        match clean_name(name):
            case Err() as invalid:
                return invalid
            case Ok(clean):
                pass
        client = self._store.find_client(clean)
        if client is None:
            return Err(ClientNotFound(clean))
        if client.archived:
            return Err(ClientArchived(client.name))
        self._store.set_default_client(client.id)
        return Ok(client)

    def default_client(self) -> Result[Client | None, DefaultClientMissing]:
        """Cliente por defecto, aunque este archivado. Ok(None) = sin configurar."""
        client_id = self._store.settings().client_id
        if client_id is None:
            return Ok(None)
        client = self._store.get_client(client_id)
        return Err(DefaultClientMissing(client_id)) if client is None else Ok(client)

    @atomic_write
    def set_default_work(self, text: str) -> Result[str, EmptyDescription]:
        """Guarda el trabajo realizado de `tempo start`, sin espacios en los extremos."""
        match clean_description(text):
            case Err() as empty:
                return empty
            case Ok(clean):
                self._store.set_default_work(clean)
                return Ok(clean)

    # --- Reportes -----------------------------------------------------------

    def report(self, start: datetime, end: datetime, client: Client) -> Report:
        """Reporte de las sesiones cerradas del cliente que empezaron en [start, end)."""
        return build_report(
            self._store.sessions_between(start, end, client.id),
            tz=self._tz,
            generated_at=self._clock.now(),
            client=client.name,
        )

    @tempo_deprecated("los meses en curso tambien se exportan")
    def check_month_closed(self, month: str) -> Result[None, MonthNotClosed]:
        """Exigia que el mes ya hubiera terminado."""
        if month >= self.month_of(self._clock.now()):
            return Err(MonthNotClosed(month))
        return Ok(None)

    def month_report(self, month: str, client: Client) -> Result[Report, ExportError]:
        """Reporte de un mes exportable del cliente: cualquier mes, incluido el
        actual, sin sesiones abiertas del cliente y no vacio."""
        start, end = month_bounds(month, self._tz)
        found = self._store.sessions_between(start, end, client.id)
        open_session = next((s for s in found if s.is_open), None)
        if open_session is not None:
            return Err(OpenSessionInMonth(month, open_session.id))
        if not found:
            return Err(EmptyMonth(month))
        return Ok(self.report(start, end, client))

    @atomic_write
    def export_month(
        self, month: str, client_id: int, fmt: Format, output: str | None
    ) -> Result[Path, ExportError | ClientNotFound]:
        """Exporta el mes de un cliente y registra el export. Sin `output` va a
        reports/ con `report_file_name`. Si el archivo existe, se sobrescribe."""
        client = self._store.get_client(client_id)
        if client is None:
            return Err(ClientNotFound(str(client_id)))
        match self.month_report(month, client):
            case Err() as failed:
                return failed
            case Ok(report):
                pass
        content = render_to_text(RENDERERS[fmt], report)
        # El registro y el archivo van en la misma transaccion (@atomic_write): si
        # escribir el archivo explota, el ROLLBACK descarta la fila.
        self._store.add_export(month, client_id, self._clock.now())
        if output is None:
            saved = self._saved_reports.save(report_file_name(month, client.name, fmt), content,
                                             overwrite=True)
        else:
            saved = self._loose_reports.save(output, content, overwrite=True)
        match saved:
            case Ok(path):
                return Ok(path)
            case Err():
                raise AssertionError("con overwrite=True no puede existir el archivo")

    @tempo_deprecated(PROJECTS_DEPRECATED)
    def export_month_filtered(
        self, month: str, fmt: Format, projects: Sequence[Project], output: str | None
    ) -> Result[Path, ExportError | FileExists]:
        """Export suelto de algunos proyectos. Ya no tiene respuesta: las sesiones
        no guardan proyecto."""
        raise NotImplementedError("las sesiones no guardan proyecto")
