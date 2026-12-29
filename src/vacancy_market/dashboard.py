"""Локальный интерфейс. Только чтение SQLite и пилотного JSON."""
from __future__ import annotations

import argparse
import json
import sqlite3
import webbrowser
from collections import defaultdict
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .analysis import extract, load_dictionary
from .common import DB, OUT, ROOT, SKILLS, normalize, read_json, utc_now, validate_record
from .database import check_schema

PILOT = OUT / "pilot" / "vacancies.json"
WEB = ROOT / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
}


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
    elif source == "db":
        if not DB.is_file():
            return [], tags
        with closing(sqlite3.connect(DB.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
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
            "experience": row["experience"], "captured": row["captured_at"],
            "covered": key in covered, "section": bool(row["requirement_text"].strip()),
            "skills": sorted(strict[key]), "notes": notes[key],
        })
    return {"source": source, "updated": utc_now(), "rows": items,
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
                         "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_error(403)
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.send_error(403)
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            return self.send_body((WEB / name).read_bytes(), mime)
        if url.path != "/api/stats":
            return self.send_error(404)
        source = parse_qs(url.query, keep_blank_values=True).get("source", ["db"])
        if source not in (["pilot"], ["db"]):
            return self.send_error(400)
        try:
            data = snapshot(source[0])
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, AttributeError) as err:
            print("Ошибка чтения данных —", err)
            return self.send_error(500, "Check the data source")
        self.send_body(json.dumps(data, ensure_ascii=False).encode(), "application/json")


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
