"""Общие пути, сериализация и проверка структуры корпуса."""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "sample.json"
SKILLS = ROOT / "config" / "skills.json"
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "output"
CORPUS = OUT / "vacancies.json"
DB = OUT / "vacancies.sqlite3"
ROLES = ("business", "product", "data")
LEVELS = ("junior", "middle", "senior", "unknown")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(text: str) -> str:
    text = text.casefold().replace("ё", "е")
    text = re.sub(r"[–—−‑‐]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def write_csv(path: Path, fieldnames: Iterable[str], rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def canonical_url(vacancy_id: str) -> str:
    return f"https://hh.ru/vacancy/{vacancy_id}"


def vacancy_id_from_url(url: str) -> str | None:
    from urllib.parse import urlparse
    p = urlparse(url)
    host = p.hostname or ""
    if p.scheme not in ("http", "https") or not (host == "hh.ru" or host.endswith(".hh.ru")):
        return None
    match = re.fullmatch(r"/vacancy/(\d+)/?", p.path)
    return match.group(1) if match else None


def validate_record(row: dict) -> None:
    mandatory = ("vacancy_id", "url", "title", "employer", "employer_group", "role", "role_source", "level", "level_source", "description", "captured_at", "source_file", "source_kind", "requirement_text")
    for key in mandatory:
        if key not in row or not isinstance(row[key], str):
            raise ValueError(f"Поле {key} отсутствует или не является строкой: {row.get('vacancy_id')}")
    for key in ("title", "employer", "employer_group", "description", "captured_at", "source_file", "source_kind", "role_source", "level_source"):
        if not row[key].strip():
            raise ValueError(f"Пустое поле {key}: {row['vacancy_id']}")
    if not row["vacancy_id"].isdigit() or row["url"] != canonical_url(row["vacancy_id"]):
        raise ValueError(f"Некорректный HH ID/URL: {row['vacancy_id']}")
    if row["role"] not in ROLES or row["level"] not in LEVELS:
        raise ValueError(f"Неизвестная роль или уровень: {row['vacancy_id']}")
    if not isinstance(row.get("key_skills"), list) or not all(isinstance(s, str) and s.strip() for s in row["key_skills"]):
        raise ValueError(f"Некорректный список навыков: {row['vacancy_id']}")
    if not isinstance(row.get("employer_confirmation"), str) or not row["employer_confirmation"].strip():
        raise ValueError(f"Нет основания отбора работодателя: {row['vacancy_id']}")
    try:
        datetime.fromisoformat(row["captured_at"])
    except ValueError as exc:
        raise ValueError(f"Некорректное captured_at: {row['vacancy_id']}") from exc
