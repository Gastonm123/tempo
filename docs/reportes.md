# Reportes y exportación

El armado del reporte es puro (`report.build_report`) y está separado del formato (`Renderer`) y del destino (`ReportStore`). `Tempo` combina las tres piezas y aplica las reglas de exportación. Un reporte es siempre de un solo cliente.

## `Report`

```python
build_report(sessions, *, tz, generated_at, client) -> Report
```

```
Report
├── client: str                          # nombre del cliente
├── months: tuple[MonthGroup, ...]       # en orden cronológico
│   └── MonthGroup(month: 'AAAA-MM', rows: tuple[ReportRow, ...])  · worked_s
└── generated_at: datetime
    · rows (todas las filas) · worked_s (total) · is_empty
```

`ReportRow(session_id, start, end, worked_s, paused_s, description)`, con `start` y `end` convertidos a `tz`. `duration_s` es la propiedad `end - start`, de modo que `duration_s = worked_s + paused_s` en toda fila.

Reglas de armado:

- Las sesiones abiertas se ignoran. La sesión en curso se consulta con `status`.
- Una sesión pertenece al mes local de su `start` (`start.strftime("%Y-%m")` después de convertir a `tz`) y ocupa una sola fila aunque cruce la medianoche o el fin de mes. Una sesión del 30/09 22:00 al 01/10 01:00 suma sus 3 h en septiembre y no aparece en octubre.
- `worked_s` de cada fila usa `sessions.worked_seconds(start, pauses, end)`, así que las pausas cuentan como en el resto del sistema, incluido el hueco no contado de un `extend` posterior al vencimiento.

`Tempo.report(start, end, client)` toma las sesiones del cliente con `start_at` en `[start, end)` (comparación de texto ISO en UTC, ver [persistencia](api/persistencia.md)) y arma el reporte con `tz` y `generated_at` del reloj.

## Exportación: `tempo export`

```
tempo export                                         # pregunta mes, cliente y formato
tempo export --month 10 --client "Acme SRL" --csv    # octubre del año actual
tempo export --month 2025-10 --client Acme --output ~/facturas/acme-octubre.md
```

Lo que no llega por argumento se pregunta, en este orden:

1. **Mes**: `Mes (10 o AAAA-MM) [AAAA-MM]`; Enter elige el mes anterior. Un mes inválido o que todavía no terminó se rechaza al escribirlo y se vuelve a preguntar.
2. **Cliente**: lista de todos los clientes, activos y archivados, sin filtrar por si tienen sesiones en el mes. No se puede crear uno desde acá.
3. **Formato**: lista CSV / Markdown. No se pregunta si se pasó `--csv`, `--md` u `--output`.

Antes de preguntar el formato se valida el mes del cliente (sesión abierta o mes vacío), así un error no llega después de responder todo.

### Formato y destino

| Caso | Formato | Destino |
|---|---|---|
| sin `--output` | `--csv`, `--md` o la pregunta | `saved_reports`: `$TEMPO_HOME/reports/tempo-AAAA-MM-<cliente>.<ext>` |
| con `--output RUTA` | la extensión de `RUTA` (`.csv` o `.md`, sin distinguir mayúsculas) | `loose_reports`: `RUTA`, relativa al directorio actual o absoluta |

`<cliente>` es `report.slug(nombre)`: minúsculas ASCII con guiones (`Acme S.A.` → `acme-s-a`); si no queda nada, `cliente`. `core.report_file_name(month, client, fmt)` arma el nombre.

`core.output_format(path, requested)` valida `--output`: otra extensión o ninguna da `InvalidOutput(path)`, y una extensión que no coincide con `--csv`/`--md` da `FormatMismatch(path, fmt)`. La CLI lo valida antes de preguntar nada.

En los dos casos el archivo se sobrescribe si existe, y el comando solo escribe el archivo y muestra `Reporte guardado en <ruta>.`; el reporte no se imprime.

### Validación: `month_report(month, client)`

Se evalúa en este orden:

| Falla | Condición |
|---|---|
| `MonthNotClosed(month)` | `month >= mes actual` (comparación de texto `AAAA-MM`): el mes actual y los futuros. Lo resuelve `check_month_closed`, que la CLI usa también al preguntar el mes |
| `OpenSessionInMonth(month, id)` | alguna sesión del cliente que empezó en el mes sigue abierta |
| `EmptyMonth(month)` | el cliente no tiene sesiones en el mes |

Los límites del mes salen de `month_bounds(month, tz)`: el primer instante del mes y del siguiente, en hora local, con el cambio de año resuelto (`2026-12` → `[2026-12-01, 2027-01-01)`).

`parse_month` acepta `N` o `NN` (mes del año en curso, en hora local) y `AAAA-MM`; cualquier otra cosa, o un mes fuera de 1–12, da `InvalidMonth`.

### Registro del export

```python
@atomic_write                                 # BEGIN IMMEDIATE ... COMMIT; sync() si Ok
def export_month(self, month, client_id, fmt, output):
    report = month_report(month, client)      # validación y lectura, con el lock tomado
    content = render_to_text(RENDERERS[fmt], report)
    store.add_export(month, client_id, now)
    destino.save(nombre, content, overwrite=True)
```

Cada export agrega una fila `(month, client_id, timestamp)` a `exports`, aunque el mes ya se haya exportado. La fila es solo un registro: exportar no bloquea nada, y las sesiones y los clientes se pueden seguir editando, así que reexportar un mes puede dar otro contenido.

Validación, lectura, registro y escritura van en la misma transacción. Si `save` lanza una excepción (disco lleno, permisos), el `ROLLBACK` descarta la fila. El archivo, en cambio, puede quedar truncado, porque el modo `"w"` lo vacía al abrirlo; un export posterior lo reescribe. Con `overwrite=True` el store no puede devolver `FileExists`; si lo hiciera, `export_month` lanza `AssertionError` (es un error de programación, no una falla esperable).

### Escritura del archivo

`DiskReportStore.save(name, content, overwrite)` resuelve `directory / name` (si `name` es absoluto, gana `name`), crea los directorios faltantes y abre con `encoding="utf-8"` y `newline=""`, para que el `\r\n` del CSV no se traduzca. Sin `overwrite` abre en modo `"x"`, que falla de forma atómica si el archivo existe; el `FileExistsError` se traduce a `Err(FileExists(path))`.

## CSV

```
id,cliente,inicio,fin,horas_trabajadas,horas_pausa,descripcion
2,Acme SRL,2026-10-01 09:00,2026-10-01 11:15,2.25,0.00,Maquetado del carrito
3,Acme SRL,2026-10-01 14:00,2026-10-01 16:30,2.50,0.00,Login con OAuth
```

- RFC 4180 con `csv.writer`: separador `,`, comillas solo cuando hacen falta, fin de línea `\r\n`.
- UTF-8 con BOM (`﻿` al inicio), para que Excel detecte la codificación. Google Sheets y LibreOffice lo ignoran; en Python se lee con `encoding="utf-8-sig"`.
- Una fila por sesión. Sin separadores de mes ni filas de total, que se sumarían dos veces en una planilla.
- `cliente` se repite en cada fila: el CSV no tiene encabezado aparte donde ponerlo.
- Fechas `AAAA-MM-DD HH:MM` en hora local. Horas en decimal con dos cifras (`segundos / 3600`, redondeo de `format`), no truncadas al minuto.
- `horas_pausa` incluye el hueco no contado de un `extend` posterior al vencimiento.

## Markdown

```markdown
# Reporte de horas — Octubre 2026

- **Cliente:** Acme SRL
- **Generado:** 2026-11-09 15:20
- **Total del mes:** 4:45

## Detalle de sesiones

| Inicio | Fin | Trabajado | En pausa | Duración | Trabajo realizado |
|---|---|---:|---:|---:|---|
| 2026-10-01 09:00 | 2026-10-01 11:15 | 2:15 | 0:00 | 2:15 | Maquetado del carrito |
| 2026-10-01 14:00 | 2026-10-01 16:30 | 2:30 | 0:00 | 2:30 | Login con OAuth |
```

- `Generado`: el momento del export en hora local.
- Sin ids internos: el archivo está pensado para compartirse.
- En las celdas, `|` se escapa como `\|` y los saltos de línea pasan a espacios.
- El título usa el nombre del mes en castellano. La exportación es siempre de un mes.
- A diferencia de la terminal, mantiene la ortografía normal y los tiempos en `H:MM`.

## Terminal

`TerminalRenderer(width)` imprime `Cliente: <nombre>` y, por cada mes, un separador `── Mes AAAA ──`, la tabla de sesiones y `Total del mes`; al final, el total general. Columnas: Inicio, Fin, Trabajado, En pausa, Duracion, Trabajo realizado. Va en ASCII, como el resto de la CLI, salvo los separadores `──`. Los tiempos van como `1h30m`, `5m` o `2h` (`durations.format_duration`), truncados al minuto.

Cada mes calcula sus propios anchos de columna. Con `width`, la última columna (la descripción) se acota a `width - (ancho de las demás + separadores)`, con un mínimo de 10 caracteres, y se corta con `...`. `width=None` desactiva el recorte.

Hoy ningún comando lo usa: lo usaba `tempo report`, que está deprecado. Se planea mostrar esta vista desde `tempo list`.
