"""CLI de tempo: argumentos, preguntas interactivas y mensajes.

Es una capa delgada sobre `Tempo`: pregunta con `Terminal`, llama a la API
con decisiones explicitas y traduce cada `Err` a un mensaje en espanol.
`main` es el unico lugar que conoce las implementaciones reales.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import assert_never

import tempo as tempo_package
from tempo import durations
from tempo.clock import SystemClock
from tempo.config import Config
from tempo.core import ActiveStatus, Format, Tempo, output_format
from tempo.db import SqliteStore
from tempo.deprecation import PROJECTS_DEPRECATED, tempo_deprecated
from tempo.durations import format_duration, format_duration_up
from tempo.models import Client, Project, Session
from tempo.report import parse_month, text_table
from tempo.result import (
    AlreadyPaused,
    ClientArchived,
    ClientHasActiveProjects,
    ClientNameTaken,
    ClientNotArchived,
    ClientNotFound,
    DefaultClientMissing,
    DomainError,
    EmptyDescription,
    EmptyMonth,
    Err,
    FileExists,
    FormatMismatch,
    InvalidDate,
    InvalidDuration,
    InvalidInterval,
    InvalidMonth,
    InvalidName,
    InvalidOutput,
    MonthLocked,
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
from tempo.store_files import DiskReportStore
from tempo.supervisor import ProcessSupervisor
from tempo.terminal import Picked, PosixTerminal, Terminal, Typed, Validator

DATE_TIME = "%Y-%m-%d %H:%M"
CONFIG_CLIENT = 'tempo config client "<nombre>"'
CONFIG_WORK = 'tempo config work "<trabajo>"'
CHANGE_CLIENT = f"Cambialo con `{CONFIG_CLIENT}`."


@dataclass(frozen=True, slots=True)
class Deps:
    terminal: Terminal
    tempo: Tempo
    list_days: int
    report_days: int


def notifier_supervisor(config: Config) -> ProcessSupervisor:
    """El proceso de aviso se lanza como `python -m tempo.notifier_main`.

    PYTHONPATH apunta a donde esta el paquete: la carpeta del proyecto o el
    ejecutable zipapp instalado, asi funciona en los dos casos.
    """
    package_root = Path(tempo_package.__file__).resolve().parent.parent
    env = {**os.environ, "PYTHONPATH": str(package_root)}
    return ProcessSupervisor(
        pid_path=config.pid_path,
        lock_path=config.lock_path,
        log_path=config.home / "notifier.log",
        command=[sys.executable, "-m", "tempo.notifier_main"],
        env=env,
    )


def build_deps(config: Config) -> Deps:
    """Arma las piezas reales. Es el unico lugar que las conoce."""
    tempo = Tempo(
        SqliteStore(config.db_path),
        SystemClock(),
        notifier_supervisor(config),
        saved_reports=DiskReportStore(config.reports_dir),
        loose_reports=DiskReportStore(Path.cwd()),
    )
    return Deps(PosixTerminal(), tempo, config.list_days, config.report_days)


# --- Mensajes ---------------------------------------------------------------


def message(error: DomainError) -> str:
    match error:
        case InvalidDuration(text):
            return f"Duracion invalida: {text!r}."
        case InvalidDate(text):
            return f"Fecha invalida: {text!r}. Usa AAAA-MM-DD."
        case InvalidMonth(text):
            return f"Mes invalido: {text!r}. Usa el numero de mes (10) o AAAA-MM."
        case InvalidName():
            return "El nombre no puede estar vacio."
        case SessionIsActive(session_id):
            return f"La sesion #{session_id} esta en curso y no se puede editar."
        case SessionAlreadyActive(session_id):
            return (f"Ya hay una sesion activa (#{session_id})."
                    " Termina la sesion activa con `tempo stop`.")
        case NoActiveSession():
            return "No hay ninguna sesion activa."
        case SessionNotFound(session_id):
            return f"No existe la sesion #{session_id}."
        case AlreadyPaused(since):
            return f"La sesion ya esta pausada desde las {since.astimezone():%H:%M}."
        case NotPaused():
            return "La sesion no esta pausada."
        case SessionExpired(expired_at):
            return (f"La sesion vencio a las {expired_at.astimezone():%H:%M}."
                    " Usa `tempo extend` o `tempo stop`.")
        case ProjectNotFound(name):
            return f"No existe el proyecto {name!r}."
        case ProjectArchived(name):
            return f"El proyecto {name!r} esta archivado."
        case ClientNotFound(name):
            return f"No existe el cliente {name!r}."
        case DefaultClientMissing(client_id):
            return f"El cliente por defecto (#{client_id}) esta borrado. {CHANGE_CLIENT}"
        case ProjectNameTaken(name):
            return f"Ya existe un proyecto llamado {name!r}."
        case ClientNameTaken(name):
            return f"Ya existe un cliente llamado {name!r}."
        case ProjectNotArchived(name):
            return f"El proyecto {name!r} no esta archivado."
        case ClientNotArchived(name):
            return f"El cliente {name!r} no esta archivado."
        case EmptyDescription():
            return "El trabajo realizado no puede estar vacio."
        case ClientHasActiveProjects(projects):
            return f"El cliente tiene proyectos activos: {', '.join(projects)}."
        case ClientArchived(name):
            return f"El cliente {name!r} esta archivado."
        case InvalidInterval():
            return "El fin tiene que ser posterior al inicio."
        case MonthLocked(month):
            return (f"El mes {month} ya se exporto y esta bloqueado:"
                    " sus sesiones no se pueden modificar.")
        case MonthNotClosed(month):
            return f"El mes {month} todavia no termino. Solo se exportan meses terminados."
        case OpenSessionInMonth(month, session_id):
            return (f"La sesion #{session_id} de {month} sigue abierta."
                    " Termina la sesion activa con `tempo stop`.")
        case EmptyMonth(month):
            return f"El mes {month} no tiene sesiones. No se creo ningun archivo."
        case FileExists(path):
            return f"El archivo {path} ya existe."
        case InvalidOutput(path):
            return f"La salida {path!r} tiene que terminar en .csv o .md."
        case FormatMismatch(path, fmt):
            return f"La salida {path!r} no coincide con el formato pedido (--{fmt})."
        case _:
            assert_never(error)


def fail(term: Terminal, error: DomainError) -> int:
    term.error(message(error))
    return 1


# --- Utilidades -------------------------------------------------------------


def when(tempo: Tempo, moment: datetime) -> str:
    return tempo.local(moment).strftime(DATE_TIME)


def parse_local(tempo: Tempo, text: str, fmt: str) -> Result[datetime, InvalidDate]:
    """Lee una fecha tipeada por el usuario, en hora local."""
    try:
        naive = datetime.strptime(text.strip(), fmt)
    except ValueError:
        return Err(InvalidDate(text))
    return Ok(naive.replace(tzinfo=tempo.now().tzinfo))


def describe_status(tempo: Tempo, active: ActiveStatus) -> list[str]:
    session, state = active.session, active.state
    lines = [("Cliente", session.client_name)]
    match state.kind:
        case "running":
            assert state.expires_at is not None
            lines.append(("Estado", f"corriendo, vence a las {tempo.local(state.expires_at):%H:%M}"))
        case "paused":
            assert state.paused_since is not None
            elapsed = int((tempo.now() - state.paused_since).total_seconds())
            lines.append(("Estado", f"pausado desde las {tempo.local(state.paused_since):%H:%M}"
                                    f" (hace {format_duration(elapsed)})"))
        case "expired":
            assert state.expires_at is not None
            lines.append(("Estado", f"vencido a las {tempo.local(state.expires_at):%H:%M}"
                                    " (usa `tempo extend` o `tempo stop`)"))
    lines.append(("Restante", format_duration_up(state.remaining_s)))
    lines.append(("Trabajado", format_duration(state.worked_s)))
    lines.append(("Trabajo realizado", session.description))
    return align_fields(lines)


def align_fields(fields: Sequence[tuple[str, str]], indent: str = "") -> list[str]:
    """Una linea "Etiqueta: valor" por campo, con los valores alineados."""
    width = max(len(label) for label, _ in fields) + 2
    return [f"{indent}{label + ':':<{width}}{value}" for label, value in fields]


@tempo_deprecated(PROJECTS_DEPRECATED)
def find_projects(tempo: Tempo, names: Sequence[str] | None) -> Result[list[Project] | None,
                                                                         ProjectNotFound]:
    if not names:
        return Ok(None)
    return tempo.find_projects(names)


# --- Proyectos y clientes interactivos -----------------------------------------


@dataclass(frozen=True, slots=True)
class NewClient:
    """Deprecado. Cliente elegido con "Crear cliente": se crea junto con el proyecto."""

    name: str


def as_validator(check: Callable[[str], DomainError | None]) -> Validator:
    """Adapta una validacion que devuelve una falla del dominio a `Terminal.text`."""
    def validate(text: str) -> str | None:
        error = check(text)
        return None if error is None else message(error)
    return validate


def description_error(text: str) -> DomainError | None:
    return EmptyDescription() if not text.strip() else None


@tempo_deprecated(PROJECTS_DEPRECATED)
def project_name_error(app: Deps, text: str, current: Project | None = None) -> DomainError | None:
    """Nombre vacio o de otro proyecto (activo o archivado). `current` es el proyecto
    que se esta editando: conservar su propio nombre es valido."""
    name = text.strip()
    if not name:
        return InvalidName(text)
    match app.tempo.find_project(name):
        case Ok(existing) if current is None or existing.id != current.id:
            return ProjectNameTaken(name)
        case _:
            return None


def client_name_error(app: Deps, text: str, current: Client | None = None) -> DomainError | None:
    """Como `project_name_error`, para clientes."""
    name = text.strip()
    if not name:
        return InvalidName(text)
    match app.tempo.find_client(name):
        case Ok(existing) if current is None or existing.id != current.id:
            return ClientNameTaken(name)
        case _:
            return None


@tempo_deprecated(PROJECTS_DEPRECATED)
def pick_client(app: Deps) -> Result[Client | NewClient | None, DomainError] | None:
    """Elige el cliente de un proyecto nuevo. Ok(None) = sin cliente; None = el
    usuario cancelo."""
    clients = app.tempo.list_clients()
    every_name = [c.name for c in app.tempo.list_clients(include_archived=True)]
    options = ["Omitir", *(c.name for c in clients), "Crear cliente"]
    match app.terminal.choose("Numero de cliente o nombre", options, title="Elige un cliente",
                              names=every_name):
        case Picked(0):
            return Ok(None)
        case Picked(index) if index == len(options) - 1:
            name = app.terminal.text("Nombre del cliente",
                                     validate=as_validator(lambda t: client_name_error(app, t)))
            return Ok(NewClient(name))
        case Picked(index):
            return Ok(clients[index - 1])
        case Typed(name):
            # Los activos estan en la lista: un nombre escrito es de un archivado.
            match app.tempo.find_client(name):
                case Err() as missing:
                    return missing
                case Ok(archived):
                    pass
            if not app.terminal.confirm(f"El cliente {archived.name!r} esta archivado."
                                        " ¿Desarchivarlo?"):
                return None
            match app.tempo.unarchive_client(archived.id):
                case Err() as failed:
                    return failed
                case Ok():
                    return Ok(archived)


@tempo_deprecated(PROJECTS_DEPRECATED)
def create_project(app: Deps, name: str) -> Result[Project, DomainError] | None:
    """Pide cliente y descripcion y crea el proyecto. None = el usuario cancelo."""
    match pick_client(app):
        case None:
            return None
        case Err() as failed:
            return failed
        case Ok(picked):
            pass
    description = app.terminal.text("Descripcion del proyecto (opcional)")
    match picked:
        case NewClient(client_name):
            match app.tempo.add_client(client_name):
                case Err() as failed:
                    return failed
                case Ok(client):
                    client_id: int | None = client.id
        case Client():
            client_id = picked.id
        case None:
            client_id = None
    return app.tempo.add_project(name, client_id, description)


@tempo_deprecated(PROJECTS_DEPRECATED)
def new_project(app: Deps) -> Result[Project, DomainError] | None:
    name = app.terminal.text("Nombre del proyecto",
                             validate=as_validator(lambda t: project_name_error(app, t)))
    return create_project(app, name)


@tempo_deprecated(PROJECTS_DEPRECATED)
def unarchive_project(app: Deps, project: Project) -> Result[None, DomainError] | None:
    """Desarchiva el proyecto; si su cliente tambien esta archivado, pregunta antes
    de desarchivarlo. None = el usuario cancelo."""
    match app.tempo.unarchive_project(project.id, with_client=False):
        case Err(ClientArchived(client)):
            if not app.terminal.confirm(f"El proyecto {project.name!r} depende del cliente"
                                        f" {client!r} que tambien esta archivado."
                                        " ¿Desarchivarlo?"):
                return None
            return app.tempo.unarchive_project(project.id, with_client=True)
        case other:
            return other


@tempo_deprecated(PROJECTS_DEPRECATED)
def reuse_archived_project(app: Deps, name: str) -> Result[Project, DomainError] | None:
    """Ofrece desarchivar el proyecto escrito por nombre. None = el usuario cancelo."""
    match app.tempo.find_project(name):
        case Err() as missing:
            return missing
        case Ok(project):
            pass
    if not app.terminal.confirm(f"El proyecto {project.name!r} esta archivado."
                                " ¿Desarchivarlo?"):
        return None
    match unarchive_project(app, project):
        case None:
            return None
        case Err() as failed:
            return failed
        case Ok():
            return Ok(project)


@tempo_deprecated(PROJECTS_DEPRECATED)
def pick_project(app: Deps, keep: Project | None = None) -> Result[Project, DomainError] | None:
    """Elige el proyecto de una sesion: uno activo, uno archivado escrito por nombre
    (ofrece desarchivarlo) o uno nuevo. Con `keep`, la primera opcion lo conserva.
    None = el usuario cancelo."""
    projects = app.tempo.list_projects()
    every_name = [p.name for p in app.tempo.list_projects(include_archived=True)]
    if not every_name:
        app.terminal.write("Todavia no hay proyectos; crea el primero.")
        return new_project(app)
    head = [] if keep is None else [f"Mantener {keep.name}"]
    options = [*head, *(p.name for p in projects), "Crear proyecto"]
    match app.terminal.choose("Numero de proyecto o nombre", options, title="Elige un proyecto",
                              names=every_name):
        case Picked(index) if index == len(options) - 1:
            return new_project(app)
        case Picked(index) if index < len(head):
            assert keep is not None
            return Ok(keep)
        case Picked(index):
            return Ok(projects[index - len(head)])
        case Typed(name):
            # Los activos estan en la lista: un nombre escrito es de un archivado.
            return reuse_archived_project(app, name)


def new_client(app: Deps) -> Result[Client, DomainError]:
    name = app.terminal.text("Nombre del cliente",
                             validate=as_validator(lambda t: client_name_error(app, t)))
    return app.tempo.add_client(name)


def pick_session_client(app: Deps, keep: Client | None = None
                        ) -> Result[Client, DomainError] | None:
    """Elige el cliente de una sesion: uno activo, uno archivado escrito por nombre
    (ofrece desarchivarlo) o uno nuevo. Con `keep`, la primera opcion lo conserva.
    No hay opcion para omitirlo: toda sesion tiene cliente. None = el usuario cancelo."""
    clients = app.tempo.list_clients()
    every_name = [c.name for c in app.tempo.list_clients(include_archived=True)]
    if not every_name:
        app.terminal.write("Todavia no hay clientes; crea el primero.")
        return new_client(app)
    head = [] if keep is None else [f"Mantener {keep.name}"]
    options = [*head, *(c.name for c in clients), "Crear cliente"]
    match app.terminal.choose("Numero de cliente o nombre", options, title="Elige un cliente",
                              names=every_name):
        case Picked(index) if index == len(options) - 1:
            return new_client(app)
        case Picked(index) if index < len(head):
            assert keep is not None
            return Ok(keep)
        case Picked(index):
            return Ok(clients[index - len(head)])
        case Typed(name):
            # Los activos estan en la lista: un nombre escrito es de un archivado.
            match app.tempo.find_client(name):
                case Err() as missing:
                    return missing
                case Ok(archived):
                    pass
            if not app.terminal.confirm(f"El cliente {archived.name!r} esta archivado."
                                        " ¿Desarchivarlo?"):
                return None
            match app.tempo.unarchive_client(archived.id):
                case Err() as failed:
                    return failed
                case Ok():
                    return Ok(archived)


# --- Comandos de sesion -------------------------------------------------------


def default_client(app: Deps) -> Result[Client, DomainError] | None:
    """Cliente de `tempo start`. Sin uno configurado lo hace elegir con la lista y
    lo guarda como default. None = el usuario cancelo."""
    match app.tempo.default_client():
        case Err(missing):
            return Err(missing)
        case Ok(client) if client is not None:
            return Ok(client)
        case Ok():
            pass
    app.terminal.write("No hay un cliente por defecto configurado; elige uno.")
    picked = pick_session_client(app)
    match picked:
        case Ok(chosen):
            return app.tempo.set_default_client(chosen.name)
        case _:
            return picked


def default_work(app: Deps) -> Result[str, DomainError]:
    """Trabajo realizado de `tempo start`. Sin uno configurado lo pide y lo guarda
    como default."""
    work = app.tempo.settings().work
    if work is not None:
        return Ok(work)
    app.terminal.write("No hay un trabajo por defecto configurado; escribe uno.")
    text = app.terminal.text("Trabajo realizado", validate=as_validator(description_error))
    return app.tempo.set_default_work(text)


def cmd_start(app: Deps, args: argparse.Namespace) -> int:
    """Inicia una sesion con el cliente y el trabajo por defecto, despues de
    mostrarlos y de que el usuario confirme."""
    term, tempo = app.terminal, app.tempo
    error: DomainError
    match tempo.status():
        case Ok(active):
            return fail(term, SessionAlreadyActive(active.session.id))
        case Err():
            pass
    match durations.parse(args.duration):
        case Err(error):
            return fail(term, error)
        case Ok(seconds):
            pass
    match default_client(app):
        case None:
            term.write("Cancelado.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    if client.archived:
        term.error(f"{message(ClientArchived(client.name))} {CHANGE_CLIENT}")
        return 1
    match default_work(app):
        case Err(error):
            return fail(term, error)
        case Ok(work):
            pass
    expires_at = tempo.now() + timedelta(seconds=seconds)
    term.write("Se va a iniciar esta sesion:")
    for line in align_fields([("Cliente", client.name),
                              ("Duracion", format_duration(seconds)),
                              ("Vence", f"{tempo.local(expires_at):%H:%M}"),
                              ("Trabajo realizado", work)], indent="  "):
        term.write(line)
    if not term.confirm_yn("¿Iniciar?"):
        term.write("Cancelado. Para cambiar los valores por defecto:")
        term.write(f"  {CONFIG_CLIENT}")
        term.write(f"  {CONFIG_WORK}")
        return 1
    match tempo.start(client.id, seconds, work):
        case Err(error):
            return fail(term, error)
        case Ok(started):
            assert started.state.expires_at is not None
            term.write("Sesion iniciada, vence a las"
                       f" {tempo.local(started.state.expires_at):%H:%M}.")
            return 0


def cmd_status(app: Deps, args: argparse.Namespace) -> int:
    match app.tempo.status():
        case Err(error):
            return fail(app.terminal, error)
        case Ok(active):
            for line in describe_status(app.tempo, active):
                app.terminal.write(line)
            return 0


def cmd_pause(app: Deps, args: argparse.Namespace) -> int:
    match app.tempo.pause():
        case Err(error):
            return fail(app.terminal, error)
        case Ok(active):
            app.terminal.write("Sesion pausada."
                               f" Restante: {format_duration_up(active.state.remaining_s)}.")
            return 0


def cmd_resume(app: Deps, args: argparse.Namespace) -> int:
    match app.tempo.resume():
        case Err(error):
            return fail(app.terminal, error)
        case Ok(active):
            app.terminal.write("Sesion reanudada."
                               f" Restante: {format_duration_up(active.state.remaining_s)}.")
            return 0


def cmd_extend(app: Deps, args: argparse.Namespace) -> int:
    # mypy fija el tipo de `error` en el primer `case Err(error)` y rechazaria los
    # siguientes, que capturan otros tipos de falla: se declara con el tipo comun.
    error: DomainError
    match durations.parse(args.duration):
        case Err(error):
            return fail(app.terminal, error)
        case Ok(seconds):
            pass
    match app.tempo.extend(seconds):
        case Err(error):
            return fail(app.terminal, error)
        case Ok(active):
            app.terminal.write(f"Se agregaron {format_duration(seconds)}."
                               f" Restante: {format_duration_up(active.state.remaining_s)}.")
            return 0


def cmd_stop(app: Deps, args: argparse.Namespace) -> int:
    term, tempo = app.terminal, app.tempo
    match tempo.stop(None):
        case Err(error):
            return fail(term, error)
        case Ok(session):
            assert session.end_at is not None
            term.write(f"Sesion cerrada: {when(tempo, session.start_at)} ->"
                       f" {when(tempo, session.end_at)}, trabajado"
                       f" {format_duration(tempo.worked_s(session))}.")
            return 0


# --- Sesiones pasadas ---------------------------------------------------------


SESSION_HEADERS = ("Id", "Cliente", "Inicio", "Fin", "Trabajado", "Trabajo realizado")


def session_table(tempo: Tempo, sessions: Sequence[Session], width: int) -> list[str]:
    def cells(session: Session) -> list[str]:
        end = "en curso" if session.end_at is None else when(tempo, session.end_at)
        return [str(session.id), session.client_name, when(tempo, session.start_at), end,
                format_duration(tempo.worked_s(session)), session.description]
    return text_table(SESSION_HEADERS, [cells(s) for s in sessions], {0, 4}, width)


def cmd_list(app: Deps, args: argparse.Namespace) -> int:
    term, tempo = app.terminal, app.tempo
    if args.project:
        term.error("--project esta deprecado y se ignora: las sesiones se registran a un"
                   " cliente. Usa --client.")
    client_id = None
    if args.client is not None:
        match tempo.find_client(args.client):
            case Err(error):
                return fail(term, error)
            case Ok(client):
                client_id = client.id
    days = args.days if args.days is not None else app.list_days
    found = tempo.list_sessions(tempo.now() - timedelta(days=days), client_id, args.limit)
    if not found:
        term.write(f"No hay sesiones en los ultimos {days} dias.")
        return 0
    for line in session_table(tempo, found, term.width()):
        term.write(line)
    return 0


def parse_validated(tempo: Tempo, text: str) -> datetime:
    """Fecha y hora de una respuesta que ya paso por la validacion de `Terminal.text`."""
    match parse_local(tempo, text, DATE_TIME):
        case Ok(moment):
            return moment
        case Err():
            raise AssertionError(f"respuesta sin validar: {text!r}")


def cmd_edit(app: Deps, args: argparse.Namespace) -> int:
    term, tempo = app.terminal, app.tempo
    # mypy fija el tipo de `error` en el primer `case Err(error)` y rechazaria los
    # siguientes, que capturan otros tipos de falla: se declara con el tipo comun.
    error: DomainError
    match tempo.get_session(args.id):
        case Err(error):
            return fail(term, error)
        case Ok(session):
            pass
    if session.end_at is None:
        return fail(term, SessionIsActive(session.id))
    match tempo.get_client(session.client_id):
        case Err(error):
            return fail(term, error)
        case Ok(current):
            pass
    for line in session_table(tempo, [session], term.width()):
        term.write(line)
    term.write("Enter conserva el valor actual.")
    match pick_session_client(app, keep=current):
        case None:
            term.write("Cancelado.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    description = term.text("Trabajo realizado", default=session.description,
                            validate=as_validator(description_error))

    def start_problem(text: str) -> str | None:
        match parse_local(tempo, text, DATE_TIME):
            case Err():
                return "Fecha invalida. Usa AAAA-MM-DD HH:MM."
            case Ok():
                return None

    start = parse_validated(tempo, term.text("Inicio (AAAA-MM-DD HH:MM)",
                                             default=when(tempo, session.start_at),
                                             validate=start_problem))

    def end_problem(text: str) -> str | None:
        match parse_local(tempo, text, DATE_TIME):
            case Err():
                return "Fecha invalida. Usa AAAA-MM-DD HH:MM."
            case Ok(moment):
                return message(InvalidInterval(start, moment)) if moment <= start else None

    end = parse_validated(tempo, term.text("Fin (AAAA-MM-DD HH:MM)",
                                           default=when(tempo, session.end_at),
                                           validate=end_problem))
    match tempo.edit_session(session.id, client_id=client.id, description=description,
                             start_at=start, end_at=end):
        case Err(error):
            return fail(term, error)
        case Ok(edited):
            term.write(f"Sesion #{edited.id} actualizada.")
            return 0


def cmd_delete(app: Deps, args: argparse.Namespace) -> int:
    term, tempo = app.terminal, app.tempo
    # mypy fija el tipo de `error` en el primer `case Err(error)` y rechazaria los
    # siguientes, que capturan otros tipos de falla: se declara con el tipo comun.
    error: DomainError
    match tempo.get_session(args.id):
        case Err(error):
            return fail(term, error)
        case Ok(session):
            pass
    for line in session_table(tempo, [session], term.width()):
        term.write(line)
    if not term.confirm(f"¿Borrar la sesion #{session.id}?"):
        term.write("Cancelado.")
        return 1
    match tempo.delete_session(session.id):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Sesion #{session.id} borrada.")
            return 0


# --- Proyectos ----------------------------------------------------------------


@tempo_deprecated(PROJECTS_DEPRECATED)
def select_project(app: Deps, name: str | None, *, archived: bool
                   ) -> Result[Project, DomainError] | None:
    """Proyecto sobre el que actua un comando: el del argumento o uno elegido de la
    lista de activos (archived=False) o de archivados (archived=True). En la lista
    tambien se acepta el nombre de cualquier proyecto. None = la lista esta vacia."""
    if name is not None:
        return app.tempo.find_project(name)
    every = app.tempo.list_projects(include_archived=True)
    candidates = [p for p in every if p.archived == archived]
    if not candidates:
        return None
    match app.terminal.choose("Numero de proyecto o nombre", [p.name for p in candidates],
                              title="Elige un proyecto", names=[p.name for p in every]):
        case Picked(index):
            return Ok(candidates[index])
        case Typed(typed):
            return app.tempo.find_project(typed)


@tempo_deprecated(PROJECTS_DEPRECATED)
def cmd_project_add(app: Deps, args: argparse.Namespace) -> int:
    invalid = project_name_error(app, args.name)
    if invalid is not None:
        return fail(app.terminal, invalid)
    match create_project(app, args.name):
        case None:
            app.terminal.write("Cancelado.")
            return 1
        case Err(error):
            return fail(app.terminal, error)
        case Ok(project):
            app.terminal.write(f"Proyecto {project.name!r} creado.")
            return 0


@tempo_deprecated(PROJECTS_DEPRECATED)
def cmd_project_list(app: Deps, args: argparse.Namespace) -> int:
    projects = app.tempo.list_projects(include_archived=args.archived)
    if not projects:
        app.terminal.write("No hay proyectos.")
        return 0
    rows = [[p.name, p.client_name or "", "archivado" if p.archived else "activo",
             p.description] for p in projects]
    for line in text_table(("Proyecto", "Cliente", "Estado", "Descripcion"), rows, set(),
                           app.terminal.width()):
        app.terminal.write(line)
    return 0


@tempo_deprecated(PROJECTS_DEPRECATED)
def cmd_project_edit(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_project(app, args.name, archived=False):
        case None:
            term.error("No hay proyectos activos.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(project):
            pass
    term.write("Enter conserva el valor actual.")
    term.write(f"Cliente: {project.client_name or '(sin cliente)'}")
    name = term.text("Nombre", default=project.name,
                     validate=as_validator(lambda t: project_name_error(app, t, project)))
    description = term.text("Descripcion del proyecto", default=project.description)
    match app.tempo.edit_project(project.id, name=name, description=description):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Proyecto {name.strip()!r} actualizado.")
            return 0


@tempo_deprecated(PROJECTS_DEPRECATED)
def cmd_project_archive(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_project(app, args.name, archived=False):
        case None:
            term.error("No hay proyectos activos.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(project):
            pass
    match app.tempo.archive_project(project.id):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Proyecto {project.name!r} archivado.")
            return 0


@tempo_deprecated(PROJECTS_DEPRECATED)
def cmd_project_unarchive(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_project(app, args.name, archived=True):
        case None:
            term.error("No hay proyectos archivados.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(project):
            pass
    match unarchive_project(app, project):
        case None:
            term.write("Cancelado.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Proyecto {project.name!r} desarchivado.")
            return 0


# --- Clientes -----------------------------------------------------------------


def select_client(app: Deps, name: str | None, *, archived: bool
                  ) -> Result[Client, DomainError] | None:
    """Como `select_project`, para clientes."""
    if name is not None:
        return app.tempo.find_client(name)
    every = app.tempo.list_clients(include_archived=True)
    candidates = [c for c in every if c.archived == archived]
    if not candidates:
        return None
    match app.terminal.choose("Numero de cliente o nombre", [c.name for c in candidates],
                              title="Elige un cliente", names=[c.name for c in every]):
        case Picked(index):
            return Ok(candidates[index])
        case Typed(typed):
            return app.tempo.find_client(typed)


def cmd_client_add(app: Deps, args: argparse.Namespace) -> int:
    match app.tempo.add_client(args.name):
        case Err(error):
            return fail(app.terminal, error)
        case Ok(client):
            app.terminal.write(f"Cliente {client.name!r} creado.")
            return 0


def cmd_client_list(app: Deps, args: argparse.Namespace) -> int:
    clients = app.tempo.list_clients(include_archived=args.archived)
    if not clients:
        app.terminal.write("No hay clientes.")
        return 0
    rows = [[c.name, "archivado" if c.archived else "activo"] for c in clients]
    for line in text_table(("Cliente", "Estado"), rows, set(), app.terminal.width()):
        app.terminal.write(line)
    return 0


def cmd_client_edit(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_client(app, args.name, archived=False):
        case None:
            term.error("No hay clientes activos.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    term.write("Enter conserva el valor actual.")
    name = term.text("Nombre", default=client.name,
                     validate=as_validator(lambda t: client_name_error(app, t, client)))
    match app.tempo.edit_client(client.id, name):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Cliente {name.strip()!r} actualizado.")
            return 0


def cmd_client_archive(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_client(app, args.name, archived=False):
        case None:
            term.error("No hay clientes activos.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    match app.tempo.archive_client(client.id):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Cliente {client.name!r} archivado.")
            return 0


def cmd_client_unarchive(app: Deps, args: argparse.Namespace) -> int:
    term = app.terminal
    match select_client(app, args.name, archived=True):
        case None:
            term.error("No hay clientes archivados.")
            return 1
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    match app.tempo.unarchive_client(client.id):
        case Err(error):
            return fail(term, error)
        case Ok():
            term.write(f"Cliente {client.name!r} desarchivado.")
            return 0


# --- Reportes -----------------------------------------------------------------


@tempo_deprecated("reemplazado por tempo export")
def cmd_report(app: Deps, args: argparse.Namespace) -> int:
    """Mostraba el reporte de un periodo o exportaba un mes de algunos proyectos.
    Ya no tiene respuesta: las sesiones no guardan proyecto."""
    raise NotImplementedError("las sesiones no guardan proyecto")


@tempo_deprecated("reemplazado por tempo export")
def export(app: Deps, args: argparse.Namespace, projects: list[Project] | None) -> int:
    """Exportaba un mes de todos los proyectos o de algunos. Ya no tiene
    respuesta: las sesiones no guardan proyecto."""
    raise NotImplementedError("las sesiones no guardan proyecto")


def previous_month(tempo: Tempo) -> str:
    first_day = tempo.local(tempo.now()).replace(day=1)
    return (first_day - timedelta(days=1)).strftime("%Y-%m")


def ask_month(app: Deps) -> str:
    """Pide un mes; Enter elige el mes anterior, el que se suele facturar."""
    tempo = app.tempo
    default = previous_month(tempo)

    def problem(text: str) -> str | None:
        match parse_month(text, tempo.local(tempo.now())):
            case Err(invalid):
                return message(invalid)
            case Ok():
                return None

    answer = app.terminal.text(f"Mes (10 o AAAA-MM) [{default}]", default=default,
                               validate=problem)
    match parse_month(answer, tempo.local(tempo.now())):
        case Ok(month):
            return month
        case Err():
            raise AssertionError(f"respuesta sin validar: {answer!r}")


def pick_export_client(app: Deps) -> Result[Client, ClientNotFound]:
    """Elige entre todos los clientes, activos y archivados."""
    clients = app.tempo.list_clients(include_archived=True)
    # La migracion 0003_sesiones_por_cliente crea "Sin cliente" y los clientes no
    # se borran: siempre hay al menos uno.
    assert clients
    match app.terminal.choose("Numero de cliente o nombre", [c.name for c in clients],
                              title="Elige un cliente"):
        case Picked(index):
            return Ok(clients[index])
        case Typed(name):
            return app.tempo.find_client(name)


def ask_format(app: Deps) -> Format:
    formats: list[tuple[str, Format]] = [("CSV", "csv"), ("Markdown", "md")]
    match app.terminal.choose("Numero de formato", [label for label, _ in formats],
                              title="Elige un formato"):
        case Picked(index):
            return formats[index][1]
        case Typed():
            raise AssertionError("la lista de formatos no acepta nombres sueltos")


def cmd_export(app: Deps, args: argparse.Namespace) -> int:
    """Exporta el mes de un cliente. Lo que no llega por argumento se pregunta,
    en este orden: mes, cliente y formato."""
    term, tempo = app.terminal, app.tempo
    # mypy fija el tipo de `error` en el primer `case Err(error)` y rechazaria los
    # siguientes, que capturan otros tipos de falla: se declara con el tipo comun.
    error: DomainError
    fmt: Format | None = "csv" if args.csv else "md" if args.md else None
    if args.output is not None:
        match output_format(args.output, fmt):
            case Err(error):
                return fail(term, error)
            case Ok(fmt):
                pass
    if args.month is None:
        month = ask_month(app)
    else:
        match parse_month(args.month, tempo.local(tempo.now())):
            case Err(error):
                return fail(term, error)
            case Ok(month):
                pass
    if args.client is None:
        picked = pick_export_client(app)
    else:
        picked = tempo.find_client(args.client)
    match picked:
        case Err(error):
            return fail(term, error)
        case Ok(client):
            pass
    # Sesion abierta o mes vacio se informan antes de preguntar el formato.
    match tempo.month_report(month, client):
        case Err(error):
            return fail(term, error)
        case Ok():
            pass
    if fmt is None:
        fmt = ask_format(app)
    match tempo.export_month(month, client.id, fmt, args.output):
        case Err(error):
            return fail(term, error)
        case Ok(path):
            term.write(f"Reporte guardado en {path}.")
            return 0


def deprecated_command(text: str) -> Callable[[Deps, argparse.Namespace], int]:
    """Comando deprecado: sigue existiendo, avisa y no hace nada (sale con 1)."""
    def handler(app: Deps, args: argparse.Namespace) -> int:
        app.terminal.error(text)
        return 1
    return handler


REPORT_DEPRECATED = "`tempo report` esta deprecado y no hace nada; usa `tempo export`."
PROJECT_DEPRECATED = ("`tempo project` esta deprecado y no hace nada: las sesiones se registran"
                      " a un cliente (`tempo client`).")


# --- Argumentos ---------------------------------------------------------------


# argparse pasa sus propios textos por gettext. Esta tabla los traduce; los que
# no estan (errores de programacion al armar el parser) quedan en ingles.
ARGPARSE_TEXTS = {
    "usage: ": "uso: ",
    "positional arguments": "argumentos",
    "options": "opciones",
    "show this help message and exit": "mostrar esta ayuda y salir",
    "show program's version number and exit": "mostrar la version y salir",
    "%(prog)s: error: %(message)s\n": "%(prog)s: error: %(message)s\n",
    "argument %(argument_name)s: %(message)s": "argumento %(argument_name)s: %(message)s",
    "the following arguments are required: %s": "faltan los argumentos: %s",
    "one of the arguments %s is required": "falta uno de estos argumentos: %s",
    "unrecognized arguments: %s": "argumentos desconocidos: %s",
    "invalid choice: %(value)r (choose from %(choices)s)":
        "opcion invalida: %(value)r (opciones: %(choices)s)",
    "invalid %(type)s value: %(value)r": "valor invalido: %(value)r",
    "expected one argument": "falta el valor",
    "expected at most one argument": "se espera a lo sumo un valor",
    "expected at least one argument": "se espera al menos un valor",
    "not allowed with argument %s": "no se combina con %s",
    "ambiguous option: %(option)s could match %(matches)s":
        "opcion ambigua: %(option)s puede ser %(matches)s",
}


def translate_argparse() -> None:
    """Reemplaza la funcion de traduccion de argparse (`argparse._`, el gettext
    que usa para sus textos) por la tabla `ARGPARSE_TEXTS`. Tiene que correr
    antes de crear los parsers: algunos textos se traducen al construirlos."""
    setattr(argparse, "_", lambda text: ARGPARSE_TEXTS.get(text, text))


def positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("tiene que ser mayor a cero")
    return value


def build_parser(list_days: int, report_days: int) -> argparse.ArgumentParser:
    """`list_days` es el valor por defecto de `list --days`, que se muestra en la
    ayuda. `report_days` era el de `report --days` y ya no se usa: `tempo report`
    esta deprecado."""
    translate_argparse()
    parser = argparse.ArgumentParser(prog="tempo", description="Gestor de sesiones de trabajo.")
    parser.add_argument("--version", action="version",
                        version=f"tempo {tempo_package.__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMANDO")

    def add(name: str, handler: Callable[[Deps, argparse.Namespace], int], text: str,
            group: argparse._SubParsersAction[argparse.ArgumentParser] = commands,
            ) -> argparse.ArgumentParser:
        sub = group.add_parser(name, help=text, description=text)
        # command_parser: el parser mas especifico, para errores con su propio uso.
        sub.set_defaults(handler=handler, command_parser=sub)
        return sub

    session_id = "numero de la sesion (ver `tempo list`)"
    add("start", cmd_start,
        "iniciar una sesion con el cliente y el trabajo por defecto (ver `tempo config`)"
        ).add_argument("duration", metavar="DURACION", help="duracion, p. ej. 1h o 1h30m")
    add("status", cmd_status, "ver el estado y el tiempo restante de la sesion activa")
    add("pause", cmd_pause, "pausar la sesion activa")
    add("resume", cmd_resume, "reanudar la sesion pausada")
    add("extend", cmd_extend, "agregar tiempo a la sesion activa").add_argument(
        "duration", metavar="DURACION", help="tiempo a agregar, p. ej. 30m o 1h")
    add("stop", cmd_stop, "terminar la sesion activa")

    listing = add("list", cmd_list, "listar sesiones")
    listing.add_argument("--client", metavar="NOMBRE", help="solo las sesiones de ese cliente")
    listing.add_argument("--project", action="append", metavar="NOMBRE",
                         help="deprecado: se ignora")
    listing.add_argument("--days", type=positive_int, metavar="DIAS",
                         help=f"dias hacia atras (por defecto {list_days})")
    listing.add_argument("--limit", type=positive_int, metavar="CANTIDAD",
                         help="maximo de sesiones")

    add("edit", cmd_edit, "editar una sesion cerrada").add_argument(
        "id", type=int, metavar="ID", help=session_id)
    add("delete", cmd_delete, "borrar una sesion").add_argument(
        "id", type=int, metavar="ID", help=session_id)

    # Deprecado: los subcomandos se siguen aceptando, avisan y no hacen nada.
    project_stub = deprecated_command(PROJECT_DEPRECATED)
    project = add("project", project_stub, "deprecado: las sesiones se registran a un cliente")
    project_cmds = project.add_subparsers(dest="action", required=True, metavar="ACCION")
    project_name = "nombre del proyecto; sin nombre muestra la lista"
    add("add", project_stub, "deprecado", project_cmds).add_argument(
        "name", metavar="NOMBRE", help="nombre del proyecto")
    add("list", project_stub, "deprecado", project_cmds).add_argument(
        "--archived", action="store_true", help="incluir archivados")
    for action in ("edit", "archive", "unarchive"):
        add(action, project_stub, "deprecado", project_cmds).add_argument(
            "name", nargs="?", metavar="NOMBRE", help=project_name)

    client = add("client", lambda app, args: 0, "gestionar clientes")
    client_cmds = client.add_subparsers(dest="action", required=True, metavar="ACCION")
    client_name = "nombre del cliente; sin nombre muestra la lista"
    add("add", cmd_client_add, "crear un cliente", client_cmds).add_argument(
        "name", metavar="NOMBRE", help="nombre del cliente")
    add("list", cmd_client_list, "listar clientes", client_cmds).add_argument(
        "--archived", action="store_true", help="incluir archivados")
    add("edit", cmd_client_edit, "editar el nombre de un cliente",
        client_cmds).add_argument("name", nargs="?", metavar="NOMBRE", help=client_name)
    add("archive", cmd_client_archive, "archivar un cliente",
        client_cmds).add_argument("name", nargs="?", metavar="NOMBRE", help=client_name)
    add("unarchive", cmd_client_unarchive, "desarchivar un cliente",
        client_cmds).add_argument("name", nargs="?", metavar="NOMBRE", help=client_name)

    # Deprecado: acepta cualquier argumento (ver `main`), avisa y no hace nada.
    report = add("report", deprecated_command(REPORT_DEPRECATED),
                 "deprecado: usa `tempo export`")
    report.set_defaults(accepts_anything=True)

    exporting = add("export", cmd_export,
                    "exportar el mes de un cliente; lo que falte se pregunta")
    exporting.add_argument("--month", metavar="MES", help="mes: 10 o AAAA-MM")
    exporting.add_argument("--client", metavar="NOMBRE", help="cliente")
    formats = exporting.add_mutually_exclusive_group()
    formats.add_argument("--csv", action="store_true", help="formato CSV")
    formats.add_argument("--md", action="store_true", help="formato Markdown")
    exporting.add_argument("--output", metavar="ARCHIVO",
                           help="ruta de salida terminada en .csv o .md (por defecto,"
                                " en reports/)")

    config = add("config", cmd_config, "ver o cambiar la configuracion")
    config_cmds = config.add_subparsers(dest="setting", metavar="AJUSTE")
    add("alarm", cmd_config_alarm, "alarma al vencer la sesion; sin valor muestra el actual",
        config_cmds).add_argument("value", nargs="?", choices=("on", "off"), metavar="on|off",
                                  help="on: suena en loop; off: notificacion comun")
    add("client", cmd_config_client, "cliente de `tempo start`; sin valor muestra el actual",
        config_cmds).add_argument("value", nargs="?", metavar="NOMBRE",
                                  help='cliente activo; entre comillas si tiene espacios')
    add("work", cmd_config_work,
        "trabajo realizado de `tempo start`; sin valor muestra el actual",
        config_cmds).add_argument("value", nargs="?", metavar="TRABAJO",
                                  help='entre comillas si tiene espacios')
    return parser


# --- Configuracion ------------------------------------------------------------


def on_off(enabled: bool) -> str:
    return "on" if enabled else "off"


UNSET = "(sin definir)"


def client_setting(tempo: Tempo) -> str:
    match tempo.default_client():
        case Err(missing):
            return f"(borrado, #{missing.client_id})"
        case Ok(client):
            if client is None:
                return UNSET
            return f"{client.name} (archivado)" if client.archived else client.name


def work_setting(tempo: Tempo) -> str:
    work = tempo.settings().work
    return UNSET if work is None else work


def cmd_config(app: Deps, args: argparse.Namespace) -> int:
    app.terminal.write(f"alarm: {on_off(app.tempo.settings().alarm)}")
    app.terminal.write(f"client: {client_setting(app.tempo)}")
    app.terminal.write(f"work: {work_setting(app.tempo)}")
    return 0


def cmd_config_alarm(app: Deps, args: argparse.Namespace) -> int:
    """Sin valor muestra la alarma; con valor la cambia y muestra como quedo."""
    if args.value is not None:
        match app.tempo.set_alarm(args.value == "on"):
            case Ok():
                pass
            case Err(never):
                assert_never(never)
    app.terminal.write(f"alarm: {on_off(app.tempo.settings().alarm)}")
    return 0


def cmd_config_client(app: Deps, args: argparse.Namespace) -> int:
    """Sin valor muestra el cliente; con valor lo cambia y muestra como quedo."""
    if args.value is not None:
        match app.tempo.set_default_client(args.value):
            case Err(error):
                return fail(app.terminal, error)
            case Ok():
                pass
    app.terminal.write(f"client: {client_setting(app.tempo)}")
    return 0


def cmd_config_work(app: Deps, args: argparse.Namespace) -> int:
    """Sin valor muestra el trabajo; con valor lo cambia y muestra como quedo."""
    if args.value is not None:
        match app.tempo.set_default_work(args.value):
            case Err(error):
                return fail(app.terminal, error)
            case Ok():
                pass
    app.terminal.write(f"work: {work_setting(app.tempo)}")
    return 0


@tempo_deprecated("reemplazado por tempo export")
def validate_report_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Combinaciones de opciones de `report` que argparse no puede expresar solo."""
    exporting = args.month is not None
    if exporting and not (args.csv or args.md):
        parser.error("--month necesita --csv o --md")
    if (args.csv or args.md) and not exporting:
        parser.error("--csv y --md necesitan --month")
    if args.output is not None and not (exporting and args.project):
        parser.error("-o solo se usa al exportar con --project")
    if exporting and (args.days or args.from_date or args.to_date):
        parser.error("--month no se combina con --days, --from ni --to")
    if args.days is not None and (args.from_date or args.to_date):
        parser.error("--days no se combina con --from ni --to")
    if args.to_date is not None and args.from_date is None:
        parser.error("--to necesita --from")


def main(argv: Sequence[str] | None = None, deps: Deps | None = None) -> int:
    config: Config | None = None
    if deps is None:
        config = Config.from_env(os.environ)
        parser = build_parser(config.list_days, config.report_days)
    else:
        parser = build_parser(deps.list_days, deps.report_days)
    args, extra = parser.parse_known_args(argv)
    if extra and not getattr(args, "accepts_anything", False):
        args.command_parser.error(ARGPARSE_TEXTS["unrecognized arguments: %s"] % " ".join(extra))
    if config is not None:
        config.home.mkdir(parents=True, exist_ok=True)
        deps = build_deps(config)
    assert deps is not None
    deps.tempo.ensure_notifier()
    handler: Callable[[Deps, argparse.Namespace], int] = args.handler
    return handler(deps, args)


def entry() -> None:
    """Punto de entrada del ejecutable (`python -m tempo` o el zipapp instalado)."""
    try:
        code = main()
    except (KeyboardInterrupt, EOFError):
        # Ctrl+C o Ctrl+D en una pregunta: no es un error del programa.
        print("\nCancelado.", file=sys.stderr)
        code = 130
    sys.exit(code)
