import tempfile
import hashlib
import unittest
from pathlib import Path
from tests.test_auto import CARD
from vacancy_market.collection import add_reviewed
from vacancy_market.common import write_json
from vacancy_market.html_parser import extract_requirements

class TestReviewed(unittest.TestCase):
    def test_hash_and_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = CARD.encode()
            h = hashlib.sha256(data).hexdigest()
            key = "900000001"
            path = root / (key + ".html")
            path.write_bytes(data)
            write_json(root / (key+".json"), dict(vacancy_id=key, captured_at="2026-12-30T12:00:00+00:00",
                       source_sha256=h, url="https://hh.ru/vacancy/"+key))
            csv = root / "decisions.csv"
            csv.write_text("vacancy_id,decision,role,employer_group,reason,source_sha256\n"
                           f"{key},include,business,Сбер,проверка,{h}\n", encoding="utf-8")
            rows = {}
            add_reviewed(root, csv, {}, {key:dict(decision="exclude",reason="test")}, rows, [])
            self.assertFalse(rows)
            add_reviewed(root, csv, {}, {}, rows, [])
            self.assertEqual(rows[key]["role_source"], "manual")
            path.write_bytes(data + b"X")
            with self.assertRaises(ValueError):
                add_reviewed(root, csv, {}, {}, {}, [])

    def test_headers(self):
        for head in ("От кандидатов ожидаем", "Наши ожидания от кандидата"):
            self.assertEqual(extract_requirements(head+":\nЗнание SQL\nУсловия:\nОфис")[0],"Знание SQL")
