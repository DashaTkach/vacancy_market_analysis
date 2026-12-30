"""Аудит профилей HH для основной и расширенной выборок."""
from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from . import analysis, snapshot
from .common import OUT, SKILLS, write_csv

LEVELS = ("junior", "middle", "senior")


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def index(path):
    return {(r["level"], r["skill_id"]): r for r in read_table(path) if r["level"] in LEVELS}


def difference(a, b):
    # Доли сначала вычитаются без округления. Для пустой группы разность не определена.
    na, nb = int(a["n_vacancies"]), int(b["n_vacancies"])
    if not na or not nb:
        return ""
    return round(100 * (int(a["n_with_skill"]) / na - int(b["n_with_skill"]) / nb), 2)


def compare(core, full):
    tables = {
        "core": index(core / "profile_by_level.csv"),
        "full": index(full / "profile_by_level.csv"),
        "explicit": index(full / "profile_by_level_explicit_only.csv"),
        "fallback": index(full / "profile_by_level_extended.csv"),
    }
    if any(t.keys() != tables["full"].keys() for t in tables.values()):
        raise ValueError("Разные наборы навыков или грейдов в таблицах")
    rows = []
    for key, base in tables["full"].items():
        row = {k: base[k] for k in ("level", "category", "skill_id", "skill")}
        for label, table in tables.items():
            r = table[key]
            row[label + "_count"] = r["n_with_skill"]
            row[label + "_n"] = r["n_vacancies"]
            row[label + "_pct"] = r["share_pct"]
        row["full_minus_core_pp"] = difference(base, tables["core"][key])
        row["explicit_minus_full_pp"] = difference(tables["explicit"][key], base)
        row["fallback_minus_full_pp"] = difference(tables["fallback"][key], base)
        rows.append(row)
    return rows


def report(folder, rows, summaries, comparison):
    core, full = summaries
    distribution = read_table(folder / "100/analysis/sample_distribution.csv")
    lines = [
        "# Проверка частотного профиля HH", "",
        f"В корпусе {full['n_vacancies']} уникальных вакансий от {full['n_employers']} групп работодателей. "
        f"Основной отбор прошла {core['n_vacancies']} вакансия. Ещё {len(rows)-core['n_vacancies']} "
        "включены по профилю проекта, посредника или группы компаний. Прямой найм в банке "
        "или финтех-компании для них не подтверждён.", "",
        f"Требования или теги найдены у {full['n_covered']} вакансий. "
        f"В названии грейд указан у {full['n_explicit_level']}, "
        f"по стажу оценён у {full['n_experience_proxy']}. "
        f"Вне словаря осталось {full['n_unmatched_tag_occurrences']} упоминаний тегов.", "",
        "## Состав по грейдам", "",
        "| Грейд | Всего | Есть требования или теги | По названию | По стажу |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in distribution:
        if r["role"] == "all" and r["level"] in LEVELS:
            lines.append(f"| {r['level']} | {r['n_vacancies']} | {r['n_covered']} | "
                         f"{r['n_explicit_title']} | {r['n_experience_proxy']} |")
    small = [f"{r['role']} / {r['level']} ({r['n_vacancies']})" for r in distribution
             if r["role"] != "all" and r["level"] in LEVELS and int(r["n_vacancies"]) < 10]
    lines += ["", "Группы с числом вакансий меньше десяти требуют осторожности. " + ", ".join(small),
              "", "## Влияние девяти дополнительных вакансий", "",
              "Для каждой пары грейда и категории показан навык с наибольшим абсолютным "
              "изменением доли. При равенстве выбран первый по идентификатору.", "",
              "| Грейд | Категория | Навык | Основная | Полная | Разница, п. п. |",
              "|---|---|---|---:|---:|---:|"]
    for level in LEVELS:
        for category in ("hard", "soft"):
            group = [r for r in comparison if r["level"] == level and r["category"] == category
                     and r["full_minus_core_pp"] != ""]
            if group:
                r = min(group, key=lambda x: (-abs(x["full_minus_core_pp"]), x["skill_id"]))
                lines.append(f"| {level} | {category} | {r['skill']} | {r['core_pct']}% | "
                             f"{r['full_pct']}% | {r['full_minus_core_pp']:+.2f} |")
    lines += ["", "## Ограничения", "",
              "Одна вакансия учитывается один раз на навык. Знаменатель включает все вакансии группы. "
              "Отсутствие упоминания не доказывает отсутствие требования. "
              "Состав ролей по уровням различается, поэтому общие доли стоит сверять с profile_by_role_level.csv.",
              "", "В comparison.csv приведены также доли для явно указанных грейдов и варианта "
              "с поиском по описанию, когда блок требований отсутствует. Это проверки чувствительности. "
              "Малочисленные группы с явным грейдом не позволяют надёжно оценить рынок.", "",
              "## Карточки без распознанных требований и тегов", ""]
    lines += [f"- [{r['vacancy_id']}]({r['url']}) · {r['title']}" for r in rows
              if not r["requirement_text"].strip() and not r["key_skills"]]
    (folder / "audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(archive: Path, output: Path):
    records, extra = snapshot.restore(archive)
    core = [r for r in records if r["vacancy_id"] not in extra]
    output.mkdir(parents=True, exist_ok=True)
    # Публикуем только готовый набор. Прошлые запуски сохраняются.
    with TemporaryDirectory(dir=output) as temp:
        stage = Path(temp) / "result"
        stage.mkdir()
        summaries = []
        for sample, additional in ((core, set()), (records, extra)):
            print(f"Проверяю выборку · вакансий {len(sample)}…", flush=True)
            dest = stage / str(len(sample))
            db = snapshot.export_sample(dest, sample, additional)
            summaries.append(analysis.analyze(db, SKILLS, dest / "analysis"))
        comparison = compare(stage / "91/analysis", stage / "100/analysis")
        write_csv(stage / "comparison.csv", comparison[0].keys(), comparison)
        report(stage, records, summaries, comparison)
        result = output / "audit"
        number = 1
        while result.exists():
            number += 1
            result = output / f"audit_{number}"
        stage.rename(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=OUT / "audit_finance.zip")
    parser.add_argument("--output-dir", type=Path, default=OUT)
    args = parser.parse_args(argv)
    try:
        folder = run(args.archive, args.output_dir)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, sqlite3.Error) as exc:
        parser.error(f"{exc}. Проверьте путь к архиву и версию среза. См. docs/AUDIT.md")
    print("Основная выборка 91, дополнительных 9, всего 100.")
    print("Отчёт —", folder / "audit.md")
    print("Сравнение —", folder / "comparison.csv")
    return 0
