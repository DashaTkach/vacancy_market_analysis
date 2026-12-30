import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from vacancy_market import skill_audit, snapshot
from vacancy_market.collection import collect_offline
from vacancy_market.classification import employer_index
from vacancy_market.common import CONFIG, read_json


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixtures = Path(__file__).parent / "fixtures"
        self.rows = collect_offline(fixtures, employer_index(read_json(CONFIG)), {})[0]
        self.assertEqual(len(self.rows), 3)

    def test_decisions(self):
        review = snapshot.decisions()
        self.assertEqual(len(review), 49)
        self.assertEqual(sum(r["decision"] == "extended" for r in review.values()), 9)
        self.assertEqual(review["140265637"]["decision"], "exclude")
        self.assertEqual(review["140265707"]["decision"], "extended")

    def test_duplicate_description_and_id(self):
        first, second = self.rows[:2]
        for duplicate in (dict(second, description=" " + first["description"].upper()),
                          dict(first, description="Другие требования")):
            with self.assertRaisesRegex(ValueError, "Повтор"):
                snapshot.validate_unique([first, duplicate])

    def test_manual_section(self):
        key = "140265707"
        source = dict(self.rows[0], vacancy_id=key, url="https://hh.ru/vacancy/" + key,
                      description="О проекте. Тебе подойдет вакансия, если ты: SQL. Мы предлагаем: бонус")
        d = snapshot.decisions()[key]
        item = snapshot.reviewed_record(source, d)
        self.assertEqual(item["requirement_text"], "SQL.")
        self.assertEqual(item["requirement_source"], "manual_section")
        self.assertIsNone(snapshot.reviewed_record(source, dict(d, decision="exclude")))
        with self.assertRaises(ValueError):
            snapshot.reviewed_record(dict(source, description="SQL"), d)

    def test_changed_archive_preserves_output(self):
        archive = self.root / "source.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("vacancies.json", json.dumps({"vacancies": self.rows}))
            z.writestr("review_only.json", "[]")
        old = self.root / "audit"
        old.mkdir()
        (old / "audit.md").write_text("before")
        with self.assertRaisesRegex(ValueError, "Другой снимок"):
            skill_audit.run(archive, self.root)
        self.assertEqual((old / "audit.md").read_text(), "before")
        self.assertFalse((self.root / "audit_2").exists())

    def test_scope_and_nonreplacement(self):
        extra = self.rows[0]["vacancy_id"]
        self.rows[0]["manual_reason"] = "Расширенная выборка. Пример."
        folder = self.root / "sample"
        db = snapshot.export_sample(folder, self.rows, {extra})
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(dict(conn.execute("SELECT scope,count(*) FROM sample_scope GROUP BY scope")),
                             {"core": 2, "extended": 1})
        self.assertEqual((folder / "vacancies.md").read_text(encoding="utf-8").count("Группа отбора"), 1)
        with self.assertRaises(FileExistsError):
            snapshot.export_sample(folder, self.rows, {extra})


class TestAudit(unittest.TestCase):
    def test_differences(self):
        def row(k, n):
            return dict(n_with_skill=str(k), n_vacancies=str(n))
        self.assertEqual(skill_audit.difference(row(1, 3), row(1, 6)), 16.67)
        self.assertEqual(skill_audit.difference(row(1, 6), row(1, 3)), -16.67)
        self.assertEqual(skill_audit.difference(row(0, 0), row(1, 3)), "")

    def test_comparison_uses_skill_id(self):
        def table(k):
            return {("middle", "sql"): dict(level="middle", skill_id="sql", skill="SQL", category="hard",
                                            n_vacancies="10", n_with_skill=str(k), share_pct=str(10 * k))}
        with patch.object(skill_audit, "index", side_effect=[table(4), table(5), table(2), table(6)]):
            row, = skill_audit.compare(Path("a"), Path("b"))
        self.assertEqual(row["full_minus_core_pp"], 10)
        self.assertEqual(row["explicit_minus_full_pp"], -30)
        self.assertEqual(row["fallback_minus_full_pp"], 10)
