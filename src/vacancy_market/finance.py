"""Добор по финансовой тематике. Рабочая БД и предыдущий пилот не меняются."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from zipfile import ZIP_DEFLATED, ZipFile

from . import collection, search
from .common import CONFIG, OUT, RAW, read_json


def queries(config):
    """Ищем новые сочетания полей и продолжаем полные страницы прошлой выдачи."""
    def group(field, words):
        return "(" + " OR ".join(f'{field}:"{w}"' for w in words) + ")"

    domain = group("DESCRIPTION", ("финтех", "fintech", "банк", "банковский", "эквайринг",
                                   "кредитование", "платежи", "инвестиции"))
    company = group("COMPANY_NAME", ("банк", "Сбер", "Сбербанк", "ВТБ", "ПСБ", "Т-Банк",
                                     "Газпромбанк", "БКС", "Точка", "Совкомбанк", "Сравни"))
    plan = []
    texts = {}

    def add(code, label, text, page=0, size=100):
        params = dict(text=text, area=config["area"], period=config["period_days"],
                      items_on_page=size, order_by="publication_time", page=page)
        url = "https://hh.ru/search/vacancy?" + urlencode(params)
        plan.append((f"finance_{code}_{page+1:02}.html", f"{label} · стр. {page+1}", url))

    for role in ("product", "data", "business"):
        words = list(config["queries"][role])
        words += {"product": ["продакт-аналитик", "аналитик по продукту"],
                  "data": ["BI analyst"], "business": ["аналитик бизнес-процессов"]}[role]
        text = group("NAME", words) + " AND " + domain
        texts[role] = text
        add(role, search.NAMES[role] + " · финансы в описании", text)
    # Отдельный проход по банкам для общих заголовков. Роль по одному слову не присваиваем.
    for code, label, terms in [
        ("metrics", "Банки · эксперименты и метрики", ("A/B", "продуктовые метрики", "retention")),
        ("sql", "Банки · анализ данных", ("SQL", "Python", "дашборды")),
        ("process", "Банки · анализ процессов", ("BPMN", "бизнес-требования", "UML")),
    ]:
        add(code, label, 'NAME:"аналитик" AND ' + company + " AND " + group("DESCRIPTION", terms))
    for role, first in (("product", 2), ("data", 1), ("business", 0)):
        for page in range(first, first + 2):
            add("all_" + role, search.NAMES[role] + " · все компании",
                group("NAME", config["queries"][role]), page, 50)
    for page in range(1, max(1, int(config["pages_per_query"]))):
        for role in ("product", "data", "business"):
            add(role, search.NAMES[role] + " · финансы в описании",
                texts[role], page)
    for role, first in (("product", 2), ("data", 1), ("business", 0)):
        for page in range(first + 2, first + int(config["pages_per_query"])):
            add("all_" + role, search.NAMES[role] + " · все компании",
                group("NAME", config["queries"][role]), page, 50)
    return plan


def archive():
    """Пересчитать по фактически сохранённым карточкам. HTML в архив не попадает."""
    search.run()
    target = OUT / "audit_finance.zip"
    summary = read_json(search.OUTPUT / "summary.json")
    with TemporaryDirectory(dir=OUT) as tmp:
        folder = Path(tmp)
        if collection.main(["--input-dir", str(RAW), "--output-dir", str(folder),
                            "--config", str(CONFIG), "--overrides", str(CONFIG.parent / "overrides.csv")]):
            raise ValueError("Не удалось собрать новый архив")
        records = read_json(folder / "vacancies.json")["vacancies"]
        ids = {v["vacancy_id"] for v in records}
        if len(ids) != len(records) or len(ids) != summary["full_cards"]:
            raise ValueError("Число карточек изменилось во время сборки")
        temp = folder / target.name
        with ZipFile(temp, "w", ZIP_DEFLATED) as z:
            for path in (folder / "vacancies.json", search.OUTPUT / "candidates.csv", search.OUTPUT / "summary.json"):
                z.write(path, path.name)
            progress = OUT / "catalog_progress.json"
            if progress.is_file():
                z.write(progress, progress.name)
            review = []
            for item in sorted((OUT / "catalog_review").glob("*.json")):
                if item.stem.isascii() and item.stem.isdigit() and item.stem not in ids:
                    row = read_json(item)
                    if row["vacancy_id"] == item.stem:
                        review.append(row)
            if review:
                z.writestr("review_only.json", json.dumps(review, ensure_ascii=False, indent=2))
        temp.replace(target)
    if review:
        print(f"Отдельно на проверку {len(review)} карточек, в корпус не включены.")
    unique = len({" ".join(v["description"].casefold().split()) for v in records})
    print(f"Принято {len(ids)} ID, разных описаний {unique}. До минимума осталось "
          f"{max(0, read_json(CONFIG)['min_sample'] - unique)}.")
    print("Архив для проверки —", target)
