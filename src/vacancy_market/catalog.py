"""Добор из публичных каталогов HH и предварительно просмотренных ссылок.

Каждый адрес проходит проверку robots.txt. Поисковые URL не используются.
Идентификаторы служат только для навигации. Решение принимается по карточке.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, deque
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlsplit

from . import cards, collection, search
from .classification import employer_index, employer_key, read_overrides
from .common import canonical_url, normalize, read_json, utc_now, write_json
from .html_parser import parse_vacancy, Tree
from .online import AccessStopped, same_host

class RestrictedCard(AccessStopped):
    """На конкретной карточке HH явно указал ограничение видимости."""


# Отобраны при просмотре открытых страниц. Наличие ссылки не гарантирует,
# что карточка всё ещё активна. Перепроверяем компанию и роль по HTML.
SOURCES = {
    "140549697": ("data-analyst", "Займиго", "data"),
    "140002418": ("glavnyj-biznes-analitik", "Eqvanta", "business"),
    "135600960": ("analitik_sql/ot_pryamih_rabotodateley", "Сравни", "data"),
    "135461521": ("biznes-analitik-it/ot_pryamih_rabotodateley", "Т-Банк", "business"),
    "136073102": ("biznes-analitik-it/ot_pryamih_rabotodateley", "ВТБ", "business"),
    "135836115": ("analitik-bi/ot_pryamih_rabotodateley", "Альфа-Деньги", "business"),
    "140627892": ("biznes-analitik-it", "", ""),
    "140013970": ("mladshij-biznes-analitik", "", ""),
}

ROOT = "https://hh.ru/vacancies/"
PAGES = (
    "analitik-bi/ot_pryamih_rabotodateley", "biznes-analitik-it/ot_pryamih_rabotodateley",
    "analitik_sql/ot_pryamih_rabotodateley", "mladshij-analitik", "starshij-analitik",
    "analitik-dwh", "analitik-hranilischa-dannyh", "biznes_analitik/udalennaya_rabota",
    "biznes_analitik/za_poslednie_tri_dnya", "produktovyj-analitik/ot_pryamih_rabotodateley",
    "analitik-dannyh/ot_pryamih_rabotodateley", "produktovyj-analitik/polnaya_zanyatost",
    "analitik/sber", "data-analyst", "product-analyst", "analitik-biznes-protsessov",
    "produktovyj-analitik", "analitik-dannyh", "biznes_analitik", "analitik-bi",
    "glavnyj-biznes-analitik", "biznes-analitik-it", "mladshij-biznes-analitik",
    "starshij-biznes-analitik", "veduschij-biznes-analitik", "analitik_sql",
    "analitik-dannyh/udalennaya_rabota", "produktovyj-analitik/udalennaya_rabota",
)
# Ознакомительные карточки HR-подразделений не подтверждают отрасль автоматически.
REVIEW_EMPLOYERS = {"сберспасибо", "сбер2b. аналитика", "сбер2b", "домклик", "сберлизинг",
                    "росагролизинг", "finstar financial group", "avo.uz", "kascapital"}


def review_reason(row):
    """Спорные названия и смешанные направления проверяются отдельно от корпуса."""
    title = normalize(row["title"])
    reason = row["reason"]
    if row["status"] == "review" and row["role"] and reason == "employer_not_confirmed":
        if (employer_key(row["employer"]) in {"а7-агент", "финансовый дом солид", "тбсс", "матчинг гэлакси",
                "бизнесматика", "комита цифровые технологии", "гк орбита", "b2box", "атол, группа компаний"}
                or re.search(r"кредитован|банк[еау]?\b|антифрод|финансовых данных|инвестици|платеж", title)):
            return "verify_finance"
    if row["group"] and reason == "role_not_in_scope" and re.search(
            r"crm-аналитик|people analytics|антифрод-аналитик|операционная отчетность|по ценообразованию"
            r"|аналитика по расходам|портфельный аналитик \(транзакц|fullstack аналитик|it-аналитик"
            r"|системный аналитик \(банковские продукты|развитие внешнеэкономического", title):
        return "verify_duties"
    if row["status"] == "review":
        if row["group"] and reason in {"second_position", "hybrid_title", "ambiguous_title",
                                      "missing_title_or_conflicting_records"}:
            return reason
        if reason == "employer_not_confirmed" and row["role"]:
            key = employer_key(row["employer"])
            if (key in REVIEW_EMPLOYERS or re.search(r"банк\b|\b(?:мкк|мфк|fintech|финтех|bank|pay)\b", key)
                    or re.search(r"финансовые продукты|банковский шопинг|\b(?:финтех|fintech)\b", title)):
                return reason
    if row["group"] and reason == "role_not_in_scope" and re.match(
            r"^(?:(?:младший|старший|ведущий|главный|junior|middle|senior) )?"
            r"(?:аналитик(?:$| \(| (?:качества данных|процессных данных|bigdata|по данным|в команду|sql|bi))"
            r"|специалист по анализу данных|аналитик[- ]исследователь)", title):
        return "verify_duties"
    return ""


def related(records, raw_dir, known, companies, saved, overrides):
    """Только блоки рекомендаций с явными ID, заголовком и компанией."""
    result = {}
    root = raw_dir.resolve()
    for item in records:
        name = item.get("source_file", "")
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > 12_000_000:
            continue
        try:
            html = collection.decode_html(path.read_bytes())
            for key, title, company, _, _ in search.from_dom(Tree(html).root.walk()):
                if not title or not company or key in known:
                    continue
                row = dict(vacancy_id=key, title=title, employer=company,
                           source_page="related:" + item["vacancy_id"])
                if key in result:
                    old = result[key]
                    if (normalize(old["title"]) != normalize(title)
                            or employer_key(old["employer"]) != employer_key(company)):
                        old["conflict"] = True
                else:
                    result[key] = row
        except (OSError, ValueError, RecursionError, AssertionError):
            continue
    for row in result.values():
        row["status"], row["reason"] = search.candidate_status(row, companies, saved, {}, overrides)
    return list(result.values())


def next_page(url, html):
    """Следуем только по ссылке на следующую страницу того же каталога."""
    base = urlsplit(url)
    index = int(parse_qs(base.query).get("page", ["0"])[0])
    for node in Tree(html).root.walk():
        if node.tag != "a":
            continue
        try:
            link = urljoin(url, node.attrs.get("href", ""))
            dest = urlsplit(link)
            params = parse_qs(dest.query)
            if (same_host(link) and dest.hostname == base.hostname and dest.path == base.path
                    and params.get("page") == [str(index + 1)]
                    and set(params) <= {"page", "hhtmFrom", "hhtmFromLabel", "search_session_id"}):
                return link
        except ValueError:
            continue
    return None


def store(path, raw):
    # Нарушение целостности при остановке не должно портить кэш HTML.
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(raw)
    tmp.replace(path)


def save_review(folder, key, raw, reason, source):
    item = parse_vacancy(collection.decode_html(raw), url=canonical_url(key), filename_id=key)
    if item["archived"]:
        return "archived"
    item.update(review_reason=reason, origin=source, captured_at=utc_now(),
                source_sha256=hashlib.sha256(raw).hexdigest())
    store(folder / (key + ".html"), raw)
    write_json(folder / (key + ".json"), item)
    return "review"


def collect(client, config_path, raw_dir, out, target, records, rows):
    config = read_json(config_path)
    companies = employer_index(config)
    overrides = read_overrides(config_path.parent / "overrides.csv")
    saved = {v["vacancy_id"]: v for v in records}
    texts = {normalize(v["description"]) for v in records}
    known = {r["vacancy_id"] for r in rows} | set(saved)
    pending = {}
    progress = out / "catalog_progress.json"
    previous = read_json(progress) if progress.exists() else {}
    skipped = previous.get("skipped", {})
    # Уже проверенная вручную закрытая карточка.
    skipped.setdefault("141157636", "restricted_card")
    folder = out / "catalog_review"
    report = {"started": utc_now(), "before": len(texts), "target": target, "pages": [],
              "results": {}, "skipped": skipped, "status": "running"}
    count = Counter()
    seen = set()
    # Сохраняем происхождение ранее принятых карточек и при продолжении.
    report["origins"] = previous.get("origins", {})
    budget = min(150, int(config["max_detail_requests"]))

    def checkpoint():
        report.update(updated=utc_now(), unique=len(texts), counts=dict(count))
        write_json(progress, report)

    def visit(row, source, check=""):
        key = row["vacancy_id"]
        url = canonical_url(key)
        if (key in saved or key in seen or key in skipped or not search.vid(key)
                or (raw_dir / (key + ".html")).exists() or len(texts) >= target
                or len(seen) >= budget or overrides.get(key, {}).get("decision") == "exclude"):
            return
        if (folder / (key + ".json")).is_file():
            return
        if not client.allowed(url):
            raise AccessStopped("robots.txt не разрешает открывать карточки вакансий")
        seen.add(key)
        report["current"] = {"vacancy_id": key, "source": source}
        print(f"Проверяю {key}", flush=True)
        try:
            html = client.get(url)
            result = "404/410"
        except RestrictedCard:
            html = None
            result = "restricted_card"
            skipped[key] = result
        report.pop("current", None)
        if html:
            raw = html.encode("utf-8")
            if len(raw) > 12_000_000:
                result = "too_large"
            else:
                record, audit = collection.evaluate(raw, key + ".html", utc_now(), "saved_html",
                                                     companies, overrides, url=url)
                if audit["status"] == "parse_error":
                    if any(x in html.casefold() for x in ("вакансия в архиве", "вакансия закрыта",
                                                           "вакансия не найдена", "вакансия удалена")):
                        result = "archived"
                    else:
                        raise AccessStopped(f"Не распознана карточка {key}. Проверьте разметку или доступ.")
                elif not record and audit["reason"] in ("expired_at_capture", "archived"):
                    result = audit["reason"]
                elif check:
                    result = save_review(folder, key, raw, check, source)
                elif not record:
                    result = audit["reason"]
                elif normalize(record["description"]) in texts:
                    result = "exact_description_duplicate"
                elif (record["employer_group"], record["role"]) != (row["group"], row["role"]):
                    result = save_review(folder, key, raw, "different_company_or_role", source)
                else:
                    # Запросы к каталогам не имеют фильтра периода, проверяем дату в карточке.
                    try:
                        age = datetime.fromisoformat(record["captured_at"]) - datetime.fromisoformat(record["published_at"])
                        in_period = 0 <= age.total_seconds() <= 86400 * int(config["period_days"])
                    except (ValueError, TypeError):
                        in_period = False
                    if not in_period:
                        result = save_review(folder, key, raw, "verify_publication_date", source)
                    else:
                        store(raw_dir / (key + ".html"), raw)
                        saved[key] = record
                        report["origins"][key] = source
                        texts.add(normalize(record["description"]))
                        result = "saved"
        if result in {"404/410", "archived", "expired_at_capture", "exact_description_duplicate"}:
            skipped[key] = result
        report["results"][key] = {"source": source, "status": result}
        count[result] += 1
        print(f"[{len(texts)}/{target}] {key} · {result}", flush=True)
        checkpoint()

    def queue(batch):
        for row in batch:
            if reason := review_reason(row):
                pending.setdefault(row["vacancy_id"], (row, reason))
        for row in cards.choose(batch, None).values():
            visit(row, row["source_page"])

    try:
        checkpoint()
        queue(rows)
        if len(texts) < target:
            links = related(records, raw_dir, known, companies, saved, overrides)
            report["related"] = len(links)
            queue(links)
        # Сначала по одной странице каждой профессии. Затем другие страницы по ссылкам.
        plan = deque((ROOT + slug, 1) for slug in PAGES)
        page_limit = min(4, int(config["pages_per_query"]))
        ignored = 0
        while plan and len(texts) < target and len(seen) < budget:
            url, page = plan.popleft()
            slug = urlsplit(url).path.split("/vacancies/")[1]
            name = "catalog_" + slug.replace("/", "_") + f"_{page:02}.html"
            path = search.SOURCE / name
            info = {"file": name, "page": page, "path": urlsplit(url).path}
            report["pages"].append(info)
            if path.exists():
                html = collection.decode_html(path.read_bytes())
                info["status"] = "cached"
            elif not client.allowed(url):
                info["status"] = "robots_denied"
                ignored += 1
                continue
            else:
                print(f"Каталог {slug}, страница {page}", flush=True)
                report["current"] = {"catalog": name}
                html = client.get(url)
                report.pop("current", None)
                if not html or len(html.encode("utf-8")) > search.MAX_BYTES:
                    info["status"] = "unavailable"
                    continue
            batch, state = search.parse_list(html)
            if state == "access_check":
                raise AccessStopped("Проверка доступа HH")
            if not batch or state != "ok":
                info["status"] = state
                continue
            if not path.exists():
                store(path, html.encode("utf-8"))
                info["status"] = "ok"
            fresh = []
            for key, row in batch.items():
                if key in known:
                    continue
                known.add(key)
                row["source_page"] = name
                row["status"], row["reason"] = search.candidate_status(row, companies, saved, {}, overrides)
                fresh.append(row)
            info.update(total=len(batch), new=len(fresh), candidates=len(cards.choose(fresh, None)))
            checkpoint()
            queue(fresh)
            if page < page_limit and (link := next_page(url, html)):
                plan.append((link, page + 1))
        if ignored:
            print("Пропущено по правилам robots.txt —", ignored)
        if len(texts) < target:
            print("Дополнительная проверка спорных позиций. В счётчик они не входят.", flush=True)
            for row, reason in pending.values():
                if count["review"] >= 40 or len(seen) >= budget:
                    break
                visit(row, row["source_page"], reason)
        # Ссылки из прошлых выдач проверяем последними.
        for key, (slug, group, role) in SOURCES.items():
            if key not in known:
                visit({"vacancy_id": key, "group": group, "role": role},
                      ROOT + slug, "" if group else "verify_company_or_role")
        report["status"] = ("target" if len(texts) >= target else
                            "limit" if len(seen) >= budget else "sources_exhausted")
        print("Цель достигнута." if len(texts) >= target else "Источники или лимит исчерпаны.")
    except (Exception, KeyboardInterrupt) as exc:
        report["status"] = "stopped"
        report["reason"] = str(exc).split("?")[0][:170] or type(exc).__name__
        raise
    finally:
        checkpoint()
