"""Проверка JSON и загрузка полного снимка корпуса в созданную БД."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from vacancy_market.common import CORPUS, DB, normalize, utc_now, validate_record
from vacancy_market.database import connect, check_schema, FIELDS


def load(path: Path, db_path: Path, replace: bool = False) -> int:
    raw = path.read_bytes()
    corpus = json.loads(raw.decode("utf-8-sig"))
    meta = corpus["metadata"]
    records = corpus["vacancies"]
    if meta.get("schema_version") != 1 or not isinstance(records, list) or not records:
        raise ValueError("Пустой корпус или неподдерживаемый формат JSON")
    if meta.get("n_included") != len(records):
        raise ValueError("Число записей не совпадает с метаданными корпуса")
    seen = set()
    for r in records:
        validate_record(r)
        if r["vacancy_id"] in seen:
            raise ValueError(f"Дубликат ID в JSON: {r['vacancy_id']}")
        if r.get("archived"):
            raise ValueError(f"Архивная вакансия в корпусе: {r['vacancy_id']}")
        seen.add(r["vacancy_id"])
    digest = hashlib.sha256(raw).hexdigest()
    with closing(connect(db_path)) as db:
        check_schema(db)
        old = db.execute("SELECT corpus_sha256 FROM corpus_meta WHERE id=1").fetchone()
        if old and old[0] == digest and db.execute("SELECT count(*) FROM vacancies").fetchone()[0] == len(records):
            print("Этот снимок корпуса уже загружен; дубликаты не добавлены.")
            return len(records)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM vacancies").fetchone()[0] and not replace:
                raise ValueError("База содержит другой снимок корпуса. Для замены укажите --replace")
            if replace:
                db.execute("DELETE FROM vacancies")
            stmt = f"INSERT INTO vacancies ({','.join(FIELDS)}) VALUES ({','.join('?' for _ in FIELDS)})"
            for r in records:
                db.execute(stmt, [r.get(field, "") for field in FIELDS])
                tags = dict((normalize(tag), tag) for tag in r["key_skills"])
                db.executemany("INSERT INTO vacancy_tags(vacancy_id,tag_key,tag) VALUES(?,?,?)", [(r["vacancy_id"], key, tag) for key, tag in tags.items()])
            db.execute("INSERT INTO corpus_meta(id,imported_at,corpus_sha256,metadata_json) VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET imported_at=excluded.imported_at,corpus_sha256=excluded.corpus_sha256,metadata_json=excluded.metadata_json", (utc_now(), digest, json.dumps(meta, ensure_ascii=False)))
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Нарушена ссылочная целостность")
    return len(records)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--json", type=Path, default=CORPUS)
    p.add_argument("--db", type=Path, default=DB)
    p.add_argument("--replace", action="store_true", help="Заменить старый снимок целиком (транзакция)")
    a = p.parse_args(argv)
    n = load(a.json, a.db, a.replace)
    print(f"В БД загружено {n} уникальных вакансий: {a.db}")
    return 0


def cli():
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as exc:
        print(f"Ошибка импорта: {exc}", file=sys.stderr)
        raise SystemExit(2)
