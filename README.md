# tempo

Gestor de sesiones de trabajo para la terminal. Cronometra sesiones de duración fija asociadas a un cliente, avisa con una alarma de escritorio que suena hasta 5 minutos cuando se cumple el tiempo y exporta reportes mensuales de horas por cliente en CSV o Markdown.

Pensado para uso personal en Linux; las notificaciones están resueltas para WSL (toast de Windows). Solo depende de la biblioteca estándar de Python 3.12.

```
$ tempo start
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

$ tempo status
Cliente:           Acme SRL
Estado:            corriendo, vence a las 11:30
Restante:          1h12m
Trabajado:         18m
Trabajo realizado: Checkout con Mercado Pago
```

## Instalación

```
./install.sh
```

Empaqueta el código como un zipapp ejecutable en `~/.local/bin/tempo`. En WSL además registra la aplicación en Windows (`HKCU`, sin permisos de administrador) para que las notificaciones muestren el nombre y el ícono de tempo. `./uninstall.sh` revierte ambas cosas y deja intactos los datos.

Los datos viven en `~/.local/tempo/` (base SQLite, reportes guardados y archivos del proceso de aviso). `TEMPO_HOME` cambia esa ubicación. Al abrirse, la base aplica sola las migraciones pendientes.

## Uso

| Comando | |
|---|---|
| `tempo start` | Inicia una sesión; pregunta cliente, duración y trabajo de esta sesión |
| `tempo status` | Estado y tiempo restante de la sesión activa |
| `tempo pause` / `resume` | Pausa y reanuda; el tiempo pausado no cuenta |
| `tempo extend 30m` | Suma tiempo, incluso a una sesión vencida |
| `tempo stop` | Cierra la sesión con el trabajo realizado cargado al iniciarla |
| `tempo list` | Sesiones de los últimos 7 días; `--client` filtra por cliente |
| `tempo edit ID` / `delete ID` | Corrige o borra una sesión cerrada |
| `tempo export` | Exporta un mes de un cliente, incluido el mes en curso; pregunta lo que no se pasa con `--month`, `--client`, `--csv`/`--md` u `--output` |
| `tempo client …` | `add`, `list`, `edit`, `archive`, `unarchive` |
| `tempo config` | Muestra la configuración; `tempo config alarm on\|off` activa o desactiva la alarma de vencimiento |
| `tempo --version` | Versión instalada |

`tempo report` y `tempo project` están deprecados: avisan y no hacen nada. Los cambios de cada versión están en [CHANGELOG.md](CHANGELOG.md).

La referencia completa está en [docs/cli.md](docs/cli.md).

## Documentación

- [Índice de la documentación, desarrollo y tests](docs/README.md)
- [Contexto y decisiones de diseño](docs/context.md)
- [Arquitectura](docs/arquitectura.md)
- [Sesiones: ciclo de vida, pausas, edición y archivado](docs/sesiones.md)
- [Reportes y exportación](docs/reportes.md)
- [Notificaciones y proceso de aviso](docs/notificaciones.md)
- [Reglas y restricciones](docs/reglas.md)
- [Referencia de la CLI](docs/cli.md)
- APIs por capa: [dominio](docs/api/dominio.md), [persistencia y esquema](docs/api/persistencia.md), [infraestructura](docs/api/infraestructura.md)

## Desarrollo

```
python3 -m venv .venv && .venv/bin/pip install mypy coverage
python3 -W error::DeprecationWarning -m unittest
.venv/bin/mypy --strict tempo tests scripts
```

Después de cambiar el código hay que volver a correr `./install.sh`: el binario instalado es una copia empaquetada.
