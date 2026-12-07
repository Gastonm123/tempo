# Referencia de la CLI

```
tempo <comando> [opciones]
tempo --version
```

Los errores van a stderr con el prefijo `Error: ` y el mensaje de `cli.message()`. Los errores de argumentos los escribe argparse, en español, con el uso del subcomando que falló.

| Código | Significado |
|---|---|
| 0 | Éxito |
| 1 | Falla del dominio (`Err`), confirmación rechazada o comando deprecado |
| 2 | Uso incorrecto: argumentos inválidos o combinación de opciones no permitida |
| 130 | Cancelado con Ctrl+C o Ctrl+D en una pregunta |

## Textos

- Los mensajes, preguntas y la ayuda de la CLI van en ASCII, sin tildes; se conservan la `ñ`, `¿`, `¡` y los separadores `──` del reporte. Los reportes exportados (Markdown, CSV) y las notificaciones de escritorio usan la ortografía normal.
- Un adjetivo sin sustantivo escrito va en masculino (`Estado: pausado`); con sustantivo, concuerda (`Sesion pausada`).
- Las duraciones se muestran como se escriben: `1h30m`, `5m`, `2h`. El Markdown exportado usa `H:MM` y el CSV horas decimales.
- Causa y sugerencia se separan con un punto: `La sesion vencio a las 15:30. Usa ...`.

## Interacción

- **Listas.** Llevan un título (`Elige un cliente:`) y piden `Numero de cliente o nombre:`. Se elige por número, por el texto exacto de una opción o por el nombre de un cliente existente, aunque esté archivado. Cualquier otra respuesta muestra `Opcion invalida.` y repite la pregunta. Las acciones van como opciones de la lista: `Crear cliente`, `Mantener <cliente>` (en `edit`).
- **Confirmaciones.** `s`, `si`, `sí`, `y` o `yes` confirman; `n`, `no` o Enter cancelan.
- **Valores por defecto.** No se muestran, salvo el mes de `export` (`[AAAA-MM]`); Enter los conserva. Los comandos que editan lo avisan con `Enter conserva el valor actual.`.
- **Validación.** Cada respuesta se valida al ingresarla: si no sirve, se muestra el motivo y se repite esa pregunta. Ver la regla en [arquitectura.md](arquitectura.md#errores-como-valores).
- **Duraciones.** `1h`, `90m`, `1h30m`.
- **Fechas.** `AAAA-MM-DD HH:MM` en `edit`, en hora local. Los meses, `N` o `AAAA-MM`.

## Sesión activa

### `tempo start`

Interactivo, sin argumentos. Falla de entrada si ya hay una sesión activa.

1. **Cliente**: lista de clientes activos y `Crear cliente`. No hay opción para omitirlo: toda sesión tiene cliente; para trabajo sin cliente está "Sin cliente".
   - El nombre de un cliente archivado ofrece desarchivarlo. Responder que no cancela.
   - `Crear cliente` pide el nombre (no vacío ni repetido) y lo crea en ese momento.
2. **Duracion**.
3. **Trabajo de esta sesion** (obligatorio). Es el "trabajo realizado" de la sesión: la pregunta usa otro nombre porque se responde al empezar, pero `status`, `list`, `edit` y los reportes lo muestran como "Trabajo realizado".

```
Elige un cliente:
  1) Acme SRL
  2) Sin cliente
  3) Crear cliente
Numero de cliente o nombre: 1
Duracion (p. ej. 1h, 90m): 1h30m
Trabajo de esta sesion: Checkout con Mercado Pago
Sesion iniciada.
  Cliente:  Acme SRL
  Duracion: 1h30m
  Vence:    11:30
```

### `tempo status`

```
Cliente:           Acme SRL
Estado:            corriendo, vence a las 11:30
Restante:          1h12m
Trabajado:         18m
Trabajo realizado: Checkout con Mercado Pago
```

`Estado` puede ser `corriendo, vence a las HH:MM`, `pausado desde las HH:MM (hace 25m)` o `vencido a las HH:MM (usa ...)`. El restante se redondea hacia arriba al minuto y el trabajado se trunca.

### `tempo pause` · `tempo resume`

Sin argumentos. Fallan si no hay sesión, si ya está en ese estado o, para `pause`, si la sesión venció. Los dos muestran el tiempo restante:

```
Sesion pausada. Restante: 1h12m.
Sesion reanudada. Restante: 1h12m.
```

### `tempo extend <duración>`

Suma tiempo en cualquier estado. Sobre una sesión vencida, la reanuda desde ese momento sin contar el hueco.

```
Se agregaron 30m. Restante: 1h42m.
```

### `tempo stop`

Sin preguntas: cierra la sesión con el trabajo realizado cargado en `start`.

```
Sesion cerrada: 2026-11-09 10:00 -> 2026-11-09 11:00, trabajado 1h.
```

## Sesiones pasadas

### `tempo list [--client NOMBRE] [--days DIAS] [--limit CANTIDAD]`

| Opción | Default | |
|---|---|---|
| `--client` | todos | solo las sesiones de ese cliente |
| `--days` | 7 | días hacia atrás desde ahora |
| `--limit` | sin límite | las N más recientes, mostradas en orden cronológico |
| `--project` | — | deprecado: avisa por stderr y se ignora |

Columnas: Id, Cliente, Inicio, Fin (`en curso` si sigue abierta), Trabajado, Trabajo realizado (recortado al ancho de la terminal con `...`).

### `tempo edit <id>`

Solo sesiones cerradas, también de meses ya exportados. Muestra la sesión con la misma tabla que `list` y pregunta, en orden:

1. **Cliente**: la lista de `start` con `Mantener <cliente actual>` como primera opción.
2. **Trabajo realizado** (obligatorio).
3. **Inicio**: fecha válida.
4. **Fin**: fecha válida y posterior al inicio.

Enter conserva el valor actual de los tres últimos.

### `tempo delete <id>`

Muestra la sesión con la tabla de `list` y pide confirmación. Las pausas de la sesión se borran con ella.

## Clientes

```
tempo client add <nombre>
tempo client list [--archived]
tempo client edit [nombre]                # pregunta nombre
tempo client archive [nombre]
tempo client unarchive [nombre]
```

Los nombres con espacios van entre comillas: `tempo client edit "Acme SRL"`.

Sin nombre, `edit` y `archive` muestran la lista de activos y `unarchive` la de archivados; en la lista también se acepta el nombre de cualquier cliente. Con nombre, actúan sobre ese, aunque esté archivado. Archivar algo archivado o desarchivar algo activo falla con un error del dominio. Archivar un cliente no cambia sus sesiones; un cliente archivado no aparece en la lista de `start`.

`client edit` valida el nombre nuevo al ingresarlo (no vacío ni de otro cliente):

```
Enter conserva el valor actual.
Nombre: Acme SRL
Cliente 'Acme SRL' actualizado.
```

## Exportación

```
tempo export [--month MES] [--client NOMBRE] [--csv | --md] [--output ARCHIVO]
```

| Opción | Valor | Si falta |
|---|---|---|
| `--month` | `N` (año actual) o `AAAA-MM`; cualquier mes, incluido el actual | se pregunta; Enter = mes anterior |
| `--client` | nombre de un cliente, activo o archivado | lista de todos los clientes |
| `--csv` / `--md` | formato; excluyentes | lista CSV / Markdown, salvo con `--output` |
| `--output` | ruta terminada en `.csv` o `.md`, relativa al directorio actual o absoluta; su extensión define el formato | `$TEMPO_HOME/reports/tempo-AAAA-MM-<cliente>.<ext>` |

Solo escribe el archivo, sobrescribiéndolo si existe, e imprime su ruta:

```
Mes (10 o AAAA-MM) [2026-10]:
Elige un cliente:
  1) Acme SRL
  2) Sin cliente
Numero de cliente o nombre: 1
Elige un formato:
  1) CSV
  2) Markdown
Numero de formato: 2
Reporte guardado en /home/usuario/.local/tempo/reports/tempo-2026-10-acme-srl.md.
```

Detalle en [reportes.md](reportes.md).

## Configuración

```
tempo config
tempo config alarm [on|off]
```

`tempo config` muestra toda la configuración; `tempo config alarm` sin valor muestra solo la alarma:

```
alarm: on
```

`tempo config alarm on|off` activa o desactiva la alarma de vencimiento. El valor se guarda en la base (tabla `settings`) y el proceso de aviso lo relee enseguida:

| Valor | Al vencer la sesión |
|---|---|
| `on` (por defecto) | alarma en loop hasta 5 min, como en [notificaciones.md](notificaciones.md) |
| `off` | notificación común, sin loop; si la alarma estaba sonando, se corta |

```
Alarma desactivada: el vencimiento se avisa con una notificacion comun.
Alarma activada.
```

Los avisos de pausa larga no dependen de este valor.

## Comandos deprecados

| Comando | Reemplazo |
|---|---|
| `tempo report` (con cualquier argumento) | `tempo export` |
| `tempo project add\|list\|edit\|archive\|unarchive` | las sesiones se registran a un cliente: `tempo client` |

Siguen existiendo, pero solo muestran por stderr que están deprecados y qué usar, y salen con 1.

## Proceso de aviso

Los avisos los manda un proceso aparte, que el supervisor lanza con `python -m tempo.notifier_main`. No es un comando de la CLI. Ver [notificaciones.md](notificaciones.md).
