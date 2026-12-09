import unittest
from datetime import timedelta

from tempo.db import SqliteStore
from tempo.models import Settings
from tempo.result import ClientNameTaken, Err
from tests.helpers import HOUR, at, ok


class SchemaRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SqliteStore(":memory:")
        self.client = ok(self.store.add_client("Acme"))

    def test_unique_client_names(self) -> None:
        self.assertEqual(self.store.add_client("Acme"), Err(ClientNameTaken("Acme")))

    def test_deleting_a_session_deletes_its_pauses(self) -> None:
        session = ok(self.store.add_session(self.client.id, "x", at(11, 9, 10), HOUR))
        self.store.open_pause(session.id, at(11, 9, 10, 10))
        self.store.delete_session(session.id)
        count = self.store._conn.execute("SELECT COUNT(*) FROM pauses").fetchone()[0]
        self.assertEqual(count, 0)

    def test_transaction_rolls_back_on_crash(self) -> None:
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                ok(self.store.add_client("Fantasma"))
                raise RuntimeError("falla inesperada")
        self.assertIsNone(self.store.find_client("Fantasma"))

    def test_every_export_adds_a_row(self) -> None:
        self.store.add_export("2026-10", self.client.id, at(11, 1, 9))
        self.store.add_export("2026-10", self.client.id, at(11, 2, 9))
        rows = self.store._conn.execute("SELECT month, client_id FROM exports").fetchall()
        self.assertEqual([tuple(r) for r in rows],
                         [("2026-10", self.client.id), ("2026-10", self.client.id)])


    def test_settings_defaults_and_saved_values(self) -> None:
        self.assertEqual(self.store.settings(), Settings())
        self.store.set_alarm(False)
        self.store.set_default_client(self.client.id)
        self.store.set_default_work("api")
        self.store.set_alarm(True)
        self.assertEqual(self.store.settings(),
                         Settings(alarm=True, client_id=self.client.id, work="api"))


class RoundTripTest(unittest.TestCase):
    def test_dates_keep_the_instant(self) -> None:
        store = SqliteStore(":memory:")
        client = ok(store.add_client("Acme"))
        start = at(11, 9, 23, 30)
        session = ok(store.add_session(client.id, "x", start, HOUR))
        store.add_closed_pause(session.id, start + timedelta(minutes=5), start + timedelta(minutes=10))
        loaded = store.get_session(session.id)
        assert loaded is not None
        self.assertEqual(loaded.start_at, start)
        self.assertEqual((loaded.client_id, loaded.client_name), (client.id, "Acme"))
        [pause] = loaded.pauses
        self.assertEqual(
            (pause.start, pause.end),
            (start + timedelta(minutes=5), start + timedelta(minutes=10)),
        )
        self.assertIsInstance(pause.id, int)

    def test_sessions_between_client_and_limit(self) -> None:
        store = SqliteStore(":memory:")
        acme = ok(store.add_client("Acme"))
        other = ok(store.add_client("Otro"))
        for day, client in ((1, acme), (2, other), (3, acme), (4, acme)):
            s = ok(store.add_session(client.id, "", at(11, day, 10), HOUR))
            store.update_session(
                s.id, client_id=client.id, description="", start_at=s.start_at,
                duration_s=HOUR, end_at=at(11, day, 11),
            )
        everyone = store.sessions_between(at(11, 1, 0), at(11, 5, 0))
        self.assertEqual([s.start_at.day for s in everyone], [1, 2, 3, 4])
        last_two = store.sessions_between(at(11, 1, 0), at(11, 5, 0), acme.id, limit=2)
        self.assertEqual([s.start_at.astimezone(at(11, 1, 0).tzinfo).day for s in last_two], [3, 4])


if __name__ == "__main__":
    unittest.main()
