import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tempo.models import Client
from tempo.core import output_format, report_file_name
from tempo.report import (
    CsvRenderer,
    MarkdownRenderer,
    TerminalRenderer,
    month_bounds,
    parse_month,
    render_to_text,
    slug,
)
from tempo.result import (
    EmptyMonth,
    Err,
    FileExists,
    FormatMismatch,
    InvalidMonth,
    InvalidOutput,
    Ok,
    OpenSessionInMonth,
)
from tempo.store_files import DiskReportStore
from tests.helpers import HOUR, TZ, Rig, at, make_rig, ok


def closed(rig: Rig, client: Client, start: datetime, end: datetime, text: str = "trabajo") -> None:
    rig.clock.set(start)
    ok(rig.tempo.start(client.id, 24 * HOUR, text))
    rig.clock.set(end)
    ok(rig.tempo.stop(None))


class MonthTest(unittest.TestCase):
    def test_parse(self) -> None:
        today = at(11, 9, 10)
        self.assertEqual(parse_month("10", today), Ok("2026-10"))
        self.assertEqual(parse_month("2025-03", today), Ok("2025-03"))
        for text in ["13", "0", "2025-13", "oct", "2025/10"]:
            with self.subTest(text=text):
                self.assertEqual(parse_month(text, today), Err(InvalidMonth(text)))

    def test_bounds_cross_year(self) -> None:
        self.assertEqual(month_bounds("2026-12", TZ), (at(12, 1, 0), at(1, 1, 0, year=2027)))


class FileNameTest(unittest.TestCase):
    def test_default_name_uses_client_slug(self) -> None:
        self.assertEqual(slug("Acme S.A."), "acme-s-a")
        self.assertEqual(slug("Ñandú/Dev"), "nandu-dev")
        self.assertEqual(slug("¿?"), "cliente")
        self.assertEqual(report_file_name("2026-10", "Sin cliente", "md"),
                         "tempo-2026-10-sin-cliente.md")

    def test_output_extension_defines_the_format(self) -> None:
        self.assertEqual(output_format("x/horas.CSV", None), Ok("csv"))
        self.assertEqual(output_format("horas.md", "md"), Ok("md"))
        self.assertEqual(output_format("horas.md", "csv"), Err(FormatMismatch("horas.md", "csv")))
        for path in ("horas.txt", "horas"):
            with self.subTest(path=path):
                self.assertEqual(output_format(path, None), Err(InvalidOutput(path)))


class BuildAndRenderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig = make_rig()
        self.acme = ok(self.rig.tempo.add_client("Acme"))
        other = ok(self.rig.tempo.add_client("Otro"))
        # Cruza el fin de mes: pertenece completa a septiembre.
        closed(self.rig, self.acme, at(9, 30, 22), at(10, 1, 1), "fix | urgente")
        closed(self.rig, self.acme, at(10, 2, 9), at(10, 2, 11), "carrito")
        closed(self.rig, other, at(10, 3, 14), at(10, 3, 15, 30), "login")
        self.rig.clock.set(at(11, 9, 10))

    def test_only_the_clients_sessions_by_start_month(self) -> None:
        sept = ok(self.rig.tempo.month_report("2026-09", self.acme))
        octo = ok(self.rig.tempo.month_report("2026-10", self.acme))
        self.assertEqual([r.description for r in sept.rows], ["fix | urgente"])
        self.assertEqual(sept.worked_s, 3 * HOUR)
        self.assertEqual([r.description for r in octo.rows], ["carrito"])

    def test_terminal_groups_by_month(self) -> None:
        report = self.rig.tempo.report(at(9, 1, 0), at(11, 1, 0), self.acme)
        text = render_to_text(TerminalRenderer(), report)
        self.assertTrue(text.startswith("Cliente: Acme\n"))
        self.assertIn("── Septiembre 2026 ──", text)
        self.assertIn("── Octubre 2026 ──", text)
        self.assertIn("Total del mes: 2h", text)
        self.assertIn("Total: 5h", text)
        self.assertIn("2026-09-30 22:00  2026-10-01 01:00", text)

    def test_terminal_truncates_description_to_width(self) -> None:
        # Las otras columnas ocupan 67 caracteres: a la descripcion le quedan 10.
        report = self.rig.tempo.report(at(9, 1, 0), at(10, 1, 0), self.acme)
        lines = render_to_text(TerminalRenderer(width=77), report).splitlines()
        self.assertTrue(all(len(line) <= 77 for line in lines))
        self.assertIn("fix | u...", next(line for line in lines if "2026-09-30" in line))

    def test_csv(self) -> None:
        report = self.rig.tempo.report(at(9, 1, 0), at(10, 1, 0), self.acme)
        text = render_to_text(CsvRenderer(), report)
        self.assertEqual(text.split("\r\n"), [
            "\ufeffid,cliente,inicio,fin,horas_trabajadas,horas_pausa,descripcion",
            "1,Acme,2026-09-30 22:00,2026-10-01 01:00,3.00,0.00,fix | urgente",
            "",
        ])

    def test_markdown(self) -> None:
        report = ok(self.rig.tempo.month_report("2026-09", self.acme))
        text = render_to_text(MarkdownRenderer(), report)
        self.assertIn("# Reporte de horas — Septiembre 2026", text)
        self.assertIn("- **Cliente:** Acme", text)
        self.assertIn("- **Total del mes:** 3:00", text)
        self.assertNotIn("Proyecto", text)
        self.assertIn("fix \\| urgente", text)


class ExportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rig = make_rig()
        self.acme = ok(self.rig.tempo.add_client("Acme"))
        closed(self.rig, self.acme, at(10, 2, 9), at(10, 2, 11))
        self.rig.clock.set(at(11, 9, 10))

    def exports(self) -> list[tuple[str, int]]:
        rows = self.rig.store._conn.execute("SELECT month, client_id FROM exports ORDER BY id")
        return [(row["month"], row["client_id"]) for row in rows]

    def test_current_month_can_be_exported(self) -> None:
        closed(self.rig, self.acme, at(11, 9, 8), at(11, 9, 9))
        self.rig.clock.set(at(11, 9, 10))
        path = ok(self.rig.tempo.export_month("2026-11", self.acme.id, "csv", None))
        self.assertEqual(path, Path("/reports/tempo-2026-11-acme.csv"))

    def test_open_session_blocks_export(self) -> None:
        rig = make_rig(at(10, 31, 23))
        client = ok(rig.tempo.add_client("x"))
        active = ok(rig.tempo.start(client.id, 24 * HOUR, "trabajo"))
        rig.clock.set(at(11, 2, 10))
        self.assertEqual(rig.tempo.export_month("2026-10", client.id, "md", None),
                         Err(OpenSessionInMonth("2026-10", active.session.id)))

    def test_empty_month_writes_nothing(self) -> None:
        self.assertEqual(self.rig.tempo.export_month("2026-09", self.acme.id, "csv", None),
                         Err(EmptyMonth("2026-09")))
        other = ok(self.rig.tempo.add_client("Otro"))
        self.assertEqual(self.rig.tempo.export_month("2026-10", other.id, "csv", None),
                         Err(EmptyMonth("2026-10")))
        self.assertEqual((self.exports(), self.rig.saved.files), ([], {}))

    def test_default_destination_overwrites_and_records_every_export(self) -> None:
        path = ok(self.rig.tempo.export_month("2026-10", self.acme.id, "csv", None))
        self.assertEqual(path, Path("/reports/tempo-2026-10-acme.csv"))
        self.assertEqual(ok(self.rig.tempo.export_month("2026-10", self.acme.id, "csv", None)),
                         path)
        self.assertEqual(self.exports(), [("2026-10", self.acme.id)] * 2)

    def test_output_overwrites(self) -> None:
        self.rig.loose.files[Path("/cwd/horas.md")] = "viejo"
        path = ok(self.rig.tempo.export_month("2026-10", self.acme.id, "md", "horas.md"))
        self.assertEqual(path, Path("/cwd/horas.md"))
        self.assertIn("Reporte de horas", self.rig.loose.files[path])


class DiskReportStoreTest(unittest.TestCase):
    def test_overwrite_rules_and_absolute_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = DiskReportStore(Path(tmp) / "reports")
            path = ok(store.save("a.csv", "1", overwrite=False))
            self.assertEqual(path.read_text(encoding="utf-8"), "1")
            self.assertEqual(store.save("a.csv", "2", overwrite=False), Err(FileExists(path)))
            self.assertEqual(path.read_text(encoding="utf-8"), "1")
            ok(store.save("a.csv", "3", overwrite=True))
            self.assertEqual(path.read_text(encoding="utf-8"), "3")
            elsewhere = Path(tmp) / "otra" / "b.md"
            self.assertEqual(ok(store.save(str(elsewhere), "x", overwrite=False)), elsewhere)


if __name__ == "__main__":
    unittest.main()
