# Arquitectura

```mermaid
flowchart TD
    main["cli.main: composición"] --> T[Terminal]
    main --> core[Tempo]
    core --> S[Store]
    core --> C[Clock]
    core --> SV[Supervisor]
    core --> RS[ReportStore]
    core -. usa .-> R["report: build_report + Renderer"]
    core -. usa .-> calc["sessions: cálculos puros"]
    SV -- "posix_spawn / SIGHUP" --> N["proceso de aviso: Notifier"]
    N --> S
    N --> C
    N --> A[Alerter]
```

## Capas

| Capa | Módulos | Responsabilidad |
|---|---|---|
| Presentación | `cli.py`, `terminal.py`, `__main__.py` | Argumentos, preguntas interactivas, mensajes y códigos de salida |
| Dominio | `core.py`, `models.py`, `result.py` | Reglas de negocio expuestas como la API `Tempo` |
| Cálculo puro | `sessions.py`, `durations.py`, `report.py` | Tiempo trabajado, vencimiento, armado y formato de reportes |
| Infraestructura | `db.py`, `migrations/`, `store_files.py`, `clock.py`, `supervisor.py`, `alerts.py`, `notifier.py`, `notifier_main.py`, `config.py` | SQLite y su esquema, archivos, reloj, procesos, notificaciones |
| Transversal | `deprecation.py` | Marca de API deprecada (`@tempo_deprecated`) |

Las dependencias van hacia abajo. `Tempo` no conoce `Terminal`: nunca pregunta ni imprime. Las decisiones del usuario llegan como parámetros (`start(client_id, duration_s, description)`, `export_month(month, client_id, fmt, output)`), y es la CLI la que consulta, pregunta y después llama con la decisión tomada.

`sessions.py` y `durations.py` son funciones puras a propósito: no tienen efectos externos que reemplazar, así que una interfaz no aportaría nada. `report.py` separa `build_report` (puro, produce el dato `Report`) de los `Renderer`, que solo dan formato.

## Composición

`cli.main(argv, deps=None)` es el único lugar que conoce las implementaciones reales. Sin `deps`, lee `Config` del entorno y arma:

```python
Tempo(
    SqliteStore(config.db_path),
    SystemClock(),
    ProcessSupervisor(...),
    saved_reports=DiskReportStore(config.reports_dir),
    loose_reports=DiskReportStore(Path.cwd()),
)
```

Los tests pasan un `Deps` con `DummyTerminal` y un `Tempo` construido sobre fakes. El proceso de aviso no pasa por la CLI: tiene su propio punto de entrada, `python -m tempo.notifier_main`, que arma su `Notifier` en `serve_notifier`.

Cada pieza recibe solo el valor que necesita (`SqliteStore` recibe una ruta, no el `Config`).

## Interfaces

Todas son `typing.Protocol` con firmas y `...`, sin implementación. Las clases concretas las declaran explícitamente:

```python
class Clock(Protocol):
    def now(self) -> datetime: ...
    def wait(self, event: threading.Event, seconds: float | None) -> bool: ...

class SystemClock(Clock): ...
```

Declararlas hace que `mypy` marque una implementación incompleta (`Cannot instantiate abstract class ... with abstract attribute "wait"`). No hay herencia de código entre clases.

En protocolos que implementan dataclasses, los datos se declaran como atributos (`start: datetime`) y no como `@property`: `@dataclass` busca los defaults con `getattr` sobre la clase, encuentra la `property` heredada y la toma como valor por defecto del campo. Ver `Span` en `sessions.py`.

El detalle de cada interfaz está en [api/](api/).

## Errores como valores

```python
@dataclass(frozen=True, slots=True)
class Ok(Generic[T]):
    value: T

@dataclass(frozen=True, slots=True)
class Err(Generic[E]):
    error: E

type Result[V, F] = Ok[V] | Err[F]
```

Cada falla esperable es una dataclass inmutable en `result.py` (`MonthNotClosed(month)`, `InvalidOutput(path)`, …) y cada operación declara en su tipo cuáles puede devolver:

```python
def start(self, client_id: int, duration_s: int, description: str
          ) -> Result[ActiveStatus, SessionAlreadyActive | ClientNotFound | ClientArchived
                      | EmptyDescription]
```

`DomainError` es la unión de todas. La CLI las traduce a texto en `message()`, un `match` que termina en `assert_never`: una falla nueva sin mensaje es un error de `mypy`.

Reglas:

- Las excepciones de la stdlib se convierten en `Err` solo en el borde: `IntegrityError` de la regla `one_active` pasa a `SessionAlreadyActive`, `FileExistsError` a `FileExists`, un `ValueError` de `strptime` a `InvalidDate`.
- Una excepción que no corresponde a una falla esperable se vuelve a lanzar.
- `Tempo` valida todo antes de escribir, de modo que una operación nunca deja escrituras a medias que haya que deshacer. La validación corre dentro de la misma transacción que la escritura (`@atomic_write`), así que no puede quedar desactualizada por otro proceso.
- No hay resultados parciales: una falla siempre es un `Err` con el motivo.
- La CLI valida la entrada del usuario antes de llamar a `Tempo`: una fecha mal escrita, un nombre vacío o repetido o un "trabajo realizado" vacío se rechazan al ingresarlos, y la pregunta se repite con el motivo (o el comando falla antes de preguntar, si el dato vino como argumento). Llegar a `Tempo` con datos que la CLI podía validar y devolver ese error esperable al final no es aceptable: el usuario pierde lo que ya respondió.
- Lo que depende del estado, y no de lo que se escribió, se delega a `Tempo`: pausar una sesión ya pausada, archivar algo archivado, exportar un mes vacío. La CLI no tiene ese contexto de forma confiable (otro proceso puede cambiarlo) y muestra el `Err` que devuelve `Tempo`. `Tempo` igual valida todo, así que las validaciones de la CLI son para la interacción, no para la integridad de los datos.
- Las únicas excepciones atrapadas fuera del borde son `KeyboardInterrupt` y `EOFError` en `cli.entry()`, que muestran "Cancelado." y salen con 130.

En una función con varios `match` sobre resultados distintos hay que declarar `error: DomainError` al inicio: `mypy` fija el tipo de una variable de captura en el primer `case Err(error)` y rechaza los siguientes.

## Deprecación

Lo deprecado sigue existiendo, pero el código vivo ya no lo usa. Se marca con `@tempo_deprecated("motivo")` (`deprecation.py`), equivalente a `warnings.deprecated` de Python 3.13: cada llamada emite un `DeprecationWarning` y el motivo queda en `__deprecated__`. Los tests corren con `-W error::DeprecationWarning`, así que una llamada desde código vivo hace fallar la suite.

- Las funciones de proyectos (`Store`, `Tempo`, CLI) y las de meses bloqueados están deprecadas. Las que dependían de que una sesión tuviera proyecto (`Tempo.export_month_filtered`, `Tempo._locked_month`, `cmd_report`) siguen existiendo pero lanzan `NotImplementedError`.
- Los comandos deprecados de la CLI (`tempo report`, `tempo project …`) siguen registrados: avisan por stderr qué usar en su lugar y salen con 1. `tempo report` acepta cualquier argumento para que un uso viejo reciba el aviso y no un error de argumentos.
- Una dataclass o un parámetro deprecado se documenta en el docstring (`Project`, `ProjectSummary`, `archive_client(cascade=...)`).

## Archivos de datos

```
~/.local/tempo/            # o $TEMPO_HOME
├── tempo.db               # SQLite (WAL: además tempo.db-wal y tempo.db-shm)
├── notifier.pid           # "PID inicio" del proceso de aviso
├── notifier.lock          # flock para no lanzar dos procesos de aviso
├── notifier.log           # stdout/stderr del proceso de aviso
└── reports/               # exports sin --output: tempo-AAAA-MM-<cliente>.csv|md
```

`TEMPO_NO_NOTIFY=1` reemplaza el alerter por `NullAlerter`. Son las dos únicas variables de entorno que se leen, y se leen una sola vez en `Config.from_env`.
