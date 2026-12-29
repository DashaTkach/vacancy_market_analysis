"""Локальная проверка выгрузки и навыков через отдельную временную БД."""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
import tempfile
from pathlib import Path

from vacancy_market import collection, db_init
from vacancy_market.analysis import analyze
from vacancy_market.db_load import load
from vacancy_market.html_parser import only_optional_headings
from vacancy_market.common import OUT, RAW, SKILLS, read_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--overwrite", action="store_true",
                        help="Обновить файлы пробного запуска в data/output/pilot")
    args = parser.parse_args(argv)
    dest = OUT / "pilot"
    command = ["--input-dir", str(RAW), "--output-dir", str(dest)]
    if args.overwrite:
        command.append("--overwrite")
    status = collection.main(command)
    if status:
        print(f"Проверьте журнал {dest / 'collection_audit.csv'}", file=sys.stderr)
        return status
    source = dest / "vacancies.json"
    records = read_json(source)["vacancies"]
    results = dest / "analysis"
    with tempfile.TemporaryDirectory(prefix="hh_pilot_") as folder:
        db = Path(folder) / "pilot.sqlite3"
        db_init.main(["--db", str(db)])
        load(source, db)
        summary = analyze(db, SKILLS, results)

    skills = {}
    with (results / "skill_evidence.csv").open(encoding="utf-8-sig", newline="") as stream:
        for line in csv.DictReader(stream):
            if line["source"] in {"tag", "requirement"}:
                key = (line["vacancy_id"], line["category"])
                skills.setdefault(key, set()).add(line["skill"])

    for r in records:
        vid = r["vacancy_id"]
        requirements = len(r["requirement_text"].splitlines())
        print(f"\n{vid} | {r['title']} | {r['employer']}")
        print(f"Опыт {r['experience'] or 'не указан'} | Роль {r['role']} | "
              f"Грейд {r['level']} ({r['level_source']})")
        print(f"Строк требований {requirements} | Тегов работодателя {len(r['key_skills'])}")
        for category in ("hard", "soft"):
            names = sorted(skills.get((vid, category), ()), key=str.casefold)
            print(f"{category} ({len(names)}) — {', '.join(names) or 'нет совпадений'}")
    print(f"\nВакансий с тегами или блоком требований {summary['n_covered']} из {len(records)}.")
    section_count = len(records) - summary["n_no_requirement_section"]
    print(f"Раздел требований распознан у {section_count} из {len(records)}.")
    missing = [r["vacancy_id"] for r in records if not r["requirement_text"].strip()]
    optional = [r["vacancy_id"] for r in records if r["requirement_source"] == "description_section"
                and only_optional_headings(r["description"])]
    if missing:
        print("Проверить вручную, нет текста требований — " + ", ".join(missing))
    if optional:
        print("Проверить вручную, распознаны только заголовки пожеланий (плюсы) — " + ", ".join(optional))
    print(f"Тегов без совпадений со словарём — {summary['n_unmatched_tag_occurrences']}.")
    print(f"Пилотные результаты в {dest}. Рабочая БД не изменена.")
    return 0


def cli():
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as exc:
        print(f"Ошибка проверки пилотной выборки — {exc}", file=sys.stderr)
        raise SystemExit(2)
