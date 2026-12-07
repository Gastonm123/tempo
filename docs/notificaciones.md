# Notificaciones y proceso de aviso

La CLI termina después de cada comando, así que los avisos los manda un proceso aparte, que se lanza con `python -m tempo.notifier_main` (no es un comando de la CLI). No guarda estado propio relevante: lee la base, calcula el próximo evento y duerme hasta entonces. La base sigue siendo la única fuente de verdad; matar el proceso no pierde nada.

Tres piezas:

| Pieza | Módulo | Rol |
|---|---|---|
| `Notifier` | `notifier.py` | Decide qué avisar y cuándo |
| `ProcessSupervisor` | `supervisor.py` | Mantiene un único proceso de aviso vivo y le indica que relea la base |
| `Alerter` | `alerts.py` | Muestra la notificación |

## `Notifier`

```python
Notifier(store, clock, alerter, pause_reminders, alarm_duration)
    .tick() -> float | None        # un paso: avisa lo pendiente, devuelve segundos a esperar
    .run(wake: threading.Event)    # loop: tick, clock.wait(wake, timeout), wake.clear()
```

`tick()` lee `store.active_session()` y `store.settings().alarm`, y calcula `session_state` con `clock.now()`:

| Estado | Acción | Devuelve |
|---|---|---|
| sin sesión abierta | desarma | `None` (espera sin límite) |
| `running` | arma `(session.id, expires_at)` y olvida los avisos de pausa | segundos hasta `expires_at` |
| `expired` y armado con ese mismo `(id, expires_at)`, alarma activada | desarma, hace sonar la alarma **Sesión terminada** y anota `(id, now + alarm_duration)` como alarma sonando | segundos hasta el corte de la alarma |
| `expired` y armado con ese mismo `(id, expires_at)`, alarma desactivada | desarma y avisa **Sesión terminada** con un aviso común (`alerter.send`) | `None` |
| `expired` sin armar | nada | `None` |
| `paused`, la pausa pasó más umbrales de `pause_reminders` que los ya avisados | desarma, avisa **Pausa larga** una vez y anota `(pause.id, umbrales pasados)` | segundos hasta el próximo umbral, o `None` si no quedan |
| `paused`, sin umbrales nuevos | desarma | segundos hasta el próximo umbral, o `None` si no quedan |

Antes de la tabla, si hay una alarma sonando, `tick` la corta con `alerter.silence()` cuando llegó su corte, cuando su sesión ya no está vencida (no hay sesión abierta, es otra sesión o volvió a `running`) o cuando la alarma quedó desactivada. Mientras siga sonando, `tick` devuelve el menor entre lo que indica la tabla y los segundos hasta el corte.

Las reglas que salen de la tabla:

- **El vencimiento se avisa una vez y solo si el proceso lo vio venir.** El arming en memoria evita repetir el aviso en cada `tick` y evita avisar un vencimiento viejo cuando el proceso arranca con la sesión ya vencida. Un `extend` produce un `expires_at` nuevo, que se arma en el siguiente `tick`; un `resume` también.
- **La alarma de vencimiento suena hasta `alarm_duration` (5 min, `Config.alarm_duration`).** `extend`, `stop` y `tempo config alarm off` la cortan antes: escriben en la base, mandan `SIGHUP`, y el `tick` siguiente ve la sesión `running` o cerrada, o la alarma desactivada. El botón **Detener** del toast la cierra desde Windows; el `silence()` posterior no encuentra nada que sacar y no falla. La alarma sonando vive solo en memoria: si el proceso muere mientras suena, el corte lo hace Windows por el `ExpirationTime` del toast.
- **La pausa larga se avisa a los 30 min y a la hora** (`Config.pause_reminders`). Lo avisado vive en memoria, como el vencimiento armado. Un proceso que arranca con la pausa ya pasada de algún umbral manda un solo aviso por todos los pasados y sigue con el próximo: a los 40 min avisa enseguida y otra vez a la hora; pasada la hora avisa una sola vez. Repetir un aviso que quizás salió antes del reinicio es inofensivo: es un aviso común y el proceso solo se reinicia si murió.

Textos:

```
Sesión terminada   Se cumplió el tiempo de Acme SRL (1h30m). Usá tempo extend para seguir o tempo stop para cerrarla.
Pausa larga        La sesión de Acme SRL lleva 1h pausada. Usá tempo resume para seguir.
```

El nombre es el del cliente de la sesión. El título no repite el nombre de la aplicación: con la aplicación registrada en Windows, el encabezado del toast ya muestra "tempo".

`run` duerme con `clock.wait(wake, timeout)`. Con `SystemClock` es `Event.wait`, que el handler de `SIGHUP` interrumpe al hacer `wake.set()`; el `tick` siguiente lee el estado nuevo. Si la señal llega entre el `wait` y el `clear()` se pierde, pero da igual: el loop hace `tick` inmediatamente después y la escritura que motivó la señal ya está commiteada.

Una falla del alerter (aviso, alarma o corte) no interrumpe el loop: se escribe en stderr (`tempo notifier: no se pudo avisar: ...`), que va a `notifier.log`.

## `ProcessSupervisor`

`supervisor.sync()` se llama en dos momentos: al inicio de cada comando de la CLI, a través de `Tempo.ensure_notifier()`, y después de cada operación de `Tempo` que escribe (sesiones, edición, borrado, clientes y exportación). Lo primero relanza un proceso caído aunque el comando sea una lectura (`status`, `list`); lo segundo hace que relea la base apenas cambia. En un comando que escribe, el proceso recibe dos `SIGHUP`, lo que solo cuesta un `tick` extra.

```
sync():
    (pid, inicio) = leer notifier.pid
    si inicio(pid) == inicio:              kill(pid, SIGHUP); fin
    flock(notifier.lock, LOCK_EX)              # se libera al cerrar el archivo
        si ahora hay uno vivo:                 fin   (otro comando lo lanzó mientras esperábamos)
        pid = posix_spawn(...)
        escribir "pid inicio(pid)" en notifier.pid
```

**Identificación.** `notifier.pid` guarda `PID inicio`, donde `inicio` es el instante de creación del proceso: el campo 22 de `/proc/<pid>/stat` (`starttime`, en ticks de reloj desde el arranque). `running_pid()` considera vivo el proceso si ese PID existe, no está en estado zombie (`Z`, `X`) y su inicio coincide. Un PID reciclado por otro programa tiene otro inicio. Al leer `stat`, los campos se separan después del último `)`, porque el nombre del proceso (campo 2) puede contener espacios y paréntesis.

El inicio existe desde la creación del proceso y el `exec` no lo cambia. Por eso la identidad no se toma de los argumentos: `/proc/<pid>/cmdline` queda vacío durante un instante mientras el hijo todavía está ejecutando el `exec` del intérprete (del orden de 1 de cada 300 a 1000 lanzamientos, consultando inmediatamente después de `posix_spawn`), y un `sync()` que cayera en esa ventana no reconocería el proceso recién lanzado y lanzaría un segundo.

Si el hijo muere antes de que el supervisor lea su inicio (por ejemplo, por un error al importar), no se escribe `notifier.pid`, y el próximo comando lo relanza.

**Exclusión.** El chequeo y el lanzamiento van bajo `flock` y el PID lo escribe el supervisor antes de soltar el lock, no el proceso hijo. Así un segundo comando que espere el lock siempre encuentra el PID del proceso recién lanzado.

**Lanzamiento.**

```python
os.posix_spawn(
    sys.executable, [sys.executable, "-m", "tempo.notifier_main"], env,   # env con PYTHONPATH
    file_actions=[
        (POSIX_SPAWN_OPEN, 0, os.devnull, O_RDONLY, 0),
        (POSIX_SPAWN_OPEN, 1, ".../notifier.log", O_WRONLY | O_CREAT | O_APPEND, 0o644),
        (POSIX_SPAWN_DUP2, 1, 2),
    ],
    setsid=True,
    setsigmask={SIGHUP},
)
```

- `PYTHONPATH` apunta al directorio que contiene el paquete: la raíz del repo al correr con `python -m tempo`, o el propio archivo zipapp (`~/.local/bin/tempo`) en la instalación. El mismo comando sirve en los dos casos.
- `setsid=True` crea una sesión nueva sin terminal de control: cerrar la terminal no le manda `SIGHUP` y Ctrl+C no le llega.
- `posix_spawn` en lugar de `subprocess.Popen`: el proceso es desacoplado a propósito, y un `Popen` descartado con el hijo vivo emite `ResourceWarning`. Además `Popen` no permite fijar la máscara de señales del hijo.

**La carrera del arranque.** La acción por defecto de `SIGHUP` es terminar el proceso. `tempo start` puede escribir dos veces seguidas (crear cliente, iniciar la sesión), y el segundo `sync()` puede mandar la señal antes de que el intérprete del hijo haya instalado el handler. Por eso el hijo nace con `SIGHUP` bloqueada (`setsigmask`). `serve_notifier` instala el handler y recién después la desbloquea con `pthread_sigmask(SIG_UNBLOCK, {SIGHUP})`: una señal que haya llegado durante el arranque queda pendiente y se entrega al handler en ese momento. `test_sighup_reloads_without_terminating` reproduce el caso mandando la señal inmediatamente después del lanzamiento, y falla si se quita `setsigmask`.

### Limitaciones

- **El proceso se relanza recién con el próximo comando.** Si muere con una sesión corriendo (reinicio de WSL o de Windows, `wsl --shutdown`, `kill`), queda caído hasta que se ejecute cualquier comando de tempo. Si para entonces la sesión ya venció, ese vencimiento no se avisa, porque el proceso no lo vio venir; `status` lo muestra como vencida.
- **Depende de Linux:** `/proc`, `flock`, `posix_spawn` con `setsid` y `setsigmask`. En otro sistema hace falta otra implementación de `Supervisor`.
- El proceso no termina solo: queda esperando sin límite cuando no hay sesión. `uninstall.sh` lo detiene.

## `Alerter`

```python
class Alerter(Protocol):
    def send(self, title: str, body: str) -> Result[None, AlertFailed]: ...
    def alarm(self, title: str, body: str, duration: timedelta) -> Result[None, AlertFailed]: ...
    def silence(self) -> Result[None, AlertFailed]: ...
```

`send` es un aviso común. `alarm` suena en loop hasta `silence()` o hasta `duration`. `silence` corta la alarma si hay una sonando y, si no, no hace nada.

`notifier_main.build_alerter(config)` devuelve `NullAlerter` si `TEMPO_NO_NOTIFY=1` y, si no, `FirstWorkingAlerter([WindowsToastAlerter(), NotifySendAlerter()])`. Para `send` y `alarm` prueba en orden y devuelve el primer `Ok` o un `AlertFailed` con los motivos de todos. `silence` se pide a todos, porque no se sabe cuál mostró la alarma.

### Toast de Windows desde WSL

`WindowsToastAlerter` ejecuta `powershell.exe -NoProfile -NonInteractive -Command <script>` con timeout de 30 s. Los tres scripts comparten un preludio que carga `Windows.UI.Notifications` (WinRT), elige el AppUserModelID y arma el toast a partir de su XML (`ToastGeneric`, título y cuerpo). Cada `powershell.exe` termina enseguida: el toast queda a cargo de Windows.

| Método | Script |
|---|---|
| `send` | Toast común, mostrado con `CreateToastNotifier(appId).Show(...)` |
| `alarm` | Toast con `scenario="alarm"`, audio `ms-winsoundevent:Notification.Looping.Alarm` en loop y un botón **Detener** (`activationType="system"`, `arguments="dismiss"`). Lleva `Tag = alarm`, `Group = tempo` y `ExpirationTime` = ahora + `duration` |
| `silence` | `ToastNotificationManager.History.Remove('alarm', 'tempo', appId)` |

- `scenario="alarm"` deja el toast en pantalla y el audio en loop hasta que se cierra. Windows solo respeta ese escenario si el toast tiene al menos un botón.
- `History.Remove` cierra el toast y corta el audio aunque lo haya mostrado otro `powershell.exe`; si el toast ya no está, no falla. Por eso alcanza con el tag y el grupo y no hace falta mantener vivo el proceso que lo mostró.
- Título, cuerpo y duración viajan en variables de entorno (`TEMPO_TITLE`, `TEMPO_BODY`, `TEMPO_ALARM_SECONDS`) y no interpolados en el script: no hay que escapar comillas ni caracteres especiales. `WSLENV` lista esas variables para que WSL las exporte al proceso de Windows.
- Windows solo muestra toasts de aplicaciones registradas, identificadas por un AppUserModelID que define el nombre y el ícono del encabezado. El script usa `tempo` si existe `HKCU:\Software\Classes\AppUserModelId\tempo`, y si no el AUMID de Windows PowerShell, que siempre está registrado (el toast se ve entonces como "Windows PowerShell").
- Un `powershell.exe` ausente, un código de salida distinto de 0 o un timeout dan `AlertFailed`.

### Registro de la aplicación

`install.sh`, cuando encuentra `powershell.exe`:

1. Obtiene `LocalApplicationData` de Windows (`C:\Users\<usuario>\AppData\Local`) y genera `tempo\tempo.png` con `scripts/make_icon.py`.
2. Crea `HKCU\Software\Classes\AppUserModelId\tempo` con `DisplayName = tempo` e `IconUri` apuntando al PNG.

Es una clave del usuario: no requiere administrador. `uninstall.sh` borra la clave y el directorio del ícono.

### `notify-send`

Alternativa para Linux con libnotify. En WSL normalmente no está instalado; queda como segundo intento de la cadena. No tiene alarma en loop: `alarm` muestra un aviso común y `silence` no hace nada.
