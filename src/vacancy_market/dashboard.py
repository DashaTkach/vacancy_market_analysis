"""Локальный дашборд рынка аналитиков, сравнение срезов и обновление базы."""
from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import webbrowser
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .analysis import extract, load_dictionary
from .common import DB, OUT, ROOT, SKILLS, normalize, read_json, utc_now, validate_record
from .database import check_schema
from . import market
from .dashboard_jobs import UpdateJob
from .regions import region_of

TOKEN = secrets.token_urlsafe(32)
JOB = UpdateJob()

PILOT = OUT / "pilot" / "vacancies.json"
WEB = ROOT / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
}


def runs():
    """В выборку источников входят только опубликованные срезы."""
    folder = market.current_run() if DB == market.DB else None
    result = {}
    while folder:
        if folder.name in result or folder.is_symlink():
            raise ValueError("Нарушена история срезов")
        meta = read_json(folder / "run.json")
        if meta["name"] != folder.name:
            raise ValueError("Неправильный идентификатор среза")
        result[folder.name] = {k: meta[k] for k in ("name", "created_at", "mode", "total", "counts")}
        folder = market.check_run(meta["previous"]) if meta["previous"] else None
    return result


def read_rows(source):
    tags = defaultdict(list)
    if source == "pilot":
        if not PILOT.is_file():
            return [], tags
        doc = read_json(PILOT)
        rows = doc["vacancies"]
        if not isinstance(rows, list) or doc["metadata"]["n_included"] != len(rows):
            raise ValueError("Нарушена целостность пилотной выгрузки")
        for row in rows:
            validate_record(row)
            tags[row["vacancy_id"]] = list({normalize(tag): tag for tag in row["key_skills"]}.values())
    elif source == "db" or source in runs():
        path = DB if source == "db" else market.check_run(source) / "vacancies.sqlite"
        if not path.is_file() and source == "db":
            return [], tags
        with closing(market.read_db(path)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            check_schema(conn)
            rows = [dict(row) for row in conn.execute("SELECT * FROM vacancies ORDER BY vacancy_id")]
            for key, tag in conn.execute("SELECT vacancy_id,tag FROM vacancy_tags ORDER BY vacancy_id,tag_key"):
                tags[key].append(tag)
    else:
        raise ValueError("Неизвестный источник")
    if len({r["vacancy_id"] for r in rows}) != len(rows):
        raise ValueError("Повтор ID вакансии")
    return rows, tags


def snapshot(source):
    rows, tags = read_rows(source)
    payload = json.dumps([rows, {r["vacancy_id"]: tags.get(r["vacancy_id"], []) for r in rows}],
                         ensure_ascii=False)
    return dict(calculate(payload, market.digest(SKILLS)), source=source, updated=utc_now())


@lru_cache(maxsize=4)
def calculate(payload, dictionary_hash):
    rows, tags = json.loads(payload)
    dictionary = load_dictionary(SKILLS)
    # Те же источники и правила, что и у основного частотного профиля.
    strict, _, evidence, _, covered = extract(rows, tags, dictionary)
    notes = defaultdict(list)
    for hit in evidence:
        if hit["source"] in {"tag", "requirement"}:
            notes[hit["vacancy_id"]].append([hit["skill_id"], hit["source"], hit["snippet"]])
    items = []
    for row in rows:
        key = row["vacancy_id"]
        if not key.isascii() or not key.isdigit():
            raise ValueError("Некорректный ID")
        items.append({
            "id": key, "title": row["title"], "company": row["employer_group"],
            "role": row["role"], "level": row["level"], "source": row["level_source"],
            "scope": "extended" if (row.get("manual_reason") or "").startswith("Расширенная выборка.") else "core",
            "region": region_of(row.get("location")),
            "location": row.get("location") or "", "published": row.get("published_at") or "",
            "experience": row["experience"], "captured": row["captured_at"],
            "covered": key in covered, "section": bool(row["requirement_text"].strip()),
            "skills": sorted(strict[key]), "notes": notes[key],
        })
    return {"rows": items, "dictionary_hash": dictionary_hash,
            "dictionary": {s["id"]: [s["name"], s["category"]] for s in dictionary}}


class Handler(BaseHTTPRequestHandler):
    def send_body(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; form-action 'none'; base-uri 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def json_body(self, data, status=200):
        self.send_body(json.dumps(data, ensure_ascii=False).encode(), "application/json", status)

    def local(self):
        return (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                and self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"))

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if (not self.local() or self.headers.get("Origin") != origin
                or self.headers.get("X-Dashboard-Token") != TOKEN):
            return self.send_error(403)
        if self.path not in ("/api/init", "/api/online") or self.headers.get("Content-Length", "0") != "0":
            return self.send_error(400)
        try:
            action = self.path.split("/")[-1]
            if (action == "online") != bool(runs()):
                return self.json_body({"message": "Состояние базы изменилось. Перечитайте данные."}, 409)
            if not JOB.start(action):
                return self.json_body({"message": "Обновление уже выполняется."}, 409)
            self.json_body(JOB.status(), 202)
        except (OSError, KeyError, ValueError, TypeError, sqlite3.Error) as exc:
            print(exc)
            self.json_body({"message": "Не удалось запустить обновление. Проверьте терминал."}, 500)

    def do_GET(self):
        if not self.local():
            return self.send_error(403)
        url = urlsplit(self.path)
        try:
            if url.path in ASSETS:
                name, mime = ASSETS[url.path]
                return self.send_body((WEB / name).read_bytes(), mime)
            if url.path == "/api/session":
                return self.json_body({"runs": list(runs().values()), "token": TOKEN,
                                       "job": JOB.status(), "pilot": PILOT.is_file()})
            if url.path == "/api/job":
                return self.json_body(JOB.status())
            if url.path != "/api/stats":
                return self.send_error(404)
            source = parse_qs(url.query, keep_blank_values=True).get("source", ["db"])
            if len(source) != 1 or (source[0] not in ("pilot", "db") and source[0] not in runs()):
                return self.send_error(400)
            self.json_body(snapshot(source[0]))
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, AttributeError) as err:
            print("Ошибка чтения данных —", err)
            self.send_error(500, "Check the data source")


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", action="store_true", help="Начать с пилотного JSON")
    parser.add_argument("--open", action="store_true", help="Открыть в браузере")
    parser.add_argument("--port", type=int, default=8765, help="Порт сервера, 0 для автоматического выбора")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Номер порта должен быть от 0 до 65535")
    if not all((WEB / name).is_file() for name, _ in ASSETS.values()):
        parser.error("Проверьте наличие файлов в каталоге web")
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as err:
        parser.error(f"{err}. Попробуйте --port 0")
    with server:
        url = f"http://127.0.0.1:{server.server_port}/index.html"
        if args.pilot:
            url += "?source=pilot"
        print(url, flush=True)
        print("Для остановки нажмите Ctrl+C", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
