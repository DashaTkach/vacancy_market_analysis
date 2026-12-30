"""Обновление рынка HH и исторические срезы. Запуск из корня проекта."""
from __future__ import annotations

import argparse
import csv
import hashlib
import re
import sqlite3
import sys
import uuid
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from . import analysis, market_sources, snapshot
from .classification import employer_index, read_overrides
from .common import CONFIG, DB, OUT, SKILLS, read_json, utc_now, write_csv, write_json
from .database import check_schema
from .market_merge import merge
from .online import AccessStopped

HISTORY = OUT / "market" / "history"
SEED = OUT / "audit" / "100" / "vacancies.json"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_db(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def check_run(name):
    if not isinstance(name, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", name):
        raise ValueError("Неверное имя среза")
    return HISTORY / name


def current_run():
    if not DB.exists():
        return None
    with closing(read_db(DB)) as db:
        check_schema(db)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "market_run" not in tables:
            return None
        row = db.execute("SELECT name, digest FROM market_run").fetchone()
        if not row:
            raise ValueError("Повреждён указатель на последний срез")
        name, expected = row
        folder = check_run(name)
        actual = db.execute("SELECT corpus_sha256 FROM corpus_meta WHERE id=1").fetchone()
        if not actual or actual[0] != expected or digest(folder / "vacancies.json") != expected:
            raise ValueError("Рабочая БД и история разошлись. Проверьте последний импорт.")
        with closing(read_db(folder / "vacancies.sqlite")) as saved:
            for sql in ("SELECT * FROM vacancies ORDER BY vacancy_id",
                        "SELECT * FROM vacancy_tags ORDER BY vacancy_id,tag_key"):
                if db.execute(sql).fetchall() != saved.execute(sql).fetchall():
                    raise ValueError("База изменена вне обновления. Сверьте её с последним срезом.")
    return folder


@contextmanager
def locked():
    HISTORY.mkdir(parents=True, exist_ok=True)
    # Блокировка SQLite освобождается и при аварийном завершении процесса.
    with closing(sqlite3.connect(HISTORY.parent / "writer.sqlite", timeout=0)) as guard:
        try:
            guard.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("Обновление уже выполняется или папка недоступна") from exc
        yield


def profile(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {(r["level"], r["skill_id"]): r for r in csv.DictReader(stream)}


def deltas(previous, folder):
    name = "analysis/profile_by_level.csv"
    a, b = profile(previous / name), profile(folder / name)
    rows = []
    for key, row in b.items():
        old = a.get(key)
        if not old:
            continue
        n0, n1 = int(old["n_vacancies"]), int(row["n_vacancies"])
        k0, k1 = int(old["n_with_skill"]), int(row["n_with_skill"])
        if not n0 and not n1:
            continue
        rows.append(dict(level=key[0], skill_id=key[1], skill=row["skill"], category=row["category"],
                         previous_count=k0, previous_n=n0, previous_pct=old["share_pct"],
                         current_count=k1, current_n=n1, current_pct=row["share_pct"],
                         delta_pp=round(100*(k1/n1 - k0/n0), 2) if n0 and n1 else ""))
    if rows:
        write_csv(folder / "skill_changes.csv", rows[0], rows)


def transfer(source, destination):
    def on_progress(status, remaining, total):
        if status in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise ValueError("SQLite занята. Закройте редактор базы и повторите запуск.")
    with closing(read_db(source)) as src, closing(sqlite3.connect(destination, timeout=1)) as dest:
        src.backup(dest, progress=on_progress)


def publish(folder, previous):
    # Не подменяем файл через rename поверх открытой базы на Windows.
    if current_run() != previous:
        raise ValueError("За время расчёта рабочая БД изменилась")
    if DB.is_file() and previous is None:
        with closing(read_db(DB)) as conn:
            known = {"schema_info", "corpus_meta", "vacancies", "vacancy_tags"}
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables != known or conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Нестандартная или повреждённая рабочая БД. Проверьте её перед инициализацией.")
        backup = HISTORY.parent / f"before-{folder.name}.sqlite"
        transfer(DB, backup)
        print("Копия прежней рабочей базы —", backup)
    transfer(folder / "vacancies.sqlite", DB)


def save(records, inactive, events, mode, previous):
    name = utc_now()[:19].replace("-", "").replace(":", "") + "Z-" + uuid.uuid4().hex[:12]
    folder = check_run(name)
    rows = [records[k] for k in sorted(records)]
    extra = {v["vacancy_id"] for v in rows if v["manual_reason"].startswith("Расширенная выборка.")}
    counts = dict(Counter(events.values()))
    with TemporaryDirectory(dir=HISTORY.parent) as temp:
        stage = Path(temp) / "snapshot"
        db = snapshot.export_sample(stage, rows, extra)
        summary = analysis.analyze(db, SKILLS, stage / "analysis")
        if summary["n_vacancies"] != len(rows):
            raise ValueError("Расхождение численности среза и профиля")
        info = dict(name=name, created_at=utc_now(), previous=previous.name if previous else None,
                    mode=mode, total=len(rows), additional=len(extra), counts=counts, inactive=inactive,
                    dictionary_sha256=summary["dictionary_sha256"], corpus_sha256=summary["corpus_sha256"])
        write_json(stage / "run.json", info)
        write_csv(stage / "changes.csv", ("vacancy_id", "event", "in_sample"),
                  (dict(vacancy_id=k, event=events[k], in_sample=int(k in records)) for k in sorted(events)))
        if previous:
            deltas(previous, stage)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE market_run(name TEXT NOT NULL, digest TEXT NOT NULL)")
            conn.execute("INSERT INTO market_run VALUES (?, ?)", (name, info["corpus_sha256"]))
        stage.rename(folder)
        # Только рабочая SQLite указывает на опубликованную цепочку. Сбой до
        # завершения backup оставляет читателям прежнюю транзакцию.
        try:
            publish(folder, previous)
        except Exception:
            folder.rename(stage)
            raise
    print(f"Вакансий {len(rows)}, из них дополнительных {len(extra)}. События {counts}")
    if not summary["minimum_met"]:
        print("Предупреждение. Новый срез меньше 100. Исходная учебная выборка сохранена.")
    print("Срез и аналитика —", folder)
    return folder


def initialize(seed):
    rows = read_json(seed)["vacancies"]
    snapshot.validate_unique(rows)
    if snapshot.fingerprint(rows) != snapshot.FINAL:
        raise ValueError("Не совпадает с проверенным срезом № 14. Проверьте путь к vacancies.json.")
    data = {v["vacancy_id"]: v for v in rows}
    return save(data, {}, dict.fromkeys(data, "baseline"), "audit", None)


def history(folder):
    visited = set()
    while folder:
        if folder in visited:
            raise ValueError("Повреждена цепочка срезов")
        visited.add(folder)
        meta = read_json(folder / "run.json")
        print(folder.name, meta["mode"], "вакансий", meta["total"], meta["counts"])
        folder = check_run(meta["previous"]) if meta["previous"] else None


def update(args):
    with locked():
        previous = current_run()
        if args.history:
            if not previous:
                raise ValueError("Сначала выполните --init")
            history(previous)
            return
        if args.init:
            if previous:
                print("Уже инициализировано. Последний срез —", previous)
            else:
                initialize(args.seed)
            return
        if not previous:
            raise ValueError("Сначала выполните uv run python scripts/update_market.py --init")
        old = read_json(previous / "run.json")
        current = {v["vacancy_id"]: v for v in read_json(previous / "vacancies.json")["vacancies"]}
        config = read_json(CONFIG)
        companies = employer_index(config)
        overrides = read_overrides(CONFIG.parent / "overrides.csv")
        for key, decision in snapshot.decisions().items():
            if decision["decision"] == "exclude":
                overrides.setdefault(key, dict(decision="exclude", reason=decision["reason"]))
        if args.input_dir:
            mode = "local"
            observations, unavailable = market_sources.local(args.input_dir)
        else:
            mode = "online"
            observations, unavailable = market_sources.online(
                current, companies, overrides, config, min(args.pages, int(config["pages_per_query"])),
                min(args.limit, int(config["max_detail_requests"])))
        data, inactive, events = merge(
            current, old["inactive"], observations, unavailable, companies, overrides,
            int(config["period_days"]), as_of=utc_now() if mode == "online" else None)
        if data == current and inactive == old["inactive"] and digest(SKILLS) == old["dictionary_sha256"]:
            print("Нет изменений. Новый срез не создан.", dict(Counter(events.values())))
            return
        save(data, inactive, events, mode, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help="Первый срез из проверенного аудита")
    mode.add_argument("--online", action="store_true", help="Обновление через Chrome (по умолчанию)")
    mode.add_argument("--history", action="store_true", help="Список срезов от нового к старым")
    mode.add_argument("--input-dir", type=Path, help="Сохранённые HTML вместо доступа к HH")
    parser.add_argument("--seed", type=Path, help="Файл 100/vacancies.json для --init")
    parser.add_argument("--limit", type=int, default=150, help="Лимит запросов карточек")
    parser.add_argument("--pages", type=int, default=1, help="Страниц на каждый из трёх каталогов")
    args = parser.parse_args(argv)
    if args.seed and not args.init:
        parser.error("--seed требует --init")
    args.seed = args.seed or SEED
    if args.limit < 1 or args.pages < 1:
        parser.error("Лимиты должны быть положительными")
    try:
        update(args)
    except (OSError, sqlite3.Error, AccessStopped, KeyError, ValueError, TypeError, RecursionError) as exc:
        print("Обновление остановлено.", exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Остановлено пользователем. Проверьте последний срез через --history.", file=sys.stderr)
        return 130
    return 0
