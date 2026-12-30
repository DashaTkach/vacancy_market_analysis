"""Новые наблюдения HH из HTML. Старые каталоги и журнал добора не используются."""
from __future__ import annotations

import hashlib
import re
from collections import deque
from datetime import datetime, timezone

from . import auto, catalog, collection, search
from .common import canonical_url, utc_now, vacancy_id_from_url
from .html_parser import ParseError, Tree, page_ids, parse_vacancy
from .online import AccessStopped

# По одному каталогу каждой роли до перехода к следующим страницам.
SECTIONS = ("biznes_analitik", "produktovyj-analitik", "analitik-dannyh")


def instant(text):
    date = datetime.fromisoformat(text)
    if date.tzinfo is None:
        raise ValueError(f"Время наблюдения без часового пояса — {text}")
    return date.astimezone(timezone.utc)


def observation(raw, name, captured, url="", key=""):
    if len(raw) > 12_000_000:
        raise ValueError(f"Карточка больше 12 МБ — {name}")
    html = collection.decode_html(raw)
    try:
        row = parse_vacancy(html, url=url, filename_id=key)
    except ParseError:
        # HH иногда убирает описание в архиве. Одной фразы в произвольном
        # тексте недостаточно. Требуются canonical/og:url и маркер самой карточки.
        nodes = list(Tree(html).root.walk())
        ids = page_ids(nodes)
        archived = any(n.attrs.get("data-qa") in {"vacancy-archive", "vacancy-archived"}
                       for n in nodes)
        if not archived or len(ids) != 1:
            raise
        found = next(iter(ids))
        if (key and key != found) or (url and vacancy_id_from_url(url) != found):
            raise
        row = dict(vacancy_id=found, archived=True)
    row.update(captured_at=captured, source_kind="saved_html", source_file=name,
               source_sha256=hashlib.sha256(raw).hexdigest(), search_query="")
    return row


def local(directory):
    if not directory.is_dir():
        raise ValueError(f"Нет папки с карточками — {directory}")
    manifest = collection.load_manifest(directory)
    latest = {}
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".htm", ".html"}:
            continue
        name = path.relative_to(directory).as_posix()
        stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        url, captured = manifest.get(name, ("", stamp))
        if path.stat().st_size > 12_000_000:
            raise ValueError(f"Карточка больше 12 МБ — {name}")
        match = re.fullmatch(r"(?:vacancy[_-])?(\d+)", path.stem)
        row = observation(path.read_bytes(), name, captured, url, match[1] if match else "")
        key = row["vacancy_id"]
        old = latest.get(key)
        if old:
            delta = instant(captured) - instant(old["captured_at"])
            if not delta and row["source_sha256"] != old["source_sha256"]:
                raise ValueError(f"Два разных HTML одной даты — {key}")
            if delta.total_seconds() <= 0:
                continue
        latest[key] = row
    if not latest:
        raise ValueError("Нет полных HTML-карточек для обновления")
    return latest, {}


def collect(client, current, companies, overrides, pages, limit):
    """Читаем свежую выдачу. Не используем отсутствие в каталоге как признак закрытия."""
    plan = deque((catalog.ROOT + slug, 1) for slug in SECTIONS)
    candidates, unavailable = {}, {}
    while plan:
        url, depth = plan.popleft()
        if not client.allowed(url):
            raise AccessStopped("robots.txt не разрешает доступ к каталогу " + url)
        print(f"Читаю каталог {url.split('?')[0]} · стр. {depth}", flush=True)
        html = client.get(url)
        if not html or len(html.encode("utf-8")) > search.MAX_BYTES:
            raise AccessStopped("Нет доступной страницы каталога")
        batch, state = search.parse_list(html)
        if state != "ok":
            raise AccessStopped(f"Не распознан каталог HH — {state}")
        for key, row in batch.items():
            status, _ = search.candidate_status(row, companies, current, {}, overrides)
            if status == "candidate":
                candidates.setdefault(key, (row["group"], row["role"]))
        if depth < pages and (link := catalog.next_page(url, html)):
            plan.append((link, depth + 1))

    # При малом лимите чередуем новые ID с самыми старыми наблюдениями.
    old = deque(sorted(current, key=lambda k: (instant(current[k]["captured_at"]), k)))
    new = deque(candidates)
    result = {}
    for pos in range(limit):
        if not (old or new):
            break
        queue = new if new and (not old or pos % 2 == 0) else old
        key = queue.popleft()
        url = canonical_url(key)
        if not client.allowed(url):
            raise AccessStopped("robots.txt не разрешает доступ к карточке")
        print(f"[{pos+1}/{limit}] HH {key}", flush=True)
        try:
            html = client.get(url)
        except catalog.RestrictedCard:
            # HH явно пометил эту конкретную карточку как доступную только после входа.
            unavailable[key] = "restricted"
            continue
        if html is None:
            unavailable[key] = "http_404_or_410"
            continue
        row = observation(html.encode("utf-8"), key + ".html", utc_now(), url, key)
        if key in candidates:
            row["_expected"] = candidates[key]
        result[key] = row
    if not result:
        raise AccessStopped("Нет подтверждённых наблюдений. База сохранена.")
    return result, unavailable


def online(current, companies, overrides, config, pages, limit):
    try:
        from playwright.sync_api import sync_playwright, Error
    except ImportError as exc:
        raise ValueError("Для Chrome — uv run --with playwright python scripts/update_market.py") from exc
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=False)
            try:
                page = browser.new_context(accept_downloads=False).new_page()
                client = auto.Browser(page, config["delay_seconds"])
                return collect(client, current, companies, overrides, pages, limit)
            finally:
                browser.close()
    except Error as exc:
        raise AccessStopped(f"Сбор в Chrome прерван — {str(exc)[:180]}") from exc
