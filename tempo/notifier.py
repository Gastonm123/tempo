"""Proceso de aviso: avisa cuando vence la sesion y cuando una pausa es larga.

`Notifier.tick()` hace un paso: manda los avisos que correspondan y dice
cuanto esperar hasta el proximo evento. `run()` repite ese paso esperando con
el reloj; el evento `wake` (lo activa SIGHUP) interrumpe la espera para
releer la base enseguida.

Reglas:
- El vencimiento se avisa solo si este proceso vio la sesion corriendo antes
  de vencer. Si arranca con la sesion ya vencida, no avisa algo viejo.
- El vencimiento suena como alarma hasta `alarm_duration`. Se corta antes si
  la sesion deja de estar vencida (extend, stop, borrado) o si se desactiva la
  alarma (`tempo config alarm off`). Con la alarma desactivada, el vencimiento
  se avisa con un aviso comun.
- Una pausa se avisa al llegar a cada umbral de `pause_reminders`. Lo avisado
  vive en memoria: un proceso que arranca con la pausa ya pasada de uno o mas
  umbrales manda un solo aviso por todos y sigue con el proximo.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from datetime import datetime, timedelta

from tempo import sessions as calc
from tempo.alerts import Alerter
from tempo.clock import Clock
from tempo.db import Store
from tempo.durations import format_duration
from tempo.models import Session
from tempo.result import AlertFailed, Err, Ok, Result


class Notifier:
    def __init__(
        self, store: Store, clock: Clock, alerter: Alerter,
        pause_reminders: Sequence[timedelta], alarm_duration: timedelta,
    ) -> None:
        self._store = store
        self._clock = clock
        self._alerter = alerter
        self._pause_reminders = sorted(pause_reminders)
        self._alarm_duration = alarm_duration
        # Vencimiento que vimos venir: (sesion, momento). Solo ese se avisa.
        self._armed: tuple[int, datetime] | None = None
        # Alarma sonando: (sesion, momento en que se corta).
        self._ringing: tuple[int, datetime] | None = None
        # Pausa abierta y cuantos umbrales de pause_reminders ya se avisaron.
        self._pause_alerts: tuple[int, int] | None = None

    def _seconds_until(self, moment: datetime) -> float:
        return max((moment - self._clock.now()).total_seconds(), 0.0)

    def _log_failure(self, result: Result[None, AlertFailed]) -> None:
        match result:
            case Ok():
                pass
            case Err(AlertFailed(reason)):
                # El proceso no tiene a quien mostrarle el error: queda en su log.
                print(f"tempo notifier: no se pudo avisar: {reason}", file=sys.stderr)

    def tick(self) -> float | None:
        """Manda los avisos pendientes. Devuelve los segundos a esperar (None = sin limite)."""
        session = self._store.active_session()
        alarm = self._store.settings().alarm
        now = self._clock.now()
        if session is None:
            self._armed = None
            self._pause_alerts = None
            self._stop_ringing_unless(None, now)
            return None
        state = calc.session_state(session.start_at, session.duration_s, session.pauses, now)
        ringing_ok = alarm and state.kind == "expired"
        self._stop_ringing_unless(session.id if ringing_ok else None, now)
        wait = self._step(session, state, now, alarm)
        if self._ringing is None:
            return wait
        until_silence = self._seconds_until(self._ringing[1])
        return until_silence if wait is None else min(wait, until_silence)

    def _stop_ringing_unless(self, expired_id: int | None, now: datetime) -> None:
        """Corta la alarma salvo que siga vencida su sesion y no haya llegado el corte.

        `expired_id` es None tambien cuando la alarma esta desactivada."""
        if self._ringing is None:
            return
        session_id, until = self._ringing
        if session_id != expired_id or now >= until:
            self._ringing = None
            self._log_failure(self._alerter.silence())

    def _step(self, session: Session, state: calc.SessionState, now: datetime,
              alarm: bool) -> float | None:
        """Avisos de la sesion activa, sin contar el corte de la alarma."""
        match state.kind:
            case "running":
                assert state.expires_at is not None
                self._armed = (session.id, state.expires_at)
                self._pause_alerts = None
                return self._seconds_until(state.expires_at)
            case "expired":
                if self._armed == (session.id, state.expires_at):
                    self._armed = None
                    title = "Sesión terminada"
                    body = (f"Se cumplió el tiempo de {session.client_name}"
                            f" ({format_duration(session.duration_s)}). Usá tempo extend"
                            " para seguir o tempo stop para cerrarla.")
                    if alarm:
                        self._ringing = (session.id, now + self._alarm_duration)
                        self._log_failure(self._alerter.alarm(title, body, self._alarm_duration))
                    else:
                        self._log_failure(self._alerter.send(title, body))
                return None
            case "paused":
                self._armed = None
                pause = next(p for p in session.pauses if p.end is None)
                sent = self._pause_alerts[1] if (
                    self._pause_alerts is not None and self._pause_alerts[0] == pause.id) else 0
                passed = sum(1 for after in self._pause_reminders if pause.start + after <= now)
                if passed > sent:
                    self._log_failure(self._alerter.send(
                        "Pausa larga",
                        f"La sesión de {session.client_name} lleva"
                        f" {format_duration(int((now - pause.start).total_seconds()))} pausada."
                        " Usá tempo resume para seguir."))
                self._pause_alerts = (pause.id, passed)
                if passed == len(self._pause_reminders):
                    return None
                return self._seconds_until(pause.start + self._pause_reminders[passed])

    def run(self, wake: threading.Event) -> None:
        while True:
            timeout = self.tick()
            self._clock.wait(wake, timeout)
            wake.clear()
