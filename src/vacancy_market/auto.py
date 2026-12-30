"""Последовательный сбор публичного HTML в отдельном окне Chrome."""
from __future__ import annotations

import argparse
import csv
import time
from urllib.parse import urlsplit, parse_qs
from urllib.robotparser import RobotFileParser

from . import cards, catalog, collection, finance, refill, search
from .classification import employer_index, read_overrides
from .common import CONFIG, RAW, OUT, read_json, write_json, canonical_url, vacancy_id_from_url, utc_now
from .online import AccessStopped, robots_wildcard_allows, same_host


class Browser:
    def __init__(self, page, delay):
        self.page = page
        self.delay = max(4, float(delay))
        self.last = 0
        url = "https://hh.ru/robots.txt"
        response = page.goto(url, wait_until="domcontentloaded", timeout=35000)
        if not response or response.status != 200 or page.url != url:
            raise AccessStopped("Не удалось получить robots.txt")
        self.raw = response.text()
        if "<html" in self.raw.lower() or "user-agent:" not in self.raw.lower():
            raise AccessStopped("Не удалось прочитать robots.txt")
        self.rules = RobotFileParser(url)
        self.rules.parse(self.raw.splitlines())
        self.agent = "VacancyMarketResearch"
        rate = self.rules.request_rate(self.agent)
        self.delay = max(self.delay, self.rules.crawl_delay(self.agent) or 0,
                         rate.seconds / rate.requests if rate and rate.requests else 0)
        self.last = time.monotonic()

    def allowed(self, url):
        return (same_host(url) and self.rules.can_fetch(self.agent, url)
                and robots_wildcard_allows(self.raw, self.agent, url))

    def check_restriction(self, url):
        key = vacancy_id_from_url(url)
        if not key or self.page.url != url:
            return
        body = " ".join(self.page.locator("body").inner_text(timeout=5000).casefold().split())
        if any(s in body for s in ("captcha", "капч", "проверка безопасности", "не робот",
                                   "вы человек", "слишком много запросов", "access denied")):
            raise AccessStopped("HH ограничил доступ")
        if "эта страница доступна не всем" in body and "войдите в личный кабинет" in body:
            raise catalog.RestrictedCard(key)

    def get(self, url):
        if not self.allowed(url):
            raise AccessStopped("robots.txt не разрешает сбор по пути " + urlsplit(url).path)
        time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        page = self.page
        response = page.goto(url, wait_until="domcontentloaded", timeout=40000)
        if not response:
            raise AccessStopped("Нет ответа страницы")
        if response.status in (404, 410) and (vacancy_id_from_url(url) or url.startswith(catalog.ROOT)):
            return None
        if response.status == 403:
            self.check_restriction(url)
        if response.status != 200:
            raise AccessStopped(f"HH ответил HTTP {response.status}")
        for wait in (1600, 2200, 3000):
            page.wait_for_timeout(wait)
            current = page.url
            if (not self.allowed(current) or any(t in urlsplit(current).path.lower()
                    for t in ("captcha", "/account/", "/login", "/auth/"))):
                raise AccessStopped("Переход на проверку доступа или другой адрес")
            html = page.content()
            if any(t in html.casefold() for t in ('data-qa="captcha', 'name="captcha',
                    'подтвердите, что вы не робот', 'подтвердите, что вы человек',
                    'проверка безопасности</', 'access denied</', '<title>captcha', 'слишком много запросов</')):
                raise AccessStopped("HH ограничил доступ")
            if vacancy_id_from_url(url):
                if vacancy_id_from_url(current) != vacancy_id_from_url(url):
                    raise AccessStopped("Изменился адрес карточки")
                if 'data-qa="vacancy-description"' in html or 'application/ld+json' in html and 'JobPosting' in html:
                    break
            elif url.startswith(catalog.ROOT):
                if urlsplit(current).path.rstrip("/") != urlsplit(url).path.rstrip("/"):
                    raise AccessStopped("Изменился адрес каталога")
                if '/vacancy/' in html:
                    break
            else:
                if refill.query_key(current) != refill.query_key(url):
                    raise AccessStopped("Изменились параметры выдачи")
                if '/vacancy/' in html or 'HH-Lux-InitialState' in html:
                    break
        if vacancy_id_from_url(url) and 'vacancy-description' not in html and 'JobPosting' not in html:
            self.check_restriction(url)
        return html


def run(fetch, config, target, records, rows):
    companies = employer_index(config)
    overrides = read_overrides(CONFIG.parent / "overrides.csv")
    saved = {v["vacancy_id"]: v for v in records}
    texts = {" ".join(v["description"].casefold().split()) for v in records}
    known = {r["vacancy_id"] for r in rows} | saved.keys()
    log = OUT / "auto_progress.json"
    previous = read_json(log) if log.exists() else {}
    skipped = previous.get("skipped", {})
    finished = set(previous.get("empty", []))
    attempts = 0
    limit = int(config["max_detail_requests"])

    def checkpoint():
        write_json(log, {"unique": len(texts), "target": target, "skipped": skipped,
                         "empty": sorted(finished), "updated": utc_now()})

    def process(batch):
        nonlocal attempts
        for key, row in cards.choose(batch, None).items():
            if len(texts) >= target or attempts >= limit:
                return
            if key in saved or key in skipped or (RAW / (key + ".html")).exists():
                continue
            url = canonical_url(key)
            attempts += 1
            html = fetch(url)
            if html is None:
                skipped[key] = "404/410"
            else:
                raw = html.encode("utf-8")
                if len(raw) > 12_000_000:
                    print(key, "Слишком большая карточка")
                    continue
                record, audit = collection.evaluate(raw, key + ".html", utc_now(), "saved_html",
                                                    companies, overrides, url=url)
                if not record:
                    print(key, audit["reason"], flush=True)
                    if audit["status"] == "excluded":
                        skipped[key] = audit["reason"]
                    else:
                        raise AccessStopped("Не распознана карточка. Проверьте разметку или доступ.")
                else:
                    text = " ".join(record["description"].casefold().split())
                    if text in texts:
                        skipped[key] = "exact_description_duplicate"
                    else:
                        ok, message = cards.save(raw, url, row, RAW, companies, overrides)
                        if ok:
                            texts.add(text)
                            saved[key] = record
                        else:
                            skipped[key] = message
                        print(f"[{len(texts)}/{target}] {message}", flush=True)
            checkpoint()

    process(rows)
    exhausted = set()
    for name, label, url in finance.queries(config):
        if len(texts) >= target or attempts >= limit:
            break
        series = name.rsplit("_", 1)[0]
        if series in exhausted:
            continue
        if name in finished:
            exhausted.add(series)
            continue
        path = search.SOURCE / name
        if path.exists():
            original = collection.decode_html(path.read_bytes())
            count = len(search.parse_list(original)[0])
            if count < int(parse_qs(urlsplit(url).query)["items_on_page"][0]) and "pager-next" not in original:
                exhausted.add(series)
            continue
        print(label, flush=True)
        html = fetch(url)
        if not html:
            raise AccessStopped("Нет HTML выдачи")
        if len(html.encode("utf-8")) > search.MAX_BYTES:
            print("Пропуск слишком большой страницы", name)
            continue
        batch, state = search.parse_list(html)
        if state == "no_results_or_unknown_markup" and any(w in html.lower() for w in
                ("ничего не найдено", "ничего не нашлось", "не найдено вакансий", "нет подходящих вакансий",
                 "ничего не нашли", "вакансии не найдены", "не дали результатов")):
            finished.add(name)
            exhausted.add(series)
            checkpoint()
            continue
        if state != "ok" or not batch:
            raise AccessStopped("Не удалось разобрать выдачу — " + state)
        ok, info = refill.store_page(search.SOURCE, name, html)
        if not ok:
            raise AccessStopped(info)
        fresh = []
        for key, row in batch.items():
            if key in known:
                continue
            known.add(key)
            row["status"], row["reason"] = search.candidate_status(row, companies, saved, {}, overrides)
            if row["status"] == "candidate":
                fresh.append(row)
        print(f"{info} · новых кандидатов {len(fresh)}", flush=True)
        process(fresh)
        if len(batch) < int(parse_qs(urlsplit(url).query)["items_on_page"][0]) and "pager-next" not in html:
            exhausted.add(series)
    checkpoint()
    print("Цель достигнута." if len(texts) >= target else "Исчерпан план поиска или лимит карточек.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, default=100)
    parser.add_argument("--catalog", action="store_true", help="Прямые ссылки и доступные каталоги профессий")
    parser.add_argument("--archive-only", action="store_true", help="Обновить ZIP без запуска Chrome")
    args = parser.parse_args(argv)
    if args.target < 1:
        parser.error("--target должен быть положительным")
    try:
        if args.archive_only:
            finance.archive()
            return 0
        from playwright.sync_api import sync_playwright, Error
        config = read_json(CONFIG)
        RAW.mkdir(parents=True, exist_ok=True)
        search.run()
        records = collection.collect_offline(RAW, employer_index(config),
                    read_overrides(CONFIG.parent / "overrides.csv"))[0]
        with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        n = len({" ".join(v["description"].casefold().split()) for v in records})
        print(f"На старте {n}/{args.target} разных описаний", flush=True)
        if n >= args.target:
            finance.archive()
            return 0
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=False)
                try:
                    page = browser.new_context(accept_downloads=False).new_page()
                    client = Browser(page, config["delay_seconds"])
                    if args.catalog or not client.allowed(finance.queries(config)[0][2]):
                        print("Использую прямые ссылки и разрешённые каталоги без /search/vacancy.")
                        catalog.collect(client, CONFIG, RAW, OUT, args.target, records, rows)
                    else:
                        run(client.get, config, args.target, records, rows)
                finally:
                    browser.close()
        except (Error, AccessStopped, KeyboardInterrupt) as exc:
            print("Сбор остановлен.", str(exc)[:240] or "Прерван пользователем.")
            return 1
        finally:
            finance.archive()
        return 0
    except (ImportError, OSError, ValueError, KeyError) as exc:
        print("Ошибка —", str(exc)[:240])
        return 2
