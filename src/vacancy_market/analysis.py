"""Частотный профиль hard/soft skills из SQLite, отдельно от сбора и загрузки."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from vacancy_market.common import DB, OUT, SKILLS, ROLES, LEVELS, normalize, read_json, utc_now, write_csv, write_json
from vacancy_market.database import connect, check_schema

PROFILE_FIELDS = ("role", "level", "category", "skill_id", "skill", "n_with_skill", "n_vacancies", "n_with_evidence", "share_pct", "share_among_covered_pct")
EVIDENCE_FIELDS = ("vacancy_id", "role", "level", "skill_id", "skill", "category", "source", "match", "snippet")


def load_dictionary(path):
    obj = read_json(path)
    if obj.get("version") != 1 or not obj.get("skills"):
        raise ValueError("Неверная версия или пустой словарь навыков")
    ids = set()
    result = []
    for item in obj["skills"]:
        if item["id"] in ids or item["category"] not in {"hard", "soft"} or not item["patterns"]:
            raise ValueError(f"Ошибка словаря: {item}")
        ids.add(item["id"])
        result.append(dict(item, regexes=[re.compile(r"(?<!\w)(?:" + p + r")(?!\w)", re.I) for p in item["patterns"]],
                           exact_set={normalize(x) for x in item.get("exact_tags", [])}))
    return result


def negated(text: str, match: re.Match) -> bool:
    # Узкие эвристики для явного отсутствия требования; сложные отрицания проверяются вручную.
    left = re.split(r"[,;.!?\n]", text[max(0, match.start()-85):match.start()])[-1]
    right = re.split(r"[,;.!?\n]", text[match.end():match.end()+60])[0]
    return bool(re.search(r"\bне\s+(?:требу(?:ется|ются)|нужен|нужн\w*|обязательн\w*)\s+(?:\w+\s+){0,4}$", left) or
                re.match(r"^\s*(?:(?:знание|опыт|навык\w*)\s+)?(?:не\s+(?:требу(?:ется|ются)|нужен|нужн\w*|обязательн\w*))\b", right))


def match_one(skill, texts: list[str], *, tags: bool = False):
    for original in texts:
        normalized = normalize(original)
        if tags and normalized in skill["exact_set"]:
            return normalized, original[:250]
        for regex in skill["regexes"]:
            for m in regex.finditer(normalized):
                if not tags and negated(normalized, m):
                    continue
                if tags:
                    return m.group(), original[:250]
                # Фрагмент нормализован, но сохраняет контекст и даёт повторить поиск.
                return m.group(), normalized[max(0, m.start()-85):min(len(normalized),m.end()+85)]
    return None


def extract(vacancies, tags, dictionary):
    strict = defaultdict(set)
    extended = defaultdict(set)
    evidence = []
    unmatched = []
    covered = set()
    for v in vacancies:
        vid = v["vacancy_id"]
        raw_tags = tags[vid]
        requirements = v["requirement_text"].splitlines()
        if raw_tags or v["requirement_text"].strip():
            covered.add(vid)
        for tag in raw_tags:
            if not any(match_one(s, [tag], tags=True) for s in dictionary):
                unmatched.append({"vacancy_id":vid, "tag":tag})
        for s in dictionary:
            sources = [("tag", match_one(s, raw_tags, tags=True)), ("requirement", match_one(s, requirements))]
            # Отдельная проверка чувствительности: описание без выделенного блока требований.
            if not v["requirement_text"].strip():
                sources.append(("description_fallback", match_one(s, v["description"].splitlines())))
            for source, match in sources:
                if match is None:
                    continue
                if source != "description_fallback":
                    strict[vid].add(s["id"])
                extended[vid].add(s["id"])
                evidence.append({"vacancy_id":vid,"role":v["role"],"level":v["level"],"skill_id":s["id"],"skill":s["name"],"category":s["category"],"source":source,"match":match[0],"snippet":match[1]})
    return strict, extended, evidence, unmatched, covered


def profile(vacancies, dictionary, matched, covered, groups):
    rows = []
    for role, level in groups:
        members = [v for v in vacancies if (role == "all" or v["role"] == role) and (level == "all" or v["level"] == level)]
        ids = [v["vacancy_id"] for v in members]
        n = len(ids)
        n_covered = sum(vid in covered for vid in ids)
        counts = Counter(s for vid in ids for s in matched.get(vid, ()))
        covered_counts = Counter(s for vid in ids if vid in covered for s in matched.get(vid, ()))
        for s in dictionary:
            k = counts[s["id"]]
            rows.append({"role":role,"level":level,"category":s["category"],"skill_id":s["id"],"skill":s["name"],"n_with_skill":k,
                         "n_vacancies":n,"n_with_evidence":n_covered,"share_pct":round(100*k/n,2) if n else "",
                         "share_among_covered_pct":round(100*covered_counts[s["id"]]/n_covered,2) if n_covered else ""})
    order = {key:i for i,key in enumerate(groups)}
    rows.sort(key=lambda r:(order[(r["role"],r["level"])],r["category"],-r["n_with_skill"],r["skill_id"]))
    return rows


def matrix(vacancies, covered):
    rows = []
    for role in (*ROLES, "all"):
        for level in (*LEVELS, "all"):
            subset = [v for v in vacancies if (role=="all" or v["role"]==role) and (level=="all" or v["level"]==level)]
            rows.append({"role":role,"level":level,"n_vacancies":len(subset),"n_covered":sum(v["vacancy_id"] in covered for v in subset),
                         "n_explicit_title":sum(v["level_source"]=="explicit_title" for v in subset),"n_experience_proxy":sum(v["level_source"]=="experience_proxy" for v in subset),
                         "n_manual":sum(v["level_source"]=="manual" for v in subset),"n_unknown":sum(v["level"]=="unknown" for v in subset)})
    return rows


def write_report(path, rows, summary, groups):
    lines = ["# Частотный профиль навыков", "", f"Снимок БД: {summary['corpus_sha256']}", f"Вакансий: **{summary['n_vacancies']}**; целевой минимум: **{summary['min_sample']}**; {'достигнут' if summary['minimum_met'] else 'НЕ ДОСТИГНУТ'}.",
             f"Режим сбора: {summary['collection_mode']}; статус: {summary['collection_status']}.",
             f"Работодателей (групп): {summary['n_employers']}. С распознанными требованиями или тегами: {summary['n_covered']}. Неопределённый грейд: {summary['n_unknown_level']}.", "",
             "Основной профиль: упоминания навыков в ключевых навыках и распознанных требованиях. Одиночная вакансия даёт максимум 1 наблюдение на навык. Отсутствие упоминания не доказывает отсутствие требования. Невзвешенные доли являются описанием корпуса, а не оценкой всего рынка.", "",
             "## Распределение выборки", "", "| Роль | Грейд | N | С требованиями/тегами | Грейд из названия | Грейд из опыта |", "|---|---|---:|---:|---:|---:|"]
    for r in groups:
        if r["role"] != "all" and r["level"] != "all":
            lines.append(f"| {r['role']} | {r['level']} | {r['n_vacancies']} | {r['n_covered']} | {r['n_explicit_title']} | {r['n_experience_proxy']} |")
    for level in LEVELS:
        level_rows = [r for r in rows if r["level"]==level]
        n = level_rows[0]["n_vacancies"] if level_rows else 0
        lines.extend(["", f"## {level} (N={n})", ""])
        if n == 0:
            lines.append("Вакансий этого уровня нет; доля не определяется.")
            continue
        for category in ("hard", "soft"):
            top = [r for r in level_rows if r["category"] == category and r["n_with_skill"] > 0][:5]
            lines.extend([f"### {category}", "", "| Навык | Вакансий с упоминанием | Доля, % |", "|---|---:|---:|"])
            if not top:
                lines.append("| Нет совпадений по словарю | 0 | — |")
            for r in top:
                lines.append(f"| {r['skill']} | {r['n_with_skill']} | {r['share_pct']:.2f} |")
    lines.extend(["", "## Проверки перед интерпретацией", "", "- Сравните profile_by_level.csv и profile_by_level_explicit_only.csv: чувствительность к прокси грейда.",
                  "- Сравните основной профиль и profile_by_level_extended.csv: чувствительность к извлечению навыков из общего описания.",
                  "- Проверьте неоднозначные теги и контексты в unmatched_tags.csv и skill_evidence.csv вручную.",
                  "- Сопоставляйте доли, а не абсолютные числа; обязательно указывайте N. Малые ячейки (N < 10) не подходят для уверенных выводов.",
                  "- Профили содержат нули и пустые группы; пустая доля при N=0 не означает 0%.", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def analyze(db_path, dictionary_path, output, min_sample=100):
    dictionary = load_dictionary(dictionary_path)
    with closing(connect(db_path)) as db:
        check_schema(db)
        metadata = db.execute("SELECT corpus_sha256, metadata_json FROM corpus_meta WHERE id=1").fetchone()
        vacancies = [dict(r) for r in db.execute("SELECT * FROM vacancies ORDER BY length(vacancy_id), vacancy_id")]
        tags = defaultdict(list)
        for row in db.execute("SELECT vacancy_id,tag FROM vacancy_tags ORDER BY vacancy_id,tag_key"):
            tags[row[0]].append(row[1])
    if not vacancies or not metadata:
        raise ValueError("База пуста; сначала выполните scripts/load_vacancies.py")
    source_meta = json.loads(metadata["metadata_json"])
    if source_meta.get("n_included") != len(vacancies):
        raise ValueError("Число вакансий в БД отличается от числа в исходном снимке JSON")
    strict, extended, evidence, unmatched, covered = extract(vacancies, tags, dictionary)
    overall_groups = [("all", "all")]
    level_groups = [("all", level) for level in LEVELS]
    role_groups = [(role,"all") for role in ROLES]
    cross_groups = [(role,level) for role in ROLES for level in LEVELS]
    output.mkdir(parents=True, exist_ok=True)
    profiles = {"profile_overall.csv": profile(vacancies,dictionary,strict,covered,overall_groups),
                "profile_by_level.csv": profile(vacancies,dictionary,strict,covered,level_groups),
                "profile_by_role.csv": profile(vacancies,dictionary,strict,covered,role_groups),
                "profile_by_role_level.csv": profile(vacancies,dictionary,strict,covered,cross_groups),
                "profile_by_level_explicit_only.csv": profile([v for v in vacancies if v["level_source"]=="explicit_title"],dictionary,strict,covered,level_groups),
                "profile_by_level_extended.csv": profile(vacancies,dictionary,extended,{v['vacancy_id'] for v in vacancies},level_groups)}
    for filename, rows in profiles.items():
        write_csv(output / filename, PROFILE_FIELDS, rows)
    write_csv(output / "skill_evidence.csv", EVIDENCE_FIELDS, evidence)
    write_csv(output / "unmatched_tags.csv", ("vacancy_id", "tag"), unmatched)
    groups = matrix(vacancies, covered)
    write_csv(output / "sample_distribution.csv", ("role","level","n_vacancies","n_covered","n_explicit_title","n_experience_proxy","n_manual","n_unknown"), groups)
    employer_counts = Counter(v["employer_group"] for v in vacancies)
    write_csv(output / "employer_distribution.csv", ("employer_group","n_vacancies","share_pct"),
              ({"employer_group":name,"n_vacancies":n,"share_pct":round(100*n/len(vacancies),2)} for name,n in employer_counts.most_common()))
    summary = {"created_at":utc_now(),"corpus_sha256":metadata["corpus_sha256"],"dictionary_sha256":hashlib.sha256(dictionary_path.read_bytes()).hexdigest(),
               "collection_status":source_meta.get("status"),"collection_mode":source_meta.get("collection_mode"),
               "capture_min":min(v["captured_at"] for v in vacancies),"capture_max":max(v["captured_at"] for v in vacancies),
               "n_vacancies":len(vacancies),"min_sample":min_sample,"minimum_met":len(vacancies)>=min_sample,"n_employers":len(employer_counts),"n_covered":len(covered),
               "n_unknown_level":sum(v["level"]=="unknown" for v in vacancies),"n_explicit_level":sum(v["level_source"]=="explicit_title" for v in vacancies),
               "n_experience_proxy":sum(v["level_source"]=="experience_proxy" for v in vacancies),"n_no_tags":sum(not tags[v['vacancy_id']] for v in vacancies),
               "n_no_requirement_section":sum(not v['requirement_text'].strip() for v in vacancies),"n_unmatched_tag_occurrences":len(unmatched),"n_dictionary_skills":len(dictionary),
               "level_counts":dict(Counter(v["level"] for v in vacancies)),"role_counts":dict(Counter(v["role"] for v in vacancies))}
    write_json(output / "quality_summary.json", summary)
    write_report(output / "analysis_report.md", profiles["profile_by_level.csv"], summary, groups)
    return summary


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,default=DB)
    p.add_argument("--dictionary",type=Path,default=SKILLS)
    p.add_argument("--output-dir",type=Path,default=OUT / "analysis")
    p.add_argument("--allow-small",action="store_true",help="Разрешить успешный выход на тестовом/неполном корпусе; отчёт всё равно содержит предупреждение")
    a = p.parse_args(argv)
    summary = analyze(a.db,a.dictionary,a.output_dir)
    print(f"Анализ завершён: {summary['n_vacancies']} вакансий; результаты в {a.output_dir}")
    if not summary["minimum_met"]:
        print("ВНИМАНИЕ: минимум 100 вакансий не достигнут; результаты предварительные.",file=sys.stderr)
        return 0 if a.allow_small else 2
    return 0


def cli():
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as exc:
        print(f"Ошибка анализа: {exc}",file=sys.stderr)
        raise SystemExit(2)
