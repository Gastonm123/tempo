# Reglas del repo

## Después de cada commit

Cada commit se publica y se instala enseguida, en este orden:

1. `git push` de la rama actual.
2. Si el commit agrega una migración en `tempo/migrations/`, copiar antes la base:
   `cp ~/.local/tempo/tempo.db ~/.local/tempo/tempo.db.bak-AAAA-MM-DD`.
3. `./install.sh`: instala el zipapp en `~/.local/bin/tempo` y detiene el proceso
   de aviso que corre el código anterior.
4. Sincronizar el proceso de aviso: correr un comando que no escribe (`tempo config`
   o `tempo status`), que lanza el proceso nuevo y aplica las migraciones pendientes.
   Verificar con `cat ~/.local/tempo/notifier.pid` que cambió el PID.

