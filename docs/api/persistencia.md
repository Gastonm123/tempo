# Persistencia

`db.py` define la interfaz `Store` y su única implementación, `SqliteStore`. Es el único módulo que escribe SQL, junto con `tempo/migrations/`, que crea y transforma el esquema.

## Esquema

Es el resultado de aplicar las migraciones `0001` a `0003` (ver [Migraciones](#migraciones)).

```mermaid
erDiagram
    clients ||--o{ sessions : "client_id"
    clients ||--o{ exports : "client_id (opcional)"
    clients ||--o{ projects : "client_id (deprecado)"
    sessions ||--o{ pauses : "session_id, cascade"
    clients {
        INTEGER id PK
        TEXT name UK
        INTEGER archived
    }
    projects {
        INTEGER id PK
        TEXT name UK
        INTEGER client_id FK
        TEXT description
        INTEGER archived
    }
    sessions {
        INTEGER id PK
        TEXT description
        TEXT start_at
        INTEGER duration_s
        TEXT end_at
        INTEGER client_id FK
    }
    pauses {
        INTEGER id PK
        INTEGER session_id FK
        TEXT start_at
        TEXT end_at
    }
    exports {
        INTEGER id PK
        TEXT month
        TEXT timestamp
        INTEGER client_id FK
    }
    migrations {
        TEXT name PK
        TEXT applied_at
    }
```

```sql
CREATE TABLE clients (
    id       INTEGER PRIMARY KEY,
    name     TEXT    NOT NULL UNIQUE,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

-- Deprecada: ningun comando la usa.
CREATE TABLE projects (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL UNIQUE,
    client_id   INTEGER REFERENCES clients(id),
    description TEXT    NOT NULL DEFAULT '',
    archived    INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);
CREATE TRIGGER project_client_immutable ...;

CREATE TABLE sessions (
    id          INTEGER PRIMARY KEY,
    description TEXT    NOT NULL DEFAULT '',
    start_at    TEXT    NOT NULL,
    duration_s  INTEGER NOT NULL CHECK (duration_s > 0),
    end_at      TEXT,
    CHECK (end_at IS NULL OR end_at >= start_at),
    client_id   INTEGER REFERENCES clients(id)
);
CREATE UNIQUE INDEX one_active ON sessions((1)) WHERE end_at IS NULL;
CREATE INDEX sessions_start ON sessions(start_at);

CREATE TABLE pauses (
    id         INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    start_at   TEXT    NOT NULL,
    end_at     TEXT,
    CHECK (end_at IS NULL OR end_at >= start_at)
);
CREATE UNIQUE INDEX one_open_pause ON pauses(session_id) WHERE end_at IS NULL;

CREATE TABLE exports (
    id        INTEGER PRIMARY KEY,
    month     TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    client_id INTEGER REFERENCES clients(id)
);
CREATE INDEX exports_month ON exports(month);

CREATE TABLE migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);

CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```

### Detalles

**`one_active`.** Un índice único sobre la expresión constante `(1)`, parcial a `end_at IS NULL`: todas las sesiones abiertas tendrían la misma clave, así que puede existir una sola. Las cerradas no entran en el índice. `one_open_pause` aplica la misma idea por sesión.

**Fechas.** `start_at`, `end_at`, `exports.timestamp` y `migrations.applied_at` son texto ISO-8601 en UTC con resolución de segundos, por ejemplo `2026-11-09T13:00:00+00:00` (`to_db`/`from_db`). Al tener todas el mismo formato y offset, el orden lexicográfico coincide con el cronológico: los `CHECK (end_at >= start_at)`, el índice `sessions_start` y los rangos de `sessions_between` comparan texto. `from_db` devuelve `datetime` con zona UTC; la conversión a hora local es responsabilidad de quien muestra.

**`sessions.client_id` opcional.** La migración 0003 la agregó con `ALTER TABLE ... ADD COLUMN`, que no admite una columna `NOT NULL` con `REFERENCES`. Que toda sesión tenga cliente lo garantiza el código: `Tempo.start` y `Tempo.edit_session` lo exigen, y la migración no deja ninguna sesión sin cliente. Con `foreign_keys = ON`, un valor no nulo tiene que existir en `clients`; un `NULL` se aceptaría.

**`exports`.** Una fila por export: `month` (`AAAA-MM` en hora local, calculado por `Tempo.month_of`), `client_id` y `timestamp`. Es solo un registro; no bloquea nada. Las filas anteriores a la migración 0003 eran exports de todos los proyectos y quedaron con `client_id` `NULL`.

**Borrados.** Solo se borran sesiones (con sus pausas, por la cascada). Los clientes se archivan, nunca se borran, por eso sus claves foráneas no declaran acción.

### Conexión y migraciones

| Ajuste | Valor | Motivo |
|---|---|---|
| `isolation_level` | `None` | Autocommit fuera de `transaction()`; las transacciones se abren explícitamente |
| `foreign_keys` | `ON` | SQLite las ignora por defecto |
| `busy_timeout` | 5000 ms | Un segundo proceso espera el lock en lugar de fallar con `database is locked` |
| `journal_mode` | `WAL` (solo en archivo) | Lectores y un escritor concurrentes; el proceso de aviso lee mientras la CLI escribe |
| `row_factory` | `sqlite3.Row` | Acceso por nombre de columna |

Después de configurar la conexión, `SqliteStore` llama a `migrations.migrate(conn)`.

### Migraciones

Cada migración es un módulo de `tempo/migrations/` llamado `NNNN_descripcion.py` con una función `apply(conn)`. Una migración publicada no se modifica: un cambio de esquema o de datos va en una migración nueva con el número siguiente.

| Migración | Cambio |
|---|---|
| `0001_inicial` | Clientes, proyectos, sesiones con `project_id`, pausas y `exports(month, exported_at)`. Todo con `IF NOT EXISTS` |
| `0002_migrations` | Tabla `migrations`; registra `0001_inicial` y `0002_migrations` |
| `0003_sesiones_por_cliente` | Crea "Sin cliente"; `sessions.client_id` reemplaza a `project_id`; `exports` suma `client_id` y renombra `exported_at` a `timestamp` |
| `0004_settings` | Tabla `settings` (clave, valor), vacía |

`migrate(conn)`:

1. Lista los módulos del paquete con `pkgutil.iter_modules`, que también funciona dentro del zipapp instalado, y los ordena por nombre.
2. Para cada uno abre `BEGIN IMMEDIATE` y lee de `migrations` cuáles ya se aplicaron (ninguna si la tabla todavía no existe). Si falta, corre `apply`, la registra en `migrations` y pone `PRAGMA user_version` en su número. Todo va en la misma transacción: una migración que falla no deja nada a medias.
3. Releer lo aplicado dentro de cada transacción hace que dos procesos que abren la base a la vez no repitan una migración: el segundo espera el lock y después la encuentra registrada.

La tabla `migrations` es la que decide qué falta correr. Si no existe, se corren todas desde la primera; por eso `0001_inicial` es idempotente: las bases creadas antes de que existiera el registro ya tienen ese esquema, y volver a correrla no cambia nada. `user_version` queda con el número de la última aplicada, solo para inspeccionar la base sin consultar la tabla.

`0003_sesiones_por_cliente` transforma las tablas en el lugar (`ADD COLUMN`, `UPDATE`, `DROP COLUMN`, `RENAME COLUMN`, disponibles desde SQLite 3.35), sin recrearlas: las sesiones y las pausas conservan sus ids. Cada sesión toma el cliente de su proyecto, y las de proyectos sin cliente quedan en "Sin cliente".

### Transacciones

`transaction()` devuelve un context manager:

- Abre `BEGIN IMMEDIATE`, que toma el lock de escritura de la base al empezar, no en la primera escritura. Si otro proceso lo tiene, espera hasta `busy_timeout`; pasado ese plazo lanza `sqlite3.OperationalError` (no se traduce: es inesperado).
- Si ya hay una transacción abierta en la conexión, se une a ella sin abrir otra.
- Ante cualquier excepción hace `ROLLBACK` y la vuelve a lanzar.
- Al salir normalmente hace `COMMIT`, aunque no se haya escrito nada.

Si el proceso muere con una transacción abierta, SQLite la descarta al reabrir la base.

### Concurrencia

Cada operación de `Tempo` que escribe está decorada con `@atomic_write`, que corre el método completo, **lectura y validación incluidas**, dentro de una sola `transaction()`:

```python
def wrapper(self, /, *args, **kwargs):
    with self._store.transaction():          # BEGIN IMMEDIATE
        result = method(self, *args, **kwargs)
    if result is Ok:                         # después del COMMIT
        self._supervisor.sync()
    return result
```

`@atomic_write` tiene dos responsabilidades, la transacción y el aviso al supervisor, y las reúne a propósito: entre ellas hay una restricción de orden (el `sync()` tiene que ocurrir después del `COMMIT`, ver abajo) y un único decorador la garantiza en todos los métodos que escriben. Con decoradores separados, el orden dependería de cómo se apilan en cada método, y apilarlos al revés haría que el proceso de aviso relea el estado viejo sin que ningún test lo marque.

Es bloqueo pesimista y en SQLite sale casi gratis: la base admite un solo escritor, así que con el lock de escritura tomado antes de leer, nada de lo validado puede cambiar hasta el `COMMIT`. Un segundo comando concurrente espera en su `BEGIN IMMEDIATE`, lee el estado que dejó el primero y valida contra eso:

| Carrera | Resultado del segundo comando |
|---|---|
| dos `start` | `SessionAlreadyActive` |
| dos `pause` | `AlreadyPaused` |
| dos `resume` | `NotPaused` |
| `stop` y `extend` | el que llega segundo encuentra la sesión cerrada: `NoActiveSession` |
| `edit` o `delete` y un export del mismo mes | el export incluye la sesión como estaba en el momento de su `COMMIT`, o ya editada o borrada si el otro confirmó primero |

Detalles que sostienen la garantía:

- Las fallas se detectan antes de la primera escritura, así que un `Err` hace `COMMIT` de una transacción vacía; nunca hay que deshacer escrituras parciales.
- El supervisor se avisa después del `COMMIT`. Con WAL, el proceso de aviso solo ve lo confirmado: un `SIGHUP` previo al `COMMIT` lo haría releer el estado viejo.
- WAL también evita que el lock bloquee a los lectores: el proceso de aviso, `status` y `list` leen mientras otro proceso escribe.
- El lock se mantiene lo que dura la validación y la escritura, del orden de milisegundos. En `export_month` incluye el render del reporte y la escritura del archivo, para que la fila de `exports` y el archivo se confirmen o se descarten juntos.

`tests/test_core.py::ConcurrencyTest` reproduce la carrera de dos `pause` con dos conexiones a la misma base: una toma el lock y abre una pausa mientras la otra espera; la segunda debe devolver `AlreadyPaused`. Con la validación fuera de la transacción, el test termina en `IntegrityError` de `one_open_pause`.

#### Riesgo aceptado: edición concurrente

`tempo edit` es la única operación que lee, espera a la persona y recién después escribe. La CLI muestra los valores actuales, la persona responde y entonces llama a `edit_session` con los cuatro campos completos. `@atomic_write` protege la llamada, pero no el intervalo en que la persona está escribiendo. Si en ese lapso otro proceso modifica la misma sesión, por ejemplo otro `edit`, `edit_session` reescribe cliente, descripción, inicio y fin con lo que se cargó, y el cambio intermedio se pierde. Las reglas se siguen validando dentro de la transacción.

Es un riesgo aceptado. El peor caso es que una escritura sobre una sesión cerrada pise a otra (last write wins), sin corromper la base ni violar ninguna invariante. Cerrarlo requeriría bloqueo optimista: una columna `version` en `sessions`, incrementada en cada escritura de la sesión y de sus pausas, y un `UPDATE ... WHERE id = ? AND version = ?` con verificación de `rowcount`. No se justifica para una herramienta de un solo usuario.

## `Store`

Los métodos de escritura no abren transacciones propias: las agrupa quien llama (`Tempo`) con `transaction()`. Los que pueden violar una restricción esperable devuelven `Result`; cualquier otra `IntegrityError` se vuelve a lanzar.

### Clientes

| Método | Notas |
|---|---|
| `add_client(name) -> Result[Client, ClientNameTaken]` | `IntegrityError` sobre `clients.name` → `ClientNameTaken` |
| `get_client(id) -> Client \| None` | |
| `find_client(name) -> Client \| None` | Búsqueda exacta, incluye archivados |
| `list_clients(*, include_archived) -> list[Client]` | Ordenados por nombre |
| `rename_client(id, name) -> Result[None, ClientNameTaken]` | |
| `set_client_archived(id, archived)` | |

### Proyectos (deprecados)

Todos llevan `@tempo_deprecated`: la tabla `projects` sigue en la base, pero ninguna operación viva la usa.

| Método | Notas |
|---|---|
| `add_project(name, client_id, description) -> Result[Project, ProjectNameTaken]` | `IntegrityError` sobre `projects.name` → `ProjectNameTaken` |
| `get_project(id)`, `find_project(name) -> Project \| None` | `client_name` viene de un `LEFT JOIN` |
| `list_projects(*, include_archived, client_id=None) -> list[Project]` | Filtro opcional por cliente; ordenados por nombre |
| `update_project(id, *, name, description) -> Result[None, ProjectNameTaken]` | El cliente no se toca |
| `set_project_archived(id, archived)` | |

### Sesiones

| Método | Notas |
|---|---|
| `add_session(client_id, description, start_at, duration_s) -> Result[Session, SessionAlreadyActive]` | `IntegrityError` de `one_active` → `SessionAlreadyActive(id de la activa)` |
| `get_session(id)`, `active_session() -> Session \| None` | Con cliente y pausas |
| `sessions_between(start, end, client_id=None, limit=None) -> list[Session]` | `start_at` en `[start, end)`, orden cronológico; con `client_id`, solo las de ese cliente. Con `limit`, las N más recientes (subconsulta `DESC LIMIT`), devueltas en orden cronológico |
| `update_session(id, *, client_id, description, start_at, duration_s, end_at)` | Reemplaza todos los campos; `end_at=None` reabre |
| `delete_session(id)` | Las pausas caen por cascada |

Las pausas de un conjunto de sesiones se cargan con una sola consulta `WHERE session_id IN (...)`, ordenadas por inicio.

### Pausas y exports

| Método | Notas |
|---|---|
| `open_pause(session_id, start_at)` | `end_at = NULL` |
| `close_pause(session_id, end_at)` | Cierra la pausa abierta, si existe |
| `add_closed_pause(session_id, start_at, end_at)` | Usado por `extend` para el hueco posterior al vencimiento |
| `replace_pauses(session_id, pauses: Sequence[Span])` | Borra y reinserta; usado por `edit` |
| `add_export(month, client_id, timestamp)` | Agrega una fila por export, aunque se repita el mes |
| `is_month_locked(month) -> bool` | Deprecado: existe alguna fila en `exports` para ese mes |
| `exported_months() -> list[str]` | Deprecado: meses distintos de `exports`, ordenados |

### Configuración

| Método | Notas |
|---|---|
| `settings() -> Settings` | Una clave sin fila en `settings` toma su valor por defecto |
| `set_alarm(enabled)` | Upsert de la clave `alarm` con `on` u `off` |
| `set_default_client(client_id)` | Upsert de la clave `client` con el id del cliente |
| `set_default_work(text)` | Upsert de la clave `work` con el texto |

## Modelos

Dataclasses inmutables (`frozen=True, slots=True`) en `models.py`:

```python
Client(id, name, archived)
Project(id, name, client_id, client_name, description, archived)   # deprecado
Pause(id, start, end)                                # implementa Span
Settings(alarm: bool = True, client_id: int | None = None, work: str | None = None)
Session(id, client_id, client_name, description,
        start_at, duration_s, end_at, pauses: tuple[Pause, ...])   # .is_open
```

`Session` trae desnormalizado el nombre del cliente, que es lo que necesitan todas las vistas.
