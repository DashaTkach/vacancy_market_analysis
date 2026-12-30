"""Один сеанс Chrome для сохранения открытых пользователем выдач и карточек."""
from __future__ import annotations

import csv
from collections import Counter
from html import escape
from urllib.parse import parse_qs, urlsplit

from . import cards, search
from .classification import employer_index, read_overrides
from .common import CONFIG, RAW, read_json


def query_key(url):
    """Связываем вкладку с запросом, а не с очередностью открывания вкладок."""
    u = urlsplit(url)
    if (u.scheme != "https" or not (u.hostname == "hh.ru" or (u.hostname or "").endswith(".hh.ru"))
            or u.path.rstrip("/") != "/search/vacancy"):
        return None
    params = parse_qs(u.query)
    text = params.get("text", [""])[0]
    if not text:
        return None
    return (" ".join(text.split()), params.get("page", ["0"])[0])


def store_page(directory, name, html):
    raw = html.encode("utf-8")
    if len(raw) > search.MAX_BYTES:
        return False, "Превышен размер HTML"
    rows, state = search.parse_list(html)
    if state != "ok" or not rows:
        return False, state
    if not any(r["title"] and r["employer"] for r in rows.values()):
        return False, "Нет пар должность / работодатель"
    path = directory / name
    try:
        with path.open("xb") as stream:
            try:
                stream.write(raw)
                stream.flush()
            except BaseException:
                stream.close()
                path.unlink(missing_ok=True)
                raise
    except FileExistsError:
        return False, "Файл уже существует"
    return True, f"Сохранено · ссылок {len(rows)}"


def render(plan, folder):
    lines = []
    for i, (name, title, url) in enumerate(plan):
        done = (folder / name).exists()
        label = escape(title) if done else search.link(url, title)
        note = "Файл уже есть" if done else "Открыть в новой вкладке"
        lines.append(f'<li id="row{i}">{label}<small id="msg{i}">{note}</small></li>')
    return """<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>Добор выборки</title><style>
    body{max-width:780px;font:16px/1.5 system-ui;color:#183149;background:#f4f7fa;margin:auto;padding:20px}
    h1{margin-bottom:4px}ol{padding:0;list-style:none}li{padding:12px 18px;background:white;
    margin:8px 0;border-radius:10px;border-left:4px solid #cfdae2}small{display:block;color:#4f6270}
    a{color:#056052;font-weight:650}li.saved{border-color:#268574;background:#e6f5ee}
    nav{position:sticky;bottom:0;padding:16px 0;background:#f4f7fa}
    nav a{display:inline-block;background:#086455;color:white;text-decoration:none;padding:10px 24px;border-radius:8px}
    </style><h1>Добор выборки</h1>
    <p>Открывайте запросы по одному или через Ctrl + клик. Скрипт сам сохраняет выдачу и закрывает
    прочитанные вкладки. Оставьте эту страницу открытой.</p>
    <p>Пустые выдачи можно пропустить. Если появилась проверка доступа, остановите сеанс.
    Не входите в аккаунт.</p><ol>""" + "".join(lines) + """</ol>
    <nav><a href="#cards">Перейти к карточкам →</a>
    <small>Дождитесь сохранения открытых страниц. Нажмите, чтобы завершить поиск досрочно.</small></nav></html>"""


def mark(index, i, message, ok):
    index.evaluate("""([i,msg,ok]) => {
        const row = document.getElementById('row'+i);
        if (!row) return;
        document.getElementById('msg'+i).textContent = msg;
        if (ok) {
            row.classList.add('saved');
            const a = row.querySelector('a');
            if (a) a.replaceWith(a.textContent);
        }
    }""", [i, message, ok])


def take_snapshot(tab, url):
    tab.wait_for_load_state("domcontentloaded", timeout=25000)
    # Даём странице завершить отрисовку, включая встроенные данные HH.
    for delay in (1600, 2000, 2500):
        tab.wait_for_timeout(delay)
        if tab.is_closed() or tab.url != url:
            return None
        html = tab.content()
        if ("/vacancy/" in html or "HH-Lux-InitialState" in html or "captcha" in html.lower()):
            if len(html.encode("utf-8")) > search.MAX_BYTES:
                return html
            rows, state = search.parse_list(html)
            if state == "access_check" or any(r["employer"] for r in rows.values()):
                break
    return html if not tab.is_closed() and tab.url == url else None


def watch_search(index, plan, folder, error):
    origin = index.url
    pending = {query_key(url): (i, name) for i, (name, _, url) in enumerate(plan)
               if not (folder / name).exists()}
    handled = {}
    while pending and not index.is_closed():
        index.wait_for_timeout(300)
        if index.url == origin + "#cards":
            return True
        if index.url != origin:
            return False
        for tab in index.context.pages:
            if tab == index or tab.is_closed():
                continue
            url = tab.url
            if handled.get(tab) == url or url == "about:blank":
                continue
            handled[tab] = url
            if any(term in urlsplit(url).path.lower() for term in ("captcha", "/account/login")):
                print("Проверка доступа. Сеанс остановлен.")
                return False
            key = query_key(url)
            if key not in pending:
                print("Вкладка не соответствует ожидающему запросу. Снимок пропущен.", flush=True)
                continue
            i, name = pending[key]
            try:
                html = take_snapshot(tab, url)
                if html is None:
                    continue
                ok, info = store_page(folder, name, html)
            except (error, ValueError, RecursionError, AssertionError) as exc:
                ok, info = False, "Ошибка чтения " + type(exc).__name__
            print(name, info, flush=True)
            if info == "access_check":
                print("Проверка доступа. Сеанс остановлен.")
                return False
            if index.is_closed():
                return False
            if ok:
                del pending[key]
                mark(index, i, info, True)
                if not tab.is_closed() and tab.url == url:
                    tab.close()
            else:
                msg = ("Нет ссылок или неизвестная разметка" if info == "no_results_or_unknown_markup" else info)
                mark(index, i, msg + " · пропустите или откройте ссылку повторно", False)
        handled = {page: url for page, url in handled.items() if not page.is_closed()}
    return not index.is_closed()


def run_session(index, error):
    config = read_json(CONFIG)
    plan = search.extra_queries(config)
    search.SOURCE.mkdir(parents=True, exist_ok=True)
    search.OUTPUT.mkdir(parents=True, exist_ok=True)
    start = search.OUTPUT / "refill.html"
    start.write_text(render(plan, search.SOURCE), encoding="utf-8")
    index.goto(start.resolve().as_uri())
    if not watch_search(index, plan, search.SOURCE, error):
        return
    print("Пересчитываю очередь по всем сохранённым страницам…", flush=True)
    search.run()
    with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig", newline="") as stream:
        queue = cards.choose(csv.DictReader(stream), None)
    if not queue:
        print("Новых кандидатов нет. Проверьте раздел ручного отбора в отчёте.")
        return
    total = len(queue)
    print("Новых кандидатов", total, dict(Counter(r["role"] for r in queue.values())), flush=True)
    path = search.OUTPUT / "cards.html"
    path.write_text(cards.render(queue, True), encoding="utf-8")
    index.goto(path.resolve().as_uri())
    index.bring_to_front()
    companies = employer_index(config)
    overrides = read_overrides(CONFIG.parent / "overrides.csv")
    cards.watch(index, queue, RAW, companies, overrides, error)
    print(f"Сохранено новых карточек {total - len(queue)} из {total}. Рабочая БД не изменена.")


def main():
    try:
        from playwright.sync_api import sync_playwright, Error
    except ImportError:
        print("uv run --with playwright python scripts/hh_refill.py")
        return 2
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=False)
            try:
                page = browser.new_context(accept_downloads=False).new_page()
                run_session(page, Error)
            finally:
                browser.close()
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except (Error, OSError, ValueError, KeyError) as exc:
        print("Сеанс прерван. Сохранённые файлы остались на диске.", str(exc)[:180])
        return 1
