"""Сохранение открытых вручную карточек из отдельного сеанса браузера."""
import argparse
import csv
from html import escape
from itertools import zip_longest

from . import search
from .classification import employer_index, read_overrides
from .collection import evaluate
from .common import CONFIG, RAW, ROLES, canonical_url, read_json, utc_now, vacancy_id_from_url


def choose(rows, limit, skip=0):
    groups = {role: [] for role in ROLES}
    seen = set()
    for row in rows:
        key = row["vacancy_id"]
        if (row["status"] == "candidate" and row["role"] in groups
                and key.isascii() and key.isdigit() and key not in seen):
            groups[row["role"]].append(row)
            seen.add(key)
    ordered = [r for trio in zip_longest(*groups.values()) for r in trio if r]
    return {r["vacancy_id"]: r for r in ordered[skip:skip+limit]}


def render(queue):
    links = []
    for key, row in queue.items():
        links.append(f'<li><small>{escape(search.NAMES[row["role"]])} · {key}</small>'
                     f'<a target="_blank" rel="noopener noreferrer" href="{canonical_url(key)}">'
                     f'{escape(row["title"])}</a>{escape(row["employer"])}</li>')
    return """<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>Карточки HH</title><style>
    body{font:17px/1.5 system-ui;background:#f2f6f7;color:#142d40;max-width:740px;margin:5vh auto;padding:16px}
    ol{list-style:none;padding:0}li{background:white;border-radius:12px;padding:18px;margin:14px 0}
    a{display:block;color:#126856;font-size:19px;font-weight:600;margin:6px 0}
    small{color:#546774}</style><h1>Карточки HH</h1>
    <p>Откройте ссылки по очереди. Каждая откроется в новой вкладке.
    Оставьте карточки открытыми и дождитесь появления полного описания.
    Вернитесь в терминал PyCharm и нажмите Enter.</p>
    <p>Вход в аккаунт не нужен. При ограничении доступа остановите сбор клавишей q в терминале.</p>
    <ol>""" + "".join(links) + "</ol></html>"


def save(raw, url, row, directory, companies, overrides):
    key = row["vacancy_id"]
    if not url.startswith("https://") or vacancy_id_from_url(url) != key:
        return False, "адрес не совпадает"
    if len(raw) > 12_000_000:
        return False, "HTML превышает 12 МБ"
    path = directory / (key + ".html")
    record, audit = evaluate(raw, path.name, utc_now(), "saved_html", companies, overrides, url=url)
    if not record:
        return False, audit["reason"]
    if (record["employer_group"], record["role"]) != (row["group"], row["role"]):
        return False, "работодатель или роль расходятся с выдачей"
    try:
        with path.open("xb") as f:
            try:
                f.write(raw)
                f.flush()
            except BaseException:
                f.close()
                path.unlink(missing_ok=True)
                raise
    except FileExistsError:
        return False, "файл уже существует"
    return True, f'{path.name} · {record["title"]} · {len(record["description"])} символов'


def capture(context, queue, directory, companies, overrides, error):
    # После блокирующего input синхронизируем события открытия вкладок с браузером.
    if context.pages:
        context.pages[0].wait_for_timeout(100)
    for tab in context.pages:
        try:
            url = tab.url
            key = vacancy_id_from_url(url)
            if not key or key not in queue:
                continue
            raw = tab.content().encode("utf-8")
            if tab.url != url:
                continue
            ok, reason = save(raw, url, queue[key], directory, companies, overrides)
            print(key, "Сохранено" if ok else "Пропуск", reason)
            if ok:
                del queue[key]
        except (error, ValueError, RecursionError) as exc:
            print("Не удалось прочитать вкладку.", str(exc)[:160])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--skip", type=int, default=0, help="Пропустить N кандидатов в текущей очереди")
    parser.add_argument("--browser", choices=("msedge", "chrome", "chromium"), default="msedge")
    args = parser.parse_args()
    if args.skip < 0:
        parser.error("--skip должен быть неотрицательным")
    try:
        from playwright.sync_api import sync_playwright, Error
    except ImportError:
        print("Запустите через uv run --with playwright python scripts/hh_cards.py")
        return 2
    try:
        search.run()
        with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig", newline="") as f:
            queue = choose(csv.DictReader(f), args.limit, args.skip)
        if not queue:
            print("Нет новых кандидатов для выбранной позиции.")
            return 0
        companies = employer_index(read_json(CONFIG))
        overrides = read_overrides(CONFIG.parent / "overrides.csv")
        index = search.OUTPUT / "cards.html"
        index.write_text(render(queue), encoding="utf-8")
        count = len(queue)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=args.browser, headless=False)
            try:
                context = browser.new_context(accept_downloads=False)
                context.new_page().goto(index.resolve().as_uri())
                while queue:
                    command = input("Откройте карточки в новом окне. Enter — сохранить, q и Enter — выход. ")
                    if command.strip().lower() in {"q", "й"} or not browser.is_connected():
                        break
                    capture(context, queue, RAW, companies, overrides, Error)
                    if queue:
                        print("Ещё не сохранены", ", ".join(queue))
            finally:
                browser.close()
        print(f"Новых HTML {count - len(queue)} из {count}. Рабочая БД не изменена.")
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except (Error, OSError, ValueError, KeyError) as exc:
        print("Ошибка.", exc)
        print("Если Edge недоступен, попробуйте --browser chrome или сохраните HTML вручную.")
        return 1
