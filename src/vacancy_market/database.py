from __future__ import annotations

import sqlite3
from pathlib import Path

FIELDS = ("vacancy_id", "url", "title", "employer", "employer_group", "employer_confirmation", "role", "role_source", "level", "level_source", "experience", "location", "published_at", "salary", "valid_through", "captured_at", "source_kind", "source_file", "source_sha256", "search_query", "manual_reason", "description", "requirement_text", "requirement_source")


def connect(path: Path, *, require_exists=True):
    if require_exists and not path.is_file():
        raise ValueError(f"База не найдена: {path}. Сначала запустите scripts/create_db.py")
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def check_schema(db):
    try:
        row = db.execute("SELECT version FROM schema_info WHERE id=1").fetchone()
        if row is None or row[0] != 1:
            raise ValueError("Неподдерживаемая версия БД")
        columns = {r[1] for r in db.execute("PRAGMA table_info(vacancies)")}
        if not set(FIELDS).issubset(columns):
            raise ValueError("Структура таблицы vacancies не соответствует версии проекта")
    except sqlite3.Error as exc:
        raise ValueError("База не инициализирована; запустите scripts/create_db.py") from exc
