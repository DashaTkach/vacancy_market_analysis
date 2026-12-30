"""Сбор HTML -> фильтрация -> JSON и Markdown. Запуск из корня проекта."""
from __future__ import annotations

import argparse
import csv
import hashlib
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from vacancy_market.classification import employer_index, enroll, read_overrides
from vacancy_market.common import CONFIG, RAW, OUT, ROLES, read_json, utc_now, write_csv, write_json, validate_record, vacancy_id_from_url
from vacancy_market.html_parser import parse_vacancy, ParseError, search_links
from vacancy_market.online import AuthorizedClient, AccessStopped, search_url


def load_manifest(directory: Path) -> dict:
    path = directory / "manifest.csv"
    if not path.exists():
        return {}
    result = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not {"filename", "url", "captured_at"}.issubset(reader.fieldnames or []):
            raise ValueError("manifest.csv: требуются filename,url,captured_at")
        for row in reader:
            name = row["filename"].strip().replace("\\", "/")
            if not name or Path(name).is_absolute() or ".." in Path(name).parts or name in result:
                raise ValueError(f"Ошибка имени файла в manifest.csv: {name}")
            captured = datetime.fromisoformat(row["captured_at"].strip().replace("Z", "+00:00"))
            if captured.tzinfo is None:
                raise ValueError(f"Укажите часовой пояс captured_at: {name}")
            url = row["url"].strip()
            if url and not vacancy_id_from_url(url):
                raise ValueError(f"Некорректный URL вакансии: {name}")
            result[name] = (url, captured.isoformat(timespec="seconds"))
    return result


def decode_html(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


def audit_row(status, reason, filename, record=None, query=""):
    r = record or {}
    return {"status": status, "reason": reason, "file": filename, "vacancy_id": r.get("vacancy_id", ""),
            "url": r.get("url", ""), "title": r.get("title", ""), "employer": r.get("employer", ""), "query": query}


def evaluate(raw: bytes, filename: str, captured_at: str, source_kind: str, employers: dict, overrides: dict, url="", query=""):
    p = Path(filename)
    match = re.fullmatch(r"(?:vacancy[_-])?(\d+)", p.stem)
    filename_id = match.group(1) if match else ""
    html = decode_html(raw)
    try:
        parsed = parse_vacancy(html, url=url, filename_id=filename_id)
    except (ParseError, RecursionError) as exc:
        return None, audit_row("parse_error", str(exc), filename, query=query)
    parsed.update(captured_at=captured_at, source_kind=source_kind, source_file=filename,
                  source_sha256=hashlib.sha256(raw).hexdigest(), search_query=query)
    result, reason = enroll(parsed, employers, overrides)
    if result is None:
        return None, audit_row("excluded", reason, filename, parsed, query)
    validate_record(result)
    return result, audit_row("included", reason, filename, result, query)


def add_reviewed(folder, decisions, employers, overrides, records, audit):
    """Решения применяются только к проверенному снимку, исходные файлы не меняются."""
    if not decisions.exists() or not folder.is_dir():
        return
    with decisions.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["vacancy_id"]
            if row["decision"] != "include" or not key.isascii() or not key.isdigit() or key in records:
                continue
            path = folder / (key + ".html")
            meta = folder / (key + ".json")
            if not (path.is_file() and meta.is_file()):
                continue
            data = read_json(meta)
            raw = path.read_bytes()
            if (data["vacancy_id"] != key or hashlib.sha256(raw).hexdigest() != row["source_sha256"]
                    or data["source_sha256"] != row["source_sha256"]):
                raise ValueError(f"Изменилась карточка {key}. Нужна повторная проверка.")
            decision = {**row, **{k: v for k, v in overrides.get(key, {}).items() if v}}
            result, log = evaluate(raw, path.name, data["captured_at"], "saved_html", employers,
                                   {key: decision}, url=data["url"])
            if result:
                if result["vacancy_id"] != key:
                    raise ValueError(f"Не совпадает ID {key}")
                records[key] = result
            audit.append(log)


def collect_offline(directory, employers, overrides):
    if not directory.is_dir():
        raise ValueError(f"Не найдена папка: {directory}")
    manifest = load_manifest(directory)
    records, audit, candidates = {}, [], {}
    files = sorted(f for f in directory.rglob("*") if f.is_file() and f.suffix.lower() in {".html", ".htm"})
    for file in files:
        name = file.relative_to(directory).as_posix()
        url, captured_at = manifest.get(name, ("", datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")))
        try:
            if file.stat().st_size > 12_000_000:
                audit.append(audit_row("parse_error", "HTML превышает 12 МБ", name))
                continue
            raw = file.read_bytes()
            result, log = evaluate(raw, name, captured_at, "saved_html", employers, overrides, url=url)
            if result is None and log["status"] == "parse_error":
                links = search_links(decode_html(raw))
                for link in links:
                    candidates.setdefault(link, name)
                if links:
                    log["reason"] += f"; найдено ссылок: {len(links)} (см. candidate_links.csv)"
            if result:
                vid = result["vacancy_id"]
                previous = records.get(vid)
                if previous:
                    # При повторных снимках оставляем самый поздний момент сбора.
                    if datetime.fromisoformat(result["captured_at"]) > datetime.fromisoformat(previous["captured_at"]):
                        for entry in reversed(audit):
                            if entry["vacancy_id"] == vid and entry["status"] == "included":
                                entry.update(status="duplicate", reason="older_snapshot")
                                break
                        records[vid] = result
                    else:
                        log.update(status="duplicate", reason="duplicate_id")
                else:
                    records[vid] = result
            audit.append(log)
        except OSError as exc:
            audit.append(audit_row("parse_error", f"Не удалось прочитать: {exc}", name))
    if directory.resolve() == RAW.resolve():
        add_reviewed(OUT / "catalog_review", CONFIG.parent / "review_32.csv",
                     employers, overrides, records, audit)
    return list(records.values()), audit, candidates, "completed"


def collect_online(directory, employers, overrides, config, target, contact):
    directory.mkdir(parents=True, exist_ok=True)
    records, audit, seen, candidates = {}, [], set(), {}
    counts = Counter()
    quotas = {role: target // len(ROLES) + (i < target % len(ROLES)) for i, role in enumerate(ROLES)}
    status = "completed"
    detail_requests = 0
    try:
        client = AuthorizedClient(contact, config["delay_seconds"])
        for page in range(config["pages_per_query"]):
            for i in range(max(len(config["queries"][role]) for role in ROLES)):
                for role in ROLES:
                    queries = config["queries"][role]
                    if counts[role] >= quotas[role] or i >= len(queries) or detail_requests >= config["max_detail_requests"]:
                        continue
                    query = queries[i]
                    search_html = client.fetch(search_url(query, page, config))
                    # Снимки поисковой выдачи сохраняются отдельно от карточек.
                    search_file = f"search_{role}_{i}_{page}.html"
                    (directory / search_file).write_text(search_html, encoding="utf-8")
                    for url in search_links(search_html):
                        candidates.setdefault(url, search_file)
                    links = search_links(search_html)
                    if not links:
                        audit.append(audit_row("search_empty", "Нет распознанных ссылок (пустая выдача или изменение HTML)", search_file, query=query))
                    for url in links:
                        if counts[role] >= quotas[role] or detail_requests >= config["max_detail_requests"]:
                            break
                        vid = vacancy_id_from_url(url)
                        if vid in seen:
                            continue
                        seen.add(vid)
                        detail = client.fetch(url)
                        detail_requests += 1
                        filename = f"{vid}.html"
                        raw = detail.encode("utf-8")
                        (directory / filename).write_bytes(raw)
                        result, log = evaluate(raw, filename, utc_now(), "authorized_online", employers, overrides, url=url, query=query)
                        if result:
                            actual_role = result["role"]
                            if counts[actual_role] >= quotas[actual_role]:
                                log.update(status="excluded", reason="role_quota_filled")
                            else:
                                records[vid] = result
                                counts[actual_role] += 1
                        audit.append(log)
                    print(f"Страница {page + 1}; {query}: собрано {len(records)}/{target}", flush=True)
                    if len(records) >= target:
                        return list(records.values()), audit, candidates, status
    except (AccessStopped, KeyboardInterrupt) as exc:
        status = "stopped: " + (str(exc) or "прервано пользователем")
        print(status, file=sys.stderr)
    return list(records.values()), audit, candidates, status


def export_markdown(path: Path, records: list, meta: dict):
    lines = ["# Корпус вакансий аналитиков", "", f"Момент выгрузки (UTC): {meta['created_at']}", f"Число включённых вакансий: {len(records)}", "", "Грейд unknown означает, что уровень не удалось однозначно определить. Опыт — приближённая оценка грейда, не его нормативное определение.", ""]
    for r in records:
        lines.extend([f"## {r['vacancy_id']} — {' '.join(r['title'].splitlines())}", "", f"- Источник: {r['url']}",
                      f"- Работодатель: {r['employer']} (группа: {r['employer_group']})", f"- Роль: {r['role']}",
                      f"- Уровень: {r['level']} ({r['level_source']})", f"- Опыт: {r.get('experience') or 'не указан'}",
                      f"- Регион: {r.get('location') or 'не указан'}", f"- Публикация: {r.get('published_at') or 'не указана'}",
                      f"- Снимок: {r['captured_at']}", f"- Ключевые навыки: {', '.join(r['key_skills']) or 'не указаны'}", "",
                      "**Выделенные требования:**", "", r['requirement_text'] or 'Раздел не распознан.', "", "**Описание:**", "", r['description'], "", "---", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-dir", type=Path, default=RAW, help="Папка с сохранёнными HTML (по умолчанию локальный режим)")
    p.add_argument("--output-dir", type=Path, default=OUT)
    p.add_argument("--config", type=Path, default=CONFIG)
    p.add_argument("--overrides", type=Path, default=CONFIG.parent / "overrides.csv")
    p.add_argument("--target", type=int, help="Цель онлайн-сбора (по умолчанию 120)")
    p.add_argument("--online", action="store_true", help="Только при разрешённом автоматизированном доступе")
    p.add_argument("--permission-confirmed", action="store_true", help="Подтверждение наличия разрешения на прямой сбор")
    p.add_argument("--contact", default="", help="Контакт исследователя для идентификации HTTP-клиента")
    p.add_argument("--overwrite", action="store_true", help="Явно заменить ранее выгруженный JSON и MD")
    args = p.parse_args(argv)
    config = read_json(args.config)
    target = args.target if args.target is not None else int(config["target"])
    if target < 1:
        p.error("--target должен быть положительным")
    if args.online and not (args.permission_confirmed and args.contact.strip()):
        p.error("Онлайн-сбор требует разрешения площадки и --permission-confirmed --contact")
    dest = args.output_dir
    if (dest / "vacancies.json").exists() and not args.overwrite:
        p.error("JSON уже существует: укажите --overwrite или другой --output-dir")
    employers = employer_index(config)
    overrides = read_overrides(args.overrides)
    if args.online:
        records, audit, candidates, status = collect_online(args.input_dir, employers, overrides, config, target, args.contact)
    else:
        records, audit, candidates, status = collect_offline(args.input_dir, employers, overrides)
    records.sort(key=lambda r: int(r["vacancy_id"]))
    dest.mkdir(parents=True, exist_ok=True)
    write_csv(dest / "collection_audit.csv", ("status", "reason", "file", "vacancy_id", "url", "title", "employer", "query"), audit)
    write_csv(dest / "candidate_links.csv", ("url", "source_file"), ({"url": url, "source_file": name} for url, name in candidates.items()))
    meta = {"schema_version": 1, "created_at": utc_now(), "collection_mode": "authorized_online" if args.online else "saved_html",
            "status": status, "target": target if args.online else None, "min_sample": int(config["min_sample"]), "n_included": len(records),
            "audit_counts": dict(Counter(x["status"] for x in audit)), "role_counts": dict(Counter(r["role"] for r in records)),
            "level_counts": dict(Counter(r["level"] for r in records)), "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest(),
            "overrides_sha256": hashlib.sha256(args.overrides.read_bytes()).hexdigest() if args.overrides.exists() else None,
            "search_area": config["area"] if args.online else None, "search_period_days": config["period_days"] if args.online else None}
    write_json(dest / "collection_status.json", meta)
    if records:
        write_json(dest / "vacancies.json", {"metadata": meta, "vacancies": records})
        export_markdown(dest / "vacancies.md", records, meta)
    else:
        print("Не найдено ни одной подходящей вакансии. JSON/MD не заменены; проверьте collection_audit.csv.", file=sys.stderr)
        return 2
    print(f"Включено {len(records)} уникальных вакансий; роли: {meta['role_counts']}; грейды: {meta['level_counts']}")
    if len(records) < int(config['min_sample']):
        print(f"ВНИМАНИЕ: минимум {config['min_sample']} ещё не достигнут. Добавьте карточки и повторите сбор.", file=sys.stderr)
    if status != "completed":
        return 2
    if args.online and len(records) < target:
        print("Онлайн-цель не достигнута в пределах настроенных лимитов.", file=sys.stderr)
        return 2
    return 0


def cli():
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        raise SystemExit(2)
