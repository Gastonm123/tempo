import contextlib
import io
import unittest
from datetime import timedelta
from pathlib import Path

from tempo.cli import Deps, main
from tempo.models import Client
from tempo.terminal import DummyTerminal
from tests.helpers import HOUR, Rig, at, make_rig, ok


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig: Rig = make_rig(at(11, 9, 10))

    def run_cli(self, *argv: str, answers: tuple[str, ...] = ()) -> tuple[int, DummyTerminal]:
        term = DummyTerminal(answers)
        code = main(list(argv), Deps(term, self.rig.tempo, list_days=7, report_days=30))
        self.assertEqual(term.unused_answers, [], "sobraron respuestas guionadas")
        return code, term

    def closed_session(self, client_name: str, start: int = 9, end: int = 11) -> None:
        client = ok(self.rig.tempo.find_client(client_name))
        self.rig.clock.set(at(10, 5, start))
        ok(self.rig.tempo.start(client.id, 4 * HOUR, "trabajo"))
        self.rig.clock.set(at(10, 5, end))
        ok(self.rig.tempo.stop(None))
        self.rig.clock.set(at(11, 9, 10))

    def set_defaults(self, client: str = "Acme", work: str = "api") -> Client:
        acme = ok(self.rig.tempo.add_client(client))
        ok(self.rig.tempo.set_default_client(client))
        ok(self.rig.tempo.set_default_work(work))
        return acme

    def test_start_shows_preview_and_waits_for_y(self) -> None:
        self.set_defaults()
        code, term = self.run_cli("start", "1h30m", answers=("si", "Y"))
        self.assertEqual(code, 0)
        self.assertEqual(term.lines, ["Se va a iniciar esta sesion:",
                                      "  Cliente:           Acme",
                                      "  Duracion:          1h30m",
                                      "  Vence:             11:30",
                                      "  Trabajo realizado: api",
                                      "¿Iniciar?> si",
                                      "  Responde y o n.",
                                      "¿Iniciar?> Y",
                                      "Sesion iniciada, vence a las 11:30."])
        self.assertEqual(ok(self.rig.tempo.status()).session.description, "api")

    def test_start_cancel_explains_how_to_change_defaults(self) -> None:
        self.set_defaults()
        code, term = self.run_cli("start", "1h", answers=("N",))
        self.assertEqual(code, 1)
        self.assertEqual(term.lines[-3:], ["Cancelado. Para cambiar los valores por defecto:",
                                           '  tempo config client "<nombre>"',
                                           '  tempo config work "<trabajo>"'])
        self.assertEqual(self.run_cli("status")[0], 1)

    def test_start_asks_and_saves_missing_defaults(self) -> None:
        code, term = self.run_cli(
            "start", "1h", answers=("nada", "2", "Sin cliente", "Acme", " ", "Maquetar", "y"))
        self.assertEqual(code, 0)
        self.assertIn("No hay un cliente por defecto configurado; elige uno.\n"
                      "Elige un cliente:\n  1) Sin cliente\n  2) Crear cliente\n", term.output)
        self.assertIn("  Opcion invalida.", term.lines)
        self.assertIn("  Ya existe un cliente llamado 'Sin cliente'.", term.lines)
        self.assertIn("No hay un trabajo por defecto configurado; escribe uno.", term.lines)
        self.assertIn("  El trabajo realizado no puede estar vacio.", term.lines)
        settings = self.rig.tempo.settings()
        self.assertEqual((ok(self.rig.tempo.find_client("Acme")).id, settings.work),
                         (settings.client_id, "Maquetar"))
        self.assertEqual(ok(self.rig.tempo.status()).session.client_name, "Acme")

    def test_start_offers_to_unarchive(self) -> None:
        acme = ok(self.rig.tempo.add_client("Acme"))
        ok(self.rig.tempo.archive_client(acme.id))
        ok(self.rig.tempo.set_default_work("api"))
        code, _ = self.run_cli("start", "1h", answers=("Acme", "s", "y"))
        self.assertEqual(code, 0)
        self.assertEqual(ok(self.rig.tempo.status()).session.client_id, acme.id)

    def test_start_fails_before_asking(self) -> None:
        acme = self.set_defaults()
        change = 'Cambialo con `tempo config client "<nombre>"`.'
        self.assertEqual(self.run_cli("start", "1h30x")[1].errors,
                         ["Duracion invalida: '1h30x'."])
        ok(self.rig.tempo.archive_client(acme.id))
        self.assertEqual(self.run_cli("start", "1h")[1].errors,
                         [f"El cliente 'Acme' esta archivado. {change}"])
        self.rig.store._conn.execute("DELETE FROM clients WHERE id = ?", (acme.id,))
        self.assertEqual(self.run_cli("start", "1h")[1].errors,
                         [f"El cliente por defecto (#{acme.id}) esta borrado. {change}"])

    def test_stop_keeps_description(self) -> None:
        client = ok(self.rig.tempo.add_client("Acme"))
        ok(self.rig.tempo.start(client.id, HOUR, "objetivo"))
        self.rig.clock.advance(timedelta(minutes=30))
        code, term = self.run_cli("stop")
        self.assertEqual(code, 0)
        self.assertEqual(term.lines,
                         ["Sesion cerrada: 2026-11-09 10:00 -> 2026-11-09 10:30, trabajado 30m."])
        self.assertEqual(self.rig.tempo.list_sessions(at(11, 1, 0))[0].description, "objetivo")

    def test_every_command_ensures_notifier(self) -> None:
        # Tambien las lecturas: un proceso de aviso caido se relanza con `status`.
        before = self.rig.supervisor.calls
        self.run_cli("status")
        self.run_cli("list")
        self.assertEqual(self.rig.supervisor.calls - before, 2)

    def test_errors_are_messages_with_exit_1(self) -> None:
        code, term = self.run_cli("pause")
        self.assertEqual((code, term.errors), (1, ["No hay ninguna sesion activa."]))

    def test_list_filters_by_client_and_ignores_project(self) -> None:
        ok(self.rig.tempo.add_client("Acme"))
        self.closed_session("Acme", 9, 10)
        self.closed_session("Sin cliente", 11, 12)
        code, term = self.run_cli("list", "--days", "60", "--client", "Acme", "--project", "web")
        self.assertEqual(code, 0)
        self.assertEqual(term.errors, ["--project esta deprecado y se ignora: las sesiones se"
                                       " registran a un cliente. Usa --client."])
        self.assertEqual(term.lines[0].split()[:2], ["Id", "Cliente"])
        self.assertEqual([line.split()[1] for line in term.lines[2:]], ["Acme"])

    def test_client_archive_and_edit(self) -> None:
        ok(self.rig.tempo.add_client("Acme"))
        self.closed_session("Acme")
        self.rig.store.add_export("2026-10", ok(self.rig.tempo.find_client("Acme")).id,
                                  at(11, 1, 9))
        code, _ = self.run_cli("client", "edit", "Acme", answers=("Acme SRL",))
        self.assertEqual(code, 0)
        code, term = self.run_cli("client", "archive", "Acme SRL")
        self.assertEqual((code, term.lines), (0, ["Cliente 'Acme SRL' archivado."]))

    def test_edit_keeps_client_by_default(self) -> None:
        client = ok(self.rig.tempo.add_client("Acme"))
        ok(self.rig.tempo.start(client.id, HOUR, "x"))
        self.rig.clock.advance(timedelta(minutes=40))
        session = ok(self.rig.tempo.stop(None))
        self.rig.store.add_export("2026-11", client.id, at(11, 9, 12))  # no bloquea nada
        code, term = self.run_cli("edit", str(session.id),
                                  answers=("1", "corregido", "", "2026-11-09 10:50"))
        self.assertEqual(code, 0)
        self.assertEqual(term.lines[0].split(), ["Id", "Cliente", "Inicio", "Fin", "Trabajado",
                                                 "Trabajo", "realizado"])
        self.assertIn("  1) Mantener Acme", term.lines)
        edited = ok(self.rig.tempo.get_session(session.id))
        self.assertEqual((edited.client_name, edited.description, edited.end_at),
                         ("Acme", "corregido", at(11, 9, 10, 50)))

    def test_edit_validates_each_answer(self) -> None:
        client = ok(self.rig.tempo.add_client("Acme"))
        ok(self.rig.tempo.start(client.id, HOUR, "x"))
        session = ok(self.rig.tempo.stop(None))
        code, term = self.run_cli("edit", str(session.id), answers=(
            "1", "", "ayer", "2026-11-09 09:00", "2026-11-09 08:00", "2026-11-09 09:30"))
        self.assertEqual(code, 0)
        self.assertIn("  Fecha invalida. Usa AAAA-MM-DD HH:MM.", term.lines)
        self.assertIn("  El fin tiene que ser posterior al inicio.", term.lines)
        edited = ok(self.rig.tempo.get_session(session.id))
        self.assertEqual((edited.start_at, edited.end_at), (at(11, 9, 9), at(11, 9, 9, 30)))

    def test_export_with_flags(self) -> None:
        ok(self.rig.tempo.add_client("Acme SA"))
        self.closed_session("Acme SA")
        code, term = self.run_cli("export", "--month", "10", "--client", "Acme SA", "--md")
        self.assertEqual((code, term.lines),
                         (0, ["Reporte guardado en /reports/tempo-2026-10-acme-sa.md."]))
        code, term = self.run_cli("export", "--month", "10", "--client", "Acme SA",
                                  "--output", "horas.csv")
        self.assertEqual((code, term.lines), (0, ["Reporte guardado en /cwd/horas.csv."]))
        self.assertIn(Path("/cwd/horas.csv"), self.rig.loose.files)

    def test_export_asks_what_is_missing(self) -> None:
        acme = ok(self.rig.tempo.add_client("Acme"))
        self.closed_session("Acme")
        ok(self.rig.tempo.archive_client(acme.id))  # los archivados tambien se ofrecen
        code, term = self.run_cli("export", answers=("oct", "", "1", "1"))
        self.assertEqual(code, 0)
        self.assertIn("  Mes invalido: 'oct'. Usa el numero de mes (10) o AAAA-MM.", term.lines)
        self.assertIn("Elige un cliente:\n  1) Acme\n  2) Sin cliente\n", term.output)
        self.assertIn("Elige un formato:\n  1) CSV\n  2) Markdown\n", term.output)
        self.assertEqual(term.lines[-1], "Reporte guardado en /reports/tempo-2026-10-acme.csv.")

    def test_export_checks_client_month_before_asking_format(self) -> None:
        code, term = self.run_cli("export", "--month", "10", "--client", "Sin cliente")
        self.assertEqual((code, term.errors),
                         (1, ["El mes 2026-10 no tiene sesiones. No se creo ningun archivo."]))

    def test_export_output_must_match_format(self) -> None:
        for argv, error in ((["--output", "x.txt"], "La salida 'x.txt' tiene que terminar en"
                                                     " .csv o .md."),
                            (["--output", "x.md", "--csv"], "La salida 'x.md' no coincide con"
                                                             " el formato pedido (--csv).")):
            with self.subTest(argv=argv):
                code, term = self.run_cli("export", *argv)
                self.assertEqual((code, term.errors), (1, [error]))

    def test_deprecated_commands_warn_and_do_nothing(self) -> None:
        for argv in (["report"], ["report", "--month", "10", "--csv"], ["project", "list"],
                     ["project", "add", "web"]):
            with self.subTest(argv=argv):
                code, term = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn("esta deprecado y no hace nada", term.errors[0])
                self.assertEqual(term.lines, [])

    def test_config_alarm(self) -> None:
        self.assertEqual(self.run_cli("config")[1].lines,
                         ["alarm: on", "client: (sin definir)", "work: (sin definir)"])
        calls = self.rig.supervisor.calls
        code, term = self.run_cli("config", "alarm", "off")
        self.assertEqual(code, 0)
        self.assertEqual(term.lines, ["alarm: off"])
        self.assertEqual(self.rig.supervisor.calls, calls + 2)  # al iniciar y al escribir
        self.assertFalse(self.rig.tempo.settings().alarm)
        self.assertEqual(self.run_cli("config", "alarm")[1].lines, ["alarm: off"])
        self.run_cli("config", "alarm", "on")
        self.assertTrue(self.rig.tempo.settings().alarm)

    def test_config_client_and_work(self) -> None:
        acme = ok(self.rig.tempo.add_client("Mi cliente"))
        self.assertEqual(self.run_cli("config", "client", "Mi cliente")[1].lines,
                         ["client: Mi cliente"])
        self.assertEqual(self.run_cli("config", "work", "Trabajando en la api")[1].lines,
                         ["work: Trabajando en la api"])
        ok(self.rig.tempo.archive_client(acme.id))
        self.assertEqual(self.run_cli("config")[1].lines,
                         ["alarm: on", "client: Mi cliente (archivado)",
                          "work: Trabajando en la api"])
        for argv, error in ((("client", "Otro"), "No existe el cliente 'Otro'."),
                            (("client", " "), "El nombre no puede estar vacio."),
                            (("work", ""), "El trabajo realizado no puede estar vacio.")):
            with self.subTest(argv=argv):
                code, term = self.run_cli("config", *argv)
                self.assertEqual((code, term.errors), (1, [error]))

    def test_version(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as exit_:
            self.run_cli("--version")
        self.assertEqual((exit_.exception.code, stdout.getvalue()), (0, "tempo 0.2.0\n"))

    def test_argument_errors_in_spanish_with_own_usage(self) -> None:
        for argv, expected in ((["foo"], "tempo: error: argumento COMANDO: opcion invalida: 'foo'"),
                               (["export", "--csv", "--md"], "tempo export: error: argumento"
                                                             " --md: no se combina con --csv"),
                               (["list", "--nada"], "tempo list: error: argumentos desconocidos:"
                                                    " --nada"),
                               (["edit"], "tempo edit: error: faltan los argumentos: ID"),
                               (["start"], "tempo start: error: faltan los argumentos:"
                                           " DURACION"),
                               (["config", "client", "Mi", "cliente"],
                                "tempo config client: error: argumentos desconocidos: cliente")):
            stderr = io.StringIO()
            with self.subTest(argv=argv), contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit):
                    self.run_cli(*argv)
                self.assertIn(expected, stderr.getvalue())
                self.assertNotIn("notifier", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
