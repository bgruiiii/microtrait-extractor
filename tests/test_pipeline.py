import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from microtrait.catalog import SOURCE, import_catalog
from microtrait.documents import extract, prepare
from microtrait.files import read_json, write_json
from microtrait.records import COLUMNS, MEDIUM, check


def mock_rows(*_args):
    yield 2, dict(zip(SOURCE, ["Example alpha", "BATH 5%；接触角 20°", ""])), dict(zip(SOURCE, "AJK"))
    yield 3, dict(zip(SOURCE, ["Example", "", ""])), dict(zip(SOURCE, "AJK"))
    yield 4, dict(zip(SOURCE, ["Group sp1234", "", ""])), dict(zip(SOURCE, "AJK"))


def evidence(value, quote=None, source="main:text"):
    return dict(value=value, quote=quote or value, source=source)


def observation(ph="5"):
    return dict(type="zeta", fields={
        "物种原名": evidence("Example alpha"),
        "菌株号": evidence("ID-X"),
        "ζ值": evidence("-20 mV", f"pH {ph} reading -20 mV."),
        "测量pH": evidence(ph, f"pH {ph} reading -20 mV."),
        MEDIUM: evidence("Medium A"),
    })


class Pipeline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / "data"
        self.source = self.root / "study01"
        self.source.mkdir()
        (self.source / "main.txt").write_text(
            "Example alpha ID-X Medium A\npH 5 reading -20 mV.\npH 8 reading -20 mV.\n"
            "Example beta\nGroup sp1234\nMean 95%.\n", encoding="utf-8")
        (self.source / "si.txt").write_text("Supplement only.", encoding="utf-8")
        self.file = self.root / "fixture.txt"
        self.file.write_text("input bytes for tests", encoding="utf-8")
        self.catalog = self.load_catalog()
        self.snapshot = self.data / "catalogs" / self.catalog["source_sha256"]
        self.run = prepare(self.source, self.data)

    def load_catalog(self):
        with patch("microtrait.catalog.read_rows", mock_rows):
            return import_catalog(self.file, self.data)

    def process(self, *rows, access="OA"):
        write_json(self.run / "response.json", {"records": list(rows)})
        return check(self.run, self.data, "test", access)["records"]

    def test_history_survives_repeat_and_is_never_sent(self):
        self.assertEqual(self.catalog, self.load_catalog())
        old = read_json(self.snapshot / "history.json")
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0]["raw"], "BATH 5%；接触角 20°")
        self.assertEqual(old[0]["cell"], "J2")
        self.assertNotIn("BATH 5%", (self.run / "prompt.txt").read_text(encoding="utf-8"))
        self.process(observation())
        self.assertEqual(old, read_json(self.snapshot / "history.json"))
        self.assertNotIn("BATH 5%", (self.run / "checked/literature.csv").read_text(encoding="utf-8"))

    def test_different_conditions_survive(self):
        result = self.process(observation("5"), observation("8"), observation("5"))
        self.assertEqual([r["status"] for r in result], ["清单内"] * 3)
        self.assertEqual(len({r["row"]["记录ID"] for r in result}), 3)
        self.assertEqual([r["row"]["测量pH"] for r in result], ["5", "8", "5"])
        self.assertEqual(len(set(COLUMNS)), 49)
        with (self.run / "checked/literature.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(len(row) == 49 for row in rows))

    def test_evidence_scope_and_sign(self):
        candidates = []
        for value, quote, source in [
            ("99%", "Mean 95%.", "main:text"),
            ("20 mV", "pH 5 reading -20 mV.", "main:text"),
            ("-20 mV", "pH 5 reading -20 mV.", "si1:text"),
            ("-20 mV", "", "main:text"),
        ]:
            row = observation()
            row["fields"]["ζ值"] = dict(value=value, quote=quote, source=source)
            candidates.append(row)
        self.assertEqual([r["status"] for r in self.process(*candidates)], ["待核"] * 4)

    def test_zeta_missing_key_conditions_is_invalid(self):
        for k in ("测量pH", MEDIUM):
            row = observation()
            del row["fields"][k]
            self.assertEqual(self.process(row)[0]["status"], "无效")

    def test_scope_and_review(self):
        candidates = []
        for label in ["Example beta", "Example", "Group sp1234"]:
            row = observation()
            row["fields"]["物种原名"] = evidence(label)
            candidates.append(row)
        result = self.process(*candidates)
        self.assertEqual([r["status"] for r in result], ["待核"] * 3)
        decision = dict(exclude=True, reviewer="reviewer", reference="Outside list")
        write_json(self.run / "decisions.json", {result[0]["row"]["记录ID"]: decision})
        self.assertEqual(self.process(*candidates)[0]["status"], "排除")

    def test_grade_and_external_decision_do_not_edit_response(self):
        first = self.process(observation())[0]
        self.assertEqual(first["row"]["记录等级"], "B")
        rid = first["row"]["记录ID"]
        manual = dict(reviewer="reviewer", reference="manual evidence", conditions_complete=True,
                      genome="EXAMPLE_ONLY")
        write_json(self.run / "decisions.json", {rid: manual})
        self.assertEqual(self.process(observation())[0]["row"]["记录等级"], "A")
        self.assertEqual(self.process(observation(), access="仅摘要")[0]["row"]["记录等级"], "C")
        self.assertNotIn("EXAMPLE_ONLY", (self.run / "response.json").read_text(encoding="utf-8"))

    def test_changed_document_creates_new_run_and_stale_decisions_blocked(self):
        old_id = self.process(observation())[0]["row"]["记录ID"]
        write_json(self.run / "decisions.json", {old_id: {"reviewer": "R", "reference": "E"}})
        with self.assertRaises(ValueError):
            self.process(observation("8"))
        self.assertFalse(read_json(self.run / "checked/status.json")["complete"])
        (self.source / "si.txt").write_text("Replacement.", encoding="utf-8")
        self.assertNotEqual(self.run, prepare(self.source, self.data))

    def test_contact_and_csh(self):
        fields = {"物种原名": evidence("Example alpha")}
        rows = self.process(
            {"type": "contact", "fields": {**fields, "水接触角及类型": evidence("20°")}},
            {"type": "csh", "fields": {**fields, "作者分类及阈值原文": evidence("Supplement only.", source="si1:text")}},
        )
        self.assertEqual(rows[0]["status"], "待核")
        self.assertEqual(rows[1]["row"]["记录等级"], "C")
        self.assertEqual(rows[1]["status"], "清单内")

    def test_pdf_docx_and_truncation(self):
        import pymupdf
        from docx import Document
        folder = self.root / "study02"
        folder.mkdir()
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((30, 30), "Example alpha")
            pdf.save(folder / "main.pdf")
        doc = Document()
        doc.add_paragraph("Example")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Table evidence"
        doc.save(folder / "si_1.docx")
        run = prepare(folder, self.data)
        blocks = read_json(run / "blocks.json")
        self.assertIn("Example alpha", blocks["main:p1"])
        self.assertEqual(blocks["si1:table2"], "Table evidence")
        client = Mock()
        choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content='{"records":[]}'))
        client.chat.completions.create.return_value = SimpleNamespace(choices=[choice])
        with self.assertRaises(ValueError):
            extract(folder, run, "stub", visual=True, client=client)
        self.assertFalse((run / "response.json").exists())
        self.assertTrue((run / "incomplete.json").exists())
        choice.finish_reason = "stop"
        extract(folder, run, "stub", client=client)
        self.assertEqual(check(run, self.data, "test")["records"], [])
        with self.assertRaises(ValueError):
            extract(folder, run, "stub", client=client)

    def test_malformed_input(self):
        write_json(self.run / "blocks.json", {"main:text": "fake"})
        with self.assertRaises(ValueError):
            self.process(observation())
        (self.source / "unknown.zip").write_bytes(b"ignored")
        with self.assertRaises(ValueError):
            prepare(self.source, self.data)

    def test_empty_text_does_not_call_provider(self):
        empty = self.root / "empty"
        empty.mkdir()
        (empty / "main.txt").write_text(" ", encoding="utf-8")
        run = prepare(empty, self.data)
        client = Mock()
        with self.assertRaises(ValueError):
            extract(empty, run, "stub", client=client)
        client.chat.completions.create.assert_not_called()
