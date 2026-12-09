# Changelog

Todos los cambios visibles para el usuario se registran en este archivo.

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y las
versiones siguen [Versionado Semántico](https://semver.org/lang/es/). Cada versión
tiene un tag de git `vX.Y.Z`.

## [Sin publicar]

### Agregado

- `tempo config` muestra la configuración y `tempo config alarm on|off` activa o
  desactiva la alarma de vencimiento. Con `off` el vencimiento se avisa con una
  notificación común, sin sonido en loop; si la alarma está sonando, se corta. El
  valor se guarda en la base y por defecto es `on`. Los avisos de pausa larga no
  cambian.
- `tempo config client "NOMBRE"` y `tempo config work "TRABAJO"` fijan el cliente y
  el trabajo realizado por defecto de `tempo start`. Cada uno recibe un único
  argumento: un valor con espacios va entre comillas.

### Cambiado

- `tempo start` recibe la duración como argumento obligatorio (`tempo start 1h`) y
  usa el cliente y el trabajo realizado por defecto. Antes de iniciar muestra la
  sesión y espera `y` para iniciarla o `n` para cancelar. Si falta un valor por
  defecto, lo pide y lo guarda. Con un cliente por defecto archivado o borrado,
  falla e indica cómo cambiarlo.
- `tempo export` acepta cualquier mes, también el que está en curso. Enter en la
  pregunta del mes sigue eligiendo el mes anterior.

### Eliminado

- Las preguntas de duración y de trabajo realizado de `tempo start`.
- La restricción de exportar solo meses terminados.

## [0.2.0] - 2026-11-27

### Agregado

- `tempo export` exporta el mes de un cliente. Acepta `--month`, `--client`,
  `--csv`/`--md` y `--output`; lo que no se pasa se pregunta, en ese orden: mes
  (Enter elige el mes anterior), cliente (todos, incluidos los archivados) y formato.
- `--output` elige la ruta del archivo; su extensión (`.csv` o `.md`) define el
  formato. Sin `--output`, el reporte va a `reports/tempo-AAAA-MM-<cliente>.<formato>`.
- `tempo list --client NOMBRE` muestra solo las sesiones de ese cliente.
- `tempo --version`.
- Cliente "Sin cliente", que se crea al actualizar la base.
- Migraciones versionadas del esquema: la base se actualiza sola al abrirla y
  registra las migraciones aplicadas.

### Cambiado

- Las sesiones se registran a un cliente: `tempo start` y `tempo edit` piden un
  cliente en lugar de un proyecto. Al actualizar, cada sesión queda con el cliente
  de su proyecto, y las de proyectos sin cliente, con "Sin cliente".
- El reporte es siempre de un solo cliente: el cliente va en el encabezado y ya no
  hay columna de proyecto ni resumen por proyecto.
- `tempo list` muestra la columna Cliente en lugar de Proyecto.
- Los avisos de fin de sesión y de pausa larga nombran al cliente.
- `tempo client archive` archiva solo el cliente.
- Exportar un mes sobrescribe el archivo si ya existe, en `reports/` y con
  `--output`. Cada export queda registrado en la base.

### Deprecado

- `tempo report`: usar `tempo export`. Avisa y no hace nada.
- `tempo project add|list|edit|archive|unarchive`: las sesiones se registran a un
  cliente. Avisan y no hacen nada.
- `tempo list --project`: avisa y se ignora; usar `--client`.

### Eliminado

- El bloqueo de los meses exportados: las sesiones y los clientes se pueden editar
  aunque su mes se haya exportado.

## [0.1.0] - 2026-11-11

Versión inicial, no publicada.

Durante su desarrollo se quitó la columna `pauses.reminded` sin cambiar la versión
del esquema: una base creada antes de ese cambio la conserva. tempo no la usa y
tiene un valor por defecto, así que no afecta el funcionamiento.

[Sin publicar]: https://github.com/Gastonm123/tempo/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Gastonm123/tempo/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Gastonm123/tempo/releases/tag/v0.1.0
