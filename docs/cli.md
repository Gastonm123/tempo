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
- **Confirmaciones.** `s`, `si`, `sí`, `y` o `yes` confirman; `n`, `no` o Enter cancelan. La de `start` es estricta: `[y/n]` acepta solo `y`, `Y`, `n` o `N` y repite la pregunta ante cualquier otra respuesta, también Enter.
- **Valores por defecto.** No se muestran, salvo el mes de `export` (`[AAAA-MM]`); Enter los conserva. Los comandos que editan lo avisan con `Enter conserva el valor actual.`.
- **Validación.** Cada respuesta se valida al ingresarla: si no sirve, se muestra el motivo y se repite esa pregunta. Ver la regla en [arquitectura.md](arquitectura.md#errores-como-valores).
- **Duraciones.** `1h`, `90m`, `1h30m`; se pasan como argumento (`start`, `extend`).
- **Fechas.** `AAAA-MM-DD HH:MM` en `edit`, en hora local. Los meses, `N` o `AAAA-MM`.

## Sesión activa

### `tempo start <duración>`

La duración es obligatoria: sin ella falla argparse (código 2) y con un formato inválido falla `Duracion invalida` (código 1). El cliente y el trabajo realizado salen de la configuración (`tempo config client` y `tempo config work`, ver [Configuración](#configuración)). En orden:

1. Falla si ya hay una sesión activa.
2. **Cliente por defecto.**
   - Sin configurar: avisa `No hay un cliente por defecto configurado; elige uno.` y muestra la lista de clientes activos con `Crear cliente`. El nombre de un cliente archivado ofrece desarchivarlo (responder que no cancela) y `Crear cliente` pide el nombre (no vacío ni repetido). El elegido queda guardado como cliente por defecto.
   - Archivado: falla con `El cliente 'X' esta archivado. Cambialo con ...`.
   - Borrado: falla con `El cliente por defecto (#ID) esta borrado. Cambialo con ...`.
3. **Trabajo por defecto.** Sin configurar: avisa `No hay un trabajo por defecto configurado; escribe uno.`, lo pide (no vacío) y lo guarda como trabajo por defecto.
4. **Previsualización** con el formato `Etiqueta: valor` y la confirmación `[y/n]`. `y` o `Y` inician la sesión; `n` o `N` cancelan (código 1) y muestran cómo cambiar los valores por defecto. Lo guardado en los pasos 2 y 3 queda guardado aunque se cancele.

```
$ tempo start 1h30m
Se va a iniciar esta sesion:
  Cliente:           Acme SRL
  Duracion:          1h30m
  Vence:             11:30
  Trabajo realizado: Checkout con Mercado Pago
¿Iniciar? [y/n]: y
Sesion iniciada, vence a las 11:30.
```

Al cancelar:

```
¿Iniciar? [y/n]: n
Cancelado. Para cambiar los valores por defecto:
  tempo config client "<nombre>"
  tempo config work "<trabajo>"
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
tempo config client ["NOMBRE"]
tempo config work ["TRABAJO"]
```

`tempo config` muestra toda la configuración, una línea `clave: valor` por ajuste. Cada subcomando sin valor muestra solo su línea:

```
alarm: on
client: Acme SRL
work: Checkout con Mercado Pago
```

Un valor sin configurar se muestra como `(sin definir)`. Si el cliente por defecto se archivó, se muestra `Acme SRL (archivado)`, y si ya no existe, `(borrado, #ID)`.

`tempo config client "NOMBRE"` fija el cliente por defecto de `start`. Tiene que existir y estar activo (`No existe el cliente ...`, `El cliente ... esta archivado.`). Se guarda su id, así que renombrarlo con `tempo client edit` no lo pierde. `tempo config work "TRABAJO"` fija el trabajo realizado por defecto, que no puede estar vacío. Los dos reciben un único argumento: un valor con espacios va entre comillas, y `tempo config client Acme SRL` falla con `argumentos desconocidos: SRL` (código 2). Con valor, muestran la línea con el valor que quedó. No hay forma de borrar un valor por defecto; solo se reemplaza.

`tempo config alarm on|off` activa o desactiva la alarma de vencimiento y muestra el valor que quedó, con el mismo formato (`alarm: off`). El valor se guarda en la base (tabla `settings`) y el proceso de aviso lo relee enseguida:

| Valor | Al vencer la sesión |
|---|---|
| `on` (por defecto) | alarma en loop hasta 5 min, como en [notificaciones.md](notificaciones.md) |
| `off` | notificación común, sin loop; si la alarma estaba sonando, se corta |

Los avisos de pausa larga no dependen de este valor.

## Comandos deprecados

| Comando | Reemplazo |
|---|---|
| `tempo report` (con cualquier argumento) | `tempo export` |
| `tempo project add\|list\|edit\|archive\|unarchive` | las sesiones se registran a un cliente: `tempo client` |

Siguen existiendo, pero solo muestran por stderr que están deprecados y qué usar, y salen con 1.

## Proceso de aviso

Los avisos los manda un proceso aparte, que el supervisor lanza con `python -m tempo.notifier_main`. No es un comando de la CLI. Ver [notificaciones.md](notificaciones.md).
