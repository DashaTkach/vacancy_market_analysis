"""Отдельная инициализация локальной базы SQLite."""
import argparse
import sqlite3
import sys
from pathlib import Path
from contextlib import closing

from vacancy_market.common import DB, ROOT
from vacancy_market.database import connect, check_schema


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=DB)
    a = p.parse_args(argv)
    a.db.parent.mkdir(parents=True, exist_ok=True)
    schema = ROOT / "sql" / "schema.sql"
    with closing(connect(a.db, require_exists=False)) as db:
        with db:
            db.executescript(schema.read_text(encoding="utf-8"))
            check_schema(db)
        n = db.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0]
    print(f"База готова: {a.db}; вакансий: {n}")
    return 0


def cli():
    try:
        raise SystemExit(main())
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(f"Ошибка БД: {exc}", file=sys.stderr)
        raise SystemExit(2)
