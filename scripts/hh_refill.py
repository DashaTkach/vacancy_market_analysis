"""Запуск из корня проекта через uv run --with playwright python scripts/hh_refill.py"""
from vacancy_market.refill import main

if __name__ == "__main__":
    raise SystemExit(main())
