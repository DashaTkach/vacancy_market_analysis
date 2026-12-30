"""Воспроизведение среза HH от 29–30 декабря 2026 года без сетевых запросов."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
from collections import Counter
from contextlib import closing, redirect_stdout
from pathlib import Path
from zipfile import ZipFile

from . import collection, db_init, db_load
from .classification import enroll
from .common import CONFIG, ROLES, normalize, utc_now, validate_record, write_json

REVIEW = CONFIG.with_name("review_49.csv")
# Контроль именно разобранных карточек. Служебные даты создания ZIP не участвуют.
BASE = "cd01133be8c8ba66092e48d88de4d3595fd4ffe73e1790f6d4691143967a9f60"
PENDING = "21b764c72fa3e4dd645d2f921f8fb03ec26ee03bcd5631d44ce406ee6c051bf4"
FINAL = "39130ee21fb0984884e077461789ff6f6e99e1fc3ab71c12ecd652c77e010c9e"


def fingerprint(rows):
    ordered = sorted(rows, key=lambda x: x["vacancy_id"])
    data = json.dumps(ordered, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def decisions():
    with REVIEW.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    result = {r["vacancy_id"]: r for r in rows}
    counts = Counter(r["decision"] for r in rows)
    if len(result) != len(rows) or counts != {"core": 10, "extended": 9, "exclude": 30}:
        raise ValueError("Нарушена структура решений review_49.csv")
    for key, r in result.items():
        if not key.isdigit() or not r["reason"].strip() or not r["employer"].strip():
            raise ValueError(f"Неполное решение для {key}")
        if r["decision"] != "exclude" and r["role"] not in ROLES:
            raise ValueError(f"Неизвестная роль для {key}")
    return result


def reviewed_record(source, decision):
    key = source["vacancy_id"]
    if decision["vacancy_id"] != key:
        raise ValueError("ID карточки и решения различаются")
    if decision["decision"] == "exclude":
        return None
    row = dict(source, source_kind="saved_html", source_file=key + ".html", search_query="")
    row.pop("review_reason", None)
    row.pop("origin", None)
    if key == "140265707":
        # Проверенная граница раздела требований в этой версии карточки Finstar.
        _, start, rest = row["description"].partition("Тебе подойдет вакансия, если ты:")
        section, end, _ = rest.partition("Мы предлагаем:")
        if not start or not end or not section.strip():
            raise ValueError(f"Изменилась разметка требований {key}")
        row.update(requirement_text=section.strip(), requirement_source="manual_section")
    prefix = {"core": "Основная выборка. ", "extended": "Расширенная выборка. "}
    override = dict(decision="include", employer_group=decision["employer"], role=decision["role"],
                    reason=prefix[decision["decision"]] + decision["reason"])
    record, message = enroll(row, {}, {key: override})
    if not record:
        raise ValueError(f"{key} — {message}")
    return record


def validate_unique(records):
    ids, texts = set(), set()
    for row in records:
        validate_record(row)
        key = row["vacancy_id"]
        text = normalize(row["description"])
        if key in ids or text in texts:
            raise ValueError(f"Повтор ID или описания у {key}")
        if row.get("archived"):
            raise ValueError(f"Архивная карточка {key}")
        ids.add(key)
        texts.add(text)
    return ids


def restore(path: Path):
    review = decisions()
    extra = {key for key, row in review.items() if row["decision"] == "extended"}
    with ZipFile(path) as archive:
        def read(name):
            if archive.namelist().count(name) != 1 or archive.getinfo(name).file_size > 8_000_000:
                raise ValueError(f"Проверьте архив. Нужен один файл {name} до 8 МБ.")
            return json.loads(archive.read(name).decode("utf-8-sig"))

        if "100/vacancies.json" in archive.namelist():
            data = read("100/vacancies.json")["vacancies"]
        else:
            data = read("vacancies.json")["vacancies"]
            pending = read("review_only.json")
            if fingerprint(data) != BASE or fingerprint(pending) != PENDING:
                raise ValueError("Другой снимок HH. Используйте архив от 30 декабря или --archive hh-analysis.zip")
            if {r["vacancy_id"] for r in pending} != set(review):
                raise ValueError("Решения не соответствуют списку проверенных карточек")
            for row in pending:
                item = reviewed_record(row, review[row["vacancy_id"]])
                if item is not None:
                    data.append(item)

    ids = validate_unique(data)
    if len(ids) != 100 or fingerprint(data) != FINAL:
        raise ValueError("Состав или разметка не совпадает с проверенным корпусом из 100 вакансий")
    for key, decision in review.items():
        if (key in ids) != (decision["decision"] != "exclude"):
            raise ValueError(f"Расхождение с решением по {key}")
    if extra != {v["vacancy_id"] for v in data if v["manual_reason"].startswith("Расширенная выборка.")}:
        raise ValueError("Расхождение с разметкой расширенной выборки")
    return sorted(data, key=lambda x: x["vacancy_id"]), extra


def export_sample(folder: Path, rows, extra):
    """Создать новую локальную БД. Существующая БД никогда не замещается."""
    ids = validate_unique(rows)
    if not extra <= ids:
        raise ValueError("Дополнительная вакансия отсутствует в выборке")
    folder.mkdir()
    meta = dict(schema_version=1, created_at=utc_now(), status="completed", collection_mode="saved_html",
                min_sample=100, n_included=len(rows), extended_ids=sorted(extra),
                level_counts=dict(Counter(r["level"] for r in rows)),
                role_counts=dict(Counter(r["role"] for r in rows)))
    source = folder / "vacancies.json"
    db = folder / "vacancies.sqlite"
    write_json(source, {"metadata": meta, "vacancies": rows})
    with redirect_stdout(io.StringIO()):
        db_init.main(["--db", str(db)])
    db_load.load(source, db)
    with closing(sqlite3.connect(db)) as conn:
        with conn:
            conn.execute("""CREATE VIEW sample_scope AS SELECT vacancy_id,
                         CASE WHEN manual_reason LIKE 'Расширенная выборка.%'
                         THEN 'extended' ELSE 'core' END AS scope FROM vacancies""")
        db_extra = {v[0] for v in conn.execute("SELECT vacancy_id FROM sample_scope WHERE scope='extended'")}
        if db_extra != extra or conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Проверка состава базы не пройдена")
    md = folder / "vacancies.md"
    collection.export_markdown(md, rows, meta)
    text = md.read_text(encoding="utf-8")
    heading = f"# Корпус HH · основная выборка {len(rows) - len(extra)}, дополнительных {len(extra)}"
    text = text.replace("# Корпус вакансий аналитиков", heading, 1)
    for key in sorted(extra):
        url = f"- Источник: https://hh.ru/vacancy/{key}"
        text = text.replace(url + "\n", url + "\n- Группа отбора: дополнительная\n", 1)
    md.write_text(text, encoding="utf-8")
    return db
