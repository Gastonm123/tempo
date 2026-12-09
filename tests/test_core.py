import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path

from tempo.clock import FakeClock
from tempo.core import Tempo
from tempo.db import SqliteStore
from tempo.models import Client
from tempo.store_files import MemoryReportStore
from tempo.supervisor import FakeSupervisor

from tempo.result import (
    AlreadyPaused,
    ClientArchived,
    ClientNotArchived,
    ClientNotFound,
    DefaultClientMissing,
    EmptyDescription,
    Err,
    InvalidInterval,
    InvalidName,
    NotPaused,
    Ok,
    SessionAlreadyActive,
    SessionExpired,
    SessionIsActive,
)
from tests.helpers import HOUR, Rig, at, make_rig, ok


class SessionFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig: Rig = make_rig(at(11, 9, 10))
        self.client = ok(self.rig.tempo.add_client("Acme"))

    def advance(self, minutes: int) -> None:
        self.rig.clock.advance(timedelta(minutes=minutes))

    def test_start_and_status(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "  maquetar  "))
        self.advance(20)
        status = ok(self.rig.tempo.status())
        self.assertEqual(status.state.kind, "running")
        self.assertEqual(status.state.remaining_s, 40 * 60)
        self.assertEqual(status.session.description, "maquetar")

    def test_second_start_rejected(self) -> None:
        first = ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        again = self.rig.tempo.start(self.client.id, HOUR, "trabajo")
        self.assertEqual(again, Err(SessionAlreadyActive(first.session.id)))

    def test_pause_freezes_remaining(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        self.advance(20)
        ok(self.rig.tempo.pause())
        self.advance(90)
        status = ok(self.rig.tempo.status())
        self.assertEqual(status.state.kind, "paused")
        self.assertEqual(status.state.remaining_s, 40 * 60)
        self.assertEqual(self.rig.tempo.pause(), Err(AlreadyPaused(at(11, 9, 10, 20))))
        ok(self.rig.tempo.resume())
        self.assertEqual(ok(self.rig.tempo.status()).state.expires_at, at(11, 9, 12, 30))

    def test_resume_when_not_paused(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        self.assertEqual(self.rig.tempo.resume(), Err(NotPaused()))

    def test_cannot_pause_expired(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        self.advance(70)
        self.assertEqual(self.rig.tempo.pause(), Err(SessionExpired(at(11, 9, 11))))

    def test_stop_after_expiry_ends_at_expiry(self) -> None:
        # Vence 11:00; stop a las 11:40 -> fin 11:00 y 1h trabajada.
        ok(self.rig.tempo.start(self.client.id, HOUR, "objetivo"))
        self.advance(100)
        session = ok(self.rig.tempo.stop("hecho"))
        self.assertEqual(session.end_at, at(11, 9, 11))
        self.assertEqual(session.description, "hecho")
        self.assertEqual(self.rig.tempo.worked_s(session), HOUR)

    def test_stop_while_paused_closes_pause(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        self.advance(20)
        ok(self.rig.tempo.pause())
        self.advance(15)
        session = ok(self.rig.tempo.stop(None))
        self.assertEqual(session.end_at, at(11, 9, 10, 35))
        self.assertEqual(self.rig.tempo.worked_s(session), 20 * 60)
        self.assertEqual(self.rig.tempo.paused_s(session), 15 * 60)

    def test_extend_after_expiry_gap_does_not_count(self) -> None:
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        self.advance(100)  # 11:40, vencida a las 11:00
        status = ok(self.rig.tempo.extend(30 * 60))
        self.assertEqual(status.state.kind, "running")
        self.assertEqual(status.state.expires_at, at(11, 9, 12, 10))
        self.advance(30)
        session = ok(self.rig.tempo.stop(None))
        self.assertEqual(session.end_at, at(11, 9, 12, 10))
        self.assertEqual(self.rig.tempo.worked_s(session), HOUR + 30 * 60)
        self.assertEqual(self.rig.tempo.paused_s(session), 40 * 60)

    def test_description_required(self) -> None:
        self.assertEqual(self.rig.tempo.start(self.client.id, HOUR, "  "),
                         Err(EmptyDescription()))
        ok(self.rig.tempo.start(self.client.id, HOUR, "maquetar"))
        self.assertEqual(self.rig.tempo.stop(" "), Err(EmptyDescription()))

    def test_start_requires_an_active_client(self) -> None:
        self.assertEqual(self.rig.tempo.start(999, HOUR, "trabajo"), Err(ClientNotFound("999")))
        ok(self.rig.tempo.archive_client(self.client.id))
        self.assertEqual(
            self.rig.tempo.start(self.client.id, HOUR, "trabajo"), Err(ClientArchived("Acme"))
        )

    def test_every_write_syncs_supervisor(self) -> None:
        before = self.rig.supervisor.calls
        ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        ok(self.rig.tempo.pause())
        ok(self.rig.tempo.resume())
        ok(self.rig.tempo.extend(60))
        ok(self.rig.tempo.stop(None))
        self.assertEqual(self.rig.supervisor.calls - before, 5)
        # Las lecturas no sincronizan.
        self.rig.tempo.status()
        self.rig.tempo.list_clients()
        self.assertEqual(self.rig.supervisor.calls - before, 5)


class EditDeleteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig = make_rig(at(10, 15, 10))
        self.client = ok(self.rig.tempo.add_client("Acme"))
        ok(self.rig.tempo.start(self.client.id, 2 * HOUR, "orig"))
        self.rig.clock.advance(timedelta(minutes=30))
        ok(self.rig.tempo.pause())
        self.rig.clock.advance(timedelta(minutes=30))
        ok(self.rig.tempo.resume())
        self.rig.clock.advance(timedelta(minutes=30))
        self.session = ok(self.rig.tempo.stop(None))  # 10:00-11:30, pausa 10:30-11:00
        self.rig.clock.set(at(11, 9, 10))

    def edit(self, **changes: object) -> object:
        fields: dict[str, object] = dict(
            client_id=self.client.id,
            description="nueva",
            start_at=self.session.start_at,
            end_at=self.session.end_at,
        )
        fields.update(changes)
        return self.rig.tempo.edit_session(self.session.id, **fields)  # type: ignore[arg-type]

    def test_edit_clips_pauses(self) -> None:
        edited = ok(self.rig.tempo.edit_session(
            self.session.id, client_id=self.client.id, description="nueva",
            start_at=at(10, 15, 10, 45), end_at=at(10, 15, 11, 30),
        ))
        self.assertEqual(edited.description, "nueva")
        self.assertEqual(self.rig.tempo.paused_s(edited), 15 * 60)
        self.assertEqual(self.rig.tempo.worked_s(edited), 30 * 60)

    def test_invalid_interval(self) -> None:
        result = self.edit(end_at=at(10, 15, 9))
        self.assertEqual(result, Err(InvalidInterval(self.session.start_at, at(10, 15, 9))))

    def test_exported_month_stays_editable(self) -> None:
        self.rig.store.add_export("2026-10", self.client.id, at(11, 1, 9))
        other = ok(self.rig.tempo.add_client("Otro"))
        edited = ok(self.rig.tempo.edit_session(
            self.session.id, client_id=other.id, description="nueva",
            start_at=self.session.start_at, end_at=at(10, 15, 11, 30)))
        self.assertEqual(edited.client_name, "Otro")
        ok(self.rig.tempo.delete_session(self.session.id))

    def test_edit_requires_existing_client(self) -> None:
        self.assertEqual(self.edit(client_id=999), Err(ClientNotFound("999")))

    def test_open_session_cannot_be_edited(self) -> None:
        active = ok(self.rig.tempo.start(self.client.id, HOUR, "trabajo"))
        result = self.rig.tempo.edit_session(
            active.session.id, client_id=self.client.id, description="",
            start_at=at(11, 9, 10), end_at=at(11, 9, 11),
        )
        self.assertEqual(result, Err(SessionIsActive(active.session.id)))

    def test_edit_requires_description(self) -> None:
        self.assertEqual(self.edit(description=" "), Err(EmptyDescription()))

    def test_delete(self) -> None:
        ok(self.rig.tempo.delete_session(self.session.id))
        self.assertEqual(self.rig.tempo.list_sessions(at(1, 1, 0)), [])


class ClientsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig = make_rig()
        self.tempo = self.rig.tempo
        self.acme = ok(self.tempo.add_client("Acme"))

    def test_empty_names_rejected(self) -> None:
        self.assertEqual(self.tempo.add_client("  "), Err(InvalidName("  ")))

    def test_archive_and_unarchive(self) -> None:
        ok(self.tempo.archive_client(self.acme.id))
        self.assertEqual([c.name for c in self.tempo.list_clients()], ["Sin cliente"])
        self.assertEqual(self.tempo.archive_client(self.acme.id), Err(ClientArchived("Acme")))
        ok(self.tempo.unarchive_client(self.acme.id))
        self.assertEqual(self.tempo.unarchive_client(self.acme.id), Err(ClientNotArchived("Acme")))

    def test_edit_keeps_sessions_even_after_export(self) -> None:
        ok(self.tempo.start(self.acme.id, HOUR, "trabajo"))
        self.rig.store.add_export("2026-11", self.acme.id, at(11, 9, 12))
        ok(self.tempo.edit_client(self.acme.id, "Acme SRL"))
        self.assertEqual(ok(self.tempo.status()).session.client_name, "Acme SRL")

    def test_default_client(self) -> None:
        self.assertEqual(self.tempo.default_client(), Ok(None))
        self.assertEqual(self.tempo.set_default_client("Otro"), Err(ClientNotFound("Otro")))
        ok(self.tempo.set_default_client(" Acme "))
        ok(self.tempo.edit_client(self.acme.id, "Acme SRL"))
        self.assertEqual(ok(self.tempo.default_client()),
                         Client(self.acme.id, "Acme SRL", archived=False))
        ok(self.tempo.archive_client(self.acme.id))
        self.assertEqual(self.tempo.set_default_client("Acme SRL"),
                         Err(ClientArchived("Acme SRL")))
        self.assertEqual(ok(self.tempo.default_client()),
                         Client(self.acme.id, "Acme SRL", archived=True))
        self.rig.store._conn.execute("DELETE FROM clients WHERE id = ?", (self.acme.id,))
        self.assertEqual(self.tempo.default_client(), Err(DefaultClientMissing(self.acme.id)))

    def test_default_work(self) -> None:
        self.assertEqual(self.tempo.set_default_work("  "), Err(EmptyDescription()))
        self.assertEqual(self.tempo.set_default_work(" api "), Ok("api"))
        self.assertEqual(self.tempo.settings().work, "api")


class ConcurrencyTest(unittest.TestCase):
    """La validacion corre dentro de BEGIN IMMEDIATE: otro escritor no puede
    cambiar el estado entre la validacion y la escritura."""

    def test_pause_waits_for_concurrent_writer_and_revalidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tempo.db"
            other = SqliteStore(path)
            client = ok(other.add_client("Acme"))
            session = ok(other.add_session(client.id, "", at(11, 9, 10), HOUR))
            results: list[object] = []

            def pause_from_another_connection() -> None:
                store = SqliteStore(path)  # sqlite3: una conexion por hilo
                tempo = Tempo(store, FakeClock(at(11, 9, 10, 30)), FakeSupervisor(),
                              saved_reports=MemoryReportStore(), loose_reports=MemoryReportStore())
                results.append(tempo.pause())
                store.close()

            with other.transaction():  # el otro escritor toma el lock y pausa
                other.open_pause(session.id, at(11, 9, 10, 20))
                worker = threading.Thread(target=pause_from_another_connection)
                worker.start()
                time.sleep(0.3)  # el hilo queda esperando el lock en BEGIN IMMEDIATE
            worker.join(timeout=5)
            other.close()
            self.assertEqual(results, [Err(AlreadyPaused(at(11, 9, 10, 20)))])


if __name__ == "__main__":
    unittest.main()
