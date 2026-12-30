"""Проверки источников, истории и локальной команды обновления без обращений к HH."""
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from vacancy_market import dashboard as ui, dashboard_jobs, market
from vacancy_market.common import read_json, write_json
from tests.test_market import baseline, item, apply, C, T2


class HistoryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        db = root / "live.sqlite"
        stack.enter_context(patch.multiple(market, DB=db, HISTORY=root / "market" / "history"))
        stack.enter_context(patch.multiple(ui, DB=db, PILOT=root / "pilot.json", JOB=dashboard_jobs.UpdateJob()))
        self.rows = baseline()
        self.rows["900000001"]["manual_reason"] = "Расширенная выборка. Пример."
        market.HISTORY.mkdir(parents=True)
        self.first = market.save(self.rows, {}, {}, "audit", None)

    def test_published_chain_and_scope(self):
        new, inactive, events = apply(self.rows, {C: item(C, T2)})
        later = market.save(new, inactive, events, "local", self.first)
        (market.HISTORY / "unused").mkdir()
        self.assertEqual(list(ui.runs()), [later.name, self.first.name])
        self.assertEqual(len(ui.snapshot("db")["rows"]), 3)
        rows = ui.snapshot(self.first.name)["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["scope"] for r in rows], ["extended", "core"])
        self.assertEqual(rows[0]["skills"].count("sql"), 1)
        self.assertEqual(ui.snapshot("db")["rows"], ui.snapshot(later.name)["rows"])
        with self.assertRaises(ValueError):
            ui.snapshot("../unused")

    def test_cycle_is_rejected(self):
        path = self.first / "run.json"
        write_json(path, dict(read_json(path), previous=self.first.name))
        with self.assertRaises(ValueError):
            ui.runs()

    def test_http_permissions_and_update(self):
        with ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"

            def call(path, status, method="GET", **headers):
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                    client.request(method, path, headers=headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, status)
                    return response.read()

            try:
                info = json.loads(call("/api/session", 200))
                self.assertEqual(info["runs"][0]["total"], 2)
                self.assertEqual(len(json.loads(call("/api/stats?source="+self.first.name, 200))["rows"]), 2)
                call("/api/stats?source=..%2F..", 400)
                call("/api/stats?source=db&source=pilot", 400)
                call("/api/session", 403, **{"Sec-Fetch-Site": "cross-site"})
                call("/api/online", 404)
                headers = {"Origin": origin, "X-Dashboard-Token": info["token"]}
                with patch.object(ui.JOB, "start", return_value=True) as start:
                    call("/api/online", 403, "POST", Origin=origin)
                    call("/api/online", 403, "POST", **dict(headers, Origin="https://other.invalid"))
                    call("/api/online?command=other", 400, "POST", **headers)
                    call("/api/init", 409, "POST", **headers)
                    start.assert_not_called()
                    call("/api/online", 202, "POST", **headers)
                    start.assert_called_once_with("online")
                    start.return_value = False
                    call("/api/online", 409, "POST", **headers)
            finally:
                server.shutdown()
                thread.join()

    def test_dashboard_does_not_change_storage(self):
        original = market.DB.read_bytes()
        ui.snapshot("db")
        ui.snapshot(self.first.name)
        self.assertEqual(original, market.DB.read_bytes())
        with closing(sqlite3.connect(market.DB)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")


class JobTests(unittest.TestCase):
    def test_command_is_fixed(self):
        with patch.object(dashboard_jobs.shutil, "which", return_value="uv"):
            cmd = dashboard_jobs.command("online")
            self.assertEqual(cmd, ["uv", "run", "--with", "playwright", "python", "-u",
                                   "scripts/update_market.py", "--online"])
        with self.assertRaises(ValueError):
            dashboard_jobs.command("anything")
        with patch.object(dashboard_jobs.shutil, "which", return_value=None):
            with self.assertRaises(OSError):
                dashboard_jobs.command("online")

    def test_serialization_and_failure(self):
        job = dashboard_jobs.UpdateJob()
        with patch.object(threading.Thread, "start"):
            self.assertTrue(job.start("init"))
            self.assertFalse(job.start("init"))
        with patch.object(dashboard_jobs.subprocess, "Popen") as process:
            child = process.return_value.__enter__.return_value
            child.stdout = ["Обновление остановлено. HTTP 403"]
            child.wait.return_value = 2
            job._run(["test"])
        self.assertEqual(job.status()["status"], "error")
        self.assertIn("403", job.status()["message"])
