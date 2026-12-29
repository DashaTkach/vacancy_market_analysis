"""Проверка интерфейса на временной SQLite и синтетических карточках."""
import json
import tempfile
import threading
import unittest
from contextlib import ExitStack
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from vacancy_market import dashboard as ui
from vacancy_market.collection import main as collect
from vacancy_market.db_init import main as create
from vacancy_market.db_load import load


class DashboardTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.db = self.temp / "test.sqlite3"
        self.json = self.temp / "vacancies.json"
        stack.enter_context(patch.object(ui, "DB", self.db))
        stack.enter_context(patch.object(ui, "PILOT", self.json))

    def prepare(self):
        folder = Path(__file__).parent / "fixtures"
        self.assertEqual(collect(["--input-dir", str(folder), "--output-dir", str(self.temp)]), 0)

    def test_empty_sources(self):
        for source in ("pilot", "db"):
            self.assertEqual(ui.snapshot(source)["rows"], [])
        self.assertFalse(self.db.exists())
        create(["--db", str(self.db)])
        self.assertEqual(ui.snapshot("db")["rows"], [])

    def test_sources_equal_and_no_double_count(self):
        self.prepare()
        create(["--db", str(self.db)])
        load(self.json, self.db)
        original = self.db.read_bytes()
        as_map = lambda mode: {r["id"]:r for r in ui.snapshot(mode)["rows"]}
        items = as_map("db")
        self.assertEqual(items, as_map("pilot"))
        self.assertEqual(len(items), 3)
        self.assertEqual(items["900000001"]["skills"].count("sql"), 1)
        self.assertNotIn("description", items["900000001"])
        self.assertNotIn("source_file", items["900000001"])
        self.assertEqual(original, self.db.read_bytes())

    def test_duplicate_ids(self):
        self.prepare()
        obj = json.loads(self.json.read_text(encoding="utf-8"))
        obj["vacancies"][1] = obj["vacancies"][0]
        self.json.write_text(json.dumps(obj), encoding="utf-8")
        with self.assertRaises(ValueError):
            ui.snapshot("pilot")

    def test_http_and_reload(self):
        with ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, status=200, **headers):
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        client.request("GET", path, headers=headers)
                        result = client.getresponse()
                        self.assertEqual(result.status, status)
                        return result.read()
                    finally:
                        client.close()
                for path in ("/", "/index.html", "/dashboard.js", "/dashboard.css"):
                    self.assertTrue(get(path))
                self.assertEqual(json.loads(get("/api/stats?source=pilot"))["rows"], [])
                self.prepare()
                self.assertEqual(len(json.loads(get("/api/stats?source=pilot"))["rows"]), 3)
                get("/api/stats?source=unknown", 400)
                get("/data/output/vacancies.json", 404)
                get("/../config/sample.json", 404)
                get("/api/stats", 403, Host="unexpected.example")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
