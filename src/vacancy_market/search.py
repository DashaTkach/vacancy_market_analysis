"""Локальный разбор сохранённой выдачи HH для vacancy-market-analysis.

Запуск из корня проекта: uv run python scripts/hh_search.py --open
Вход: data/search/*.html или *.htm. Полные карточки остаются в data/raw.
Выход: data/output/selection/{index.html,candidates.csv,summary.json}.
Скрипт не загружает страницы с HH, не читает данные браузера и не изменяет БД.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import webbrowser
from collections import Counter
from html import escape
from pathlib import Path
from urllib.parse import urlencode, urljoin

from vacancy_market.collection import collect_offline, decode_html
from vacancy_market.classification import classify_role, employer_index, employer_key, read_overrides
from vacancy_market.classification import selection_check
from vacancy_market.common import (
    CONFIG, OUT, RAW, ROLES, ROOT, canonical_url, normalize,
    read_json, utc_now, vacancy_id_from_url, write_csv, write_json,
)
from vacancy_market.html_parser import Tree, first_text, page_ids

SOURCE = ROOT / "data" / "search"
OUTPUT = OUT / "selection"
NAMES = {"business": "Бизнес-аналитик", "product": "Продуктовый аналитик", "data": "Аналитик данных"}
STATES = {
    "candidate": "Подходит по названию и компании",
    "review": "Нужна проверка",
    "saved": "Есть полная карточка",
    "excluded": "Вне отбора по должности или работодателю",
    "rejected": "Карточка отклонена при разборе",
}
SOURCE_FIELDS = ("vacancy_id", "title", "employer", "role", "group", "status", "reason",
                 "description_chars", "snippet", "url", "source_page", "position")
QA_CARD = {"vacancy-serp__vacancy", "vacancy-serp-item", "serp-item", "vacancy-serp__vacancy-card"}
QA_TITLE = ("serp-item__title-text", "serp-item__title", "vacancy-serp__vacancy-title")
QA_COMPANY = ("vacancy-serp__vacancy-employer-text", "vacancy-serp__vacancy-employer",
              "serp-item__employer", "vacancy-employer")
MAX_BYTES = 24 * 1024 * 1024


def clean(value, size=240):
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\u200b", "").split())[:size]


def vid(value):
    s = str(value or "")
    return s if re.fullmatch(r"[1-9][0-9]{0,15}", s) else ""


def href_id(node):
    if node.tag != "a":
        return ""
    try:
        return vid(vacancy_id_from_url(urljoin("https://hh.ru/", node.attrs.get("href", ""))))
    except ValueError:
        return ""


def qa(node):
    return set(node.attrs.get("data-qa", "").split())


def from_dom(nodes):
    # Берём ID, компанию и заголовок из одного блока. Не связываем поля по позиции.
    for node in nodes:
        if not qa(node).intersection(QA_CARD):
            continue
        inside = list(node.walk())
        links = [(href_id(n), n) for n in inside if n.tag == "a"]
        links = [(i, n) for i, n in links if i]
        ids = {i for i, _ in links}
        labeled = [(i, n) for i, n in links if any(
            qa(child).intersection(QA_TITLE) for child in n.walk())]
        if len({i for i, _ in labeled}) > 1 or (not labeled and len(ids) > 1):
            continue
        item = labeled[0] if labeled else (links[0] if links else None)
        if item:
            key, link = item
        else:
            # Отдельные рекламные ссылки ведут через промежуточный адрес.
            # Используем только явно указанный ID из карточки без перехода по ссылке.
            keys = {vid(n.attrs.get("data-vacancy-id")) for n in inside}
            keys.update(vid(n.attrs.get("id")) for n in inside if n.tag in ("article", "div"))
            keys.discard("")
            if len(keys) != 1:
                continue
            key, link = keys.pop(), None
        title = first_text(inside, QA_TITLE) or (link.text() if link else "")
        company = first_text(inside, QA_COMPANY)
        snippet = any(any("snippet" in q for q in qa(n)) for n in inside)
        yield key, clean(title), clean(company), 0, snippet


def main_results(obj):
    """Только списки выдачи, без обхода профиля, истории и рекомендаций."""
    if not isinstance(obj, dict):
        return
    for name in ("vacancySearchResult", "vacancySearch", "vacanciesSearchResult", "vacancySerp"):
        block = obj.get(name)
        if not isinstance(block, dict):
            continue
        for seq in (block.get("vacancies"), block.get("items"), block.get("results")):
            if isinstance(seq, dict):
                seq = seq.get("items")
            if isinstance(seq, list):
                yield from (row for row in seq if isinstance(row, dict))
                break


def from_embedded(nodes):
    for n in nodes:
        if n.tag != "template" or n.attrs.get("id") != "HH-Lux-InitialState":
            continue
        try:
            state = json.loads("".join(s for s in n.content if isinstance(s, str)))
        except (ValueError, RecursionError):
            continue
        for row in main_results(state):
            key = vid(row.get("vacancyId") or row.get("id"))
            if not key:
                continue
            employer = row.get("company") or row.get("employer") or {}
            if isinstance(employer, dict):
                employer = employer.get("visibleName") or employer.get("name")
            title = clean(row.get("name") or row.get("title"))
            company = clean(employer or row.get("companyName") or row.get("employerName"))
            # Длина поля нужна для диагностики. Наличие поля не доказывает полноту описания.
            lengths = [len(row[k].strip()) for k in ("description", "fullDescription")
                       if isinstance(row.get(k), str)]
            snippet = bool(row.get("snippet") or row.get("snippets") or row.get("requirement"))
            yield key, title, company, max(lengths, default=0), snippet


# Сводка без HTML, текстов вакансий, имён файлов и данных пользователя.
# Считаем только поля, которые удаётся привязать к ID из выдачи.
def inspect_search(nodes, known, seen):
    from vacancy_market.html_parser import clean_markup, extract_requirements, jsonld_job

    def note(field, key):
        seen.setdefault(field, set()).add(key)

    def visit(key, name, value):
        name = re.sub(r"[-_]", "", name.casefold())
        if name in {"description", "fulldescription", "descriptionhtml", "vacancydescription",
                    "jobdescription", "htmldescription", "descriptiontext"}:
            if isinstance(value, dict):
                value = value.get("html") or value.get("text") or value.get("value")
            if not isinstance(value, str) or not value.strip():
                return
            try:
                body = clean_markup(value)
            except (RecursionError, ValueError, AssertionError):
                note("unreadable_description", key)
                return
            if body:
                note("description", key)
                if len(body) >= 500:
                    note("description_500plus", key)
                if extract_requirements(body)[0]:
                    note("requirements_section", key)
        elif name in {"keyskills", "skills", "skillnames", "keyskill"}:
            if has_text(value):
                note("skills_field", key)
        elif name in {"requirements", "requirement", "qualifications", "responsibility",
                      "responsibilities", "snippets", "snippet", "vacancysnippet"}:
            if has_text(value):
                note("short_text", key)

    def has_text(value):
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            return any(has_text(v) for v in value)
        if isinstance(value, dict):
            return any(has_text(v) for k, v in value.items()
                       if k in {"name", "text", "value", "html", "requirement", "responsibility",
                                "requirements", "responsibilities", "title", "items", "skills"})
        return False

    def examine(key, row, source):
        if key not in known:
            return
        note(source, key)
        for field, value in row.items():
            visit(key, field, value)
            if field in {"details", "content", "vacancy", "vacancyDetails", "jobPosting"} and isinstance(value, dict):
                owner = value.get("vacancyId") or value.get("id")
                if owner is None or vid(owner) == key:
                    for nested, part in value.items():
                        visit(key, nested, part)

    def search_rows(obj, depth=0):
        # Ограничиваем обход блоками выдачи и их стандартными обёртками.
        if depth > 9:
            return
        if isinstance(obj, list):
            for entry in obj:
                yield from search_rows(entry, depth + 1)
        elif isinstance(obj, dict):
            key = vid(obj.get("vacancyId") or obj.get("id"))
            if key in known:
                yield key, obj
                return
            for field in ("vacancySearchResult", "vacancySearch", "vacanciesSearchResult", "vacancySerp",
                          "searchResults", "searchResult", "vacancies", "vacancy", "results", "items",
                          "data", "props", "state", "initialState", "pageProps", "list", "payload"):
                if field in obj:
                    yield from search_rows(obj[field], depth + 1)

    for node in nodes:
        if qa(node).intersection(QA_CARD):
            inside = list(node.walk())
            keys = {k for n in inside if (k := href_id(n))} | {
                k for n in inside if (k := vid(n.attrs.get("data-vacancy-id")))}
            if len(keys) != 1 or not keys.issubset(known):
                continue
            key = next(iter(keys))
            note("dom", key)
            for item in inside:
                for attr in qa(item):
                    tail = re.split(r"__|--", attr.lower())[-1]
                    if "snippet" in tail:
                        visit(key, "snippet", item.text())
                    elif re.search(r"(?:^|-)(?:description|requirement[s]?|responsibilit(?:y|ies)|key-skills|skills)$", tail):
                        field = "skills" if tail.endswith("skills") else tail.rsplit("-", 1)[-1]
                        visit(key, field, item.text())
        if ((node.tag == "template" and node.attrs.get("id") == "HH-Lux-InitialState")
                or (node.tag == "script" and node.attrs.get("type", "").lower() == "application/json")):
            try:
                obj = json.loads("".join(s for s in node.content if isinstance(s, str)))
                for key, row in search_rows(obj):
                    examine(key, row, "embedded")
            except (ValueError, RecursionError):
                seen.setdefault("errors", set()).add(id(node))
    for job in jsonld_job(nodes):
        identifier = job.get("identifier")
        if isinstance(identifier, dict):
            identifier = identifier.get("value")
        ids = {vid(identifier)}
        for field in ("url", "@id", "mainEntityOfPage"):
            url = job.get(field)
            if isinstance(url, dict):
                url = url.get("@id")
            if isinstance(url, str):
                try:
                    ids.add(vid(vacancy_id_from_url(urljoin("https://hh.ru/", url))))
                except ValueError:
                    pass
        ids.discard("")
        if len(ids) == 1:
            examine(ids.pop(), job, "jsonld")


def diagnostics(seen):
    fields = ("dom", "embedded", "jsonld", "description", "description_500plus",
              "requirements_section", "short_text", "skills_field", "unreadable_description")
    result = {k: len(seen.get(k, ())) for k in fields}
    result["parse_warning"] = bool(seen.get("errors"))
    return result


def parse_list(html, seen=None):
    nodes = list(Tree(html).root.walk())
    if page_ids(nodes) or (first_text(nodes, ("vacancy-title",)) and first_text(nodes, ("vacancy-description",))):
        return {}, "detail_page"
    if any(n.tag in {"h1", "title"} and
           re.search(r"captcha|капча|подтвердите, что вы|проверка безопасности", n.text(), re.I)
           for n in nodes):
        return {}, "access_check"
    rows = {}

    def add(key, title, company, chars, snippet):
        row = rows.setdefault(key, dict(vacancy_id=key, title="", employer="", description_chars=0,
                                        snippet=False, url=canonical_url(key), position=len(rows) + 1))
        row["title"] = row["title"] or title
        row["employer"] = row["employer"] or company
        row["description_chars"] = max(row["description_chars"], chars)
        row["snippet"] |= snippet

    for source in (from_dom, from_embedded):
        for item in source(nodes):
            add(*item)
    # Отдельные ссылки полезны при смене вёрстки. Без работодателя они идут на ручную проверку.
    for node in nodes:
        if node.tag != "a":
            continue
        key = href_id(node)
        if key and key not in rows:
            text = clean(node.text())
            if text and (classify_role(text)[0] or any(qa(n).intersection(QA_TITLE) for n in node.walk())):
                add(key, text, "", 0, False)
    if seen is not None and rows:
        try:
            inspect_search(nodes, set(rows), seen)
        except (ValueError, RecursionError, TypeError, AssertionError, AttributeError):
            seen.setdefault("errors", set()).add(0)
    return rows, ("ok" if rows else "no_results_or_unknown_markup")


def candidate_status(row, companies, saved, rejected, overrides):
    key = row["vacancy_id"]
    override = overrides.get(key, {})
    role, why = classify_role(row["title"])
    row["role"] = override.get("role") or role or ""
    row["group"] = override.get("employer_group") or companies.get(employer_key(row["employer"]), "")
    if key in saved:
        row["role"] = saved[key]["role"]
        row["group"] = saved[key]["employer_group"]
        return "saved", "already_in_raw"
    if key in rejected:
        if rejected[key] in {"hybrid_title", "ambiguous_title", "second_position", "check_business_unit"}:
            return "review", rejected[key]
        return "rejected", rejected[key]
    if override.get("decision") == "exclude":
        return "excluded", "manual_exclude"
    if not row["title"] or row.get("conflict"):
        return "review", "missing_title_or_conflicting_records"
    check = selection_check(row["title"], row["employer"], override)
    if check:
        return check
    if not row["role"]:
        return ("review" if why in ("hybrid_title", "ambiguous_title") else "excluded"), why
    if not row["group"]:
        return "review", "employer_not_confirmed"
    return "candidate", "matching_title_and_company"


def hh_search_link(role, config, sector, *, companies=(), terms=(), page=0):
    def group(field, words):
        return "(" + " OR ".join(field + ':"' + x.replace('"', '') + '"' for x in words) + ")"

    query = group("NAME", config["queries"][role])
    if sector == "bank":
        query += " AND " + group("COMPANY_NAME", ["банк", "Сбер", "Сбербанк", "ВТБ", "ПСБ",
                                                    "Газпромбанк", "Совкомбанк", "Россельхозбанк", "Т-Банк"])
    if sector == "fintech":
        query += " AND " + group("COMPANY_NAME", ["финтех", "fintech", "Точка", "ЮMoney", "НСПК",
                                                   "Сравни", "ЦФТ", "Диасофт", "Банки.ру", "CloudPayments"])
    if companies:
        query += " AND " + group("COMPANY_NAME", companies)
    if terms:
        query += " AND " + group("NAME", terms)
    params = dict(text=query, area=config["area"], period=config["period_days"],
                  items_on_page=50, order_by="publication_time")
    if page:
        params["page"] = page
    return "https://hh.ru/search/vacancy?" + urlencode(params)


def extra_queries(config):
    finance = ("Т-Банк", "Т-Технологии", "Точка", "Яндекс Банк", "Яндекс Финтех", "ЮMoney",
               "Сравни", "Банки.ру", "БКС", "Финам", "Московская биржа", "НСПК", "CloudPayments")
    banks = ("ВТБ", "Альфа-Банк", "МТС Банк", "Совкомбанк", "Райффайзенбанк", "Газпромбанк",
             "Россельхозбанк", "Уралсиб", "ПСБ", "ОТП Банк", "Т-Банк")
    junior = ("junior", "младший", "стажер", "стажёр", "intern", "trainee")
    def url(role, **kwargs):
        return hh_search_link(role, config, "all", **kwargs)

    return [
        ("product_start_01.html", "Продуктовая аналитика · начало карьеры", url("product", terms=junior)),
        ("product_fin_01.html", "Продуктовая аналитика · финтех и инвестиции", url("product", companies=finance)),
        ("product_banks_01.html", "Продуктовая аналитика · другие банки", url("product", companies=banks)),
        ("data_fin_01.html", "Аналитика данных · финтех и инвестиции", url("data", companies=finance)),
        ("data_banks_01.html", "Аналитика данных · другие банки", url("data", companies=banks)),
        ("business_02.html", "Бизнес-анализ · банки, вторая страница", hh_search_link("business", config, "bank", page=1)),
        ("business_fin_01.html", "Бизнес-анализ · финтех и инвестиции", url("business", companies=finance)),
        ("product_all_01.html", "Продуктовая аналитика · все компании", url("product")),
        ("product_all_02.html", "Продуктовая аналитика · все компании, вторая страница", url("product", page=1)),
        ("data_all_01.html", "Аналитика данных · все компании", url("data")),
    ]


def link(url, label):
    return ('<a target="_blank" rel="noopener noreferrer" href="' + escape(url, quote=True) +
            '">' + escape(label) + '</a>')


REASON_TEXT = {
    "second_position": "Проверить, какая из двух должностей основная",
    "hybrid_title": "Проверить основную роль по обязанностям",
    "check_business_unit": "Указаны Ozon Банк и Ozon Страхование. Проверить направление",
    "insurance_company": "Страховая компания вне выбранного перечня",
    "outside_employer_list": "Организация вне выбранного перечня банков и финтеха",
    "teaching_position": "Преподавательская должность",
    "employer_not_confirmed": "Работодатель не найден в справочнике",
    "ambiguous_title": "Уточнить основную роль",
    "management_title": "Управленческая должность",
    "missing_title_or_conflicting_records": "Отсутствует название или расходятся источники",
    "role_not_in_scope": "Нет целевой должности в названии",
    "matching_title_and_company": "Совпадают роль и работодатель",
    "manual_exclude": "Исключено вручную",
    "already_in_raw": "Карточка принята из data/raw",
}


def render(config, rows, summary):
    e = escape
    parts = ['''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Отбор вакансий HH</title><style>
*{box-sizing:border-box}body{font:16px/1.53 "Segoe UI",sans-serif;background:#f5f7fa;color:#17283b;margin:0}
main{max-width:1100px;margin:auto;padding:32px 22px 65px}h1{font-size:clamp(28px,4vw,36px);line-height:1.16;letter-spacing:-.7px;margin:6px 0}
h2{font-size:21px;margin:30px 0 10px}p{margin:8px 0 15px}a{color:#075ca4;text-underline-offset:3px}
a:visited{color:#6b498c}code{font:14px Consolas,monospace;overflow-wrap:anywhere}
.panel,details{border:1px solid #d5dee8;background:white;border-radius:12px;padding:17px;margin:12px 0}
.panel{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:10px 12px;border-bottom:1px solid #e4e9ef;vertical-align:top}
th,small{font-size:14px;color:#4e6478}td:first-child{padding-left:0}tr:last-child td{border-bottom:0}
summary{font-size:17px;font-weight:600;cursor:pointer}details{overflow:auto}strong{color:#126454}
.warn{color:#8e4712}.mono{font-variant-numeric:tabular-nums}a:focus-visible,summary:focus-visible{outline:2px solid teal}
@media(max-width:670px){main{padding:15px 11px}.panel,details{padding:12px}th,td{padding:10px 8px}table{min-width:540px}}
</style></head><body><main><h1>Отбор вакансий HH</h1>''']
    n = summary["full_cards"]
    total = int(config["target"])
    parts.append(f'<p>Принято полных карточек <strong>{n} из {total}</strong>. '
                 f'Минимум для задания — {int(config["min_sample"])}. Ссылки из выдачи в это число не входят.</p>')
    parts.append('<h2>Поиск по названию должности</h2><p>Проверьте регион и период в открывшейся выдаче. '
                 'Поиск по компаниям охватывает часть рынка. Для проверки охвата есть общий поиск.</p>')
    parts.append('<div class="panel"><table><thead><tr><th>Направление</th><th>Сохранено</th>'
                 '<th>Банки</th><th>Финтех</th><th>Все компании</th></tr></thead><tbody>')
    for i, role in enumerate(ROLES):
        target = total // len(ROLES) + int(i < total % len(ROLES))
        parts.append(f'<tr><td><b>{NAMES[role]}</b></td><td>{summary["by_role"][role]} / {target}</td>' +
                     ''.join('<td>' + link(hh_search_link(role, config, s), "Открыть") + '</td>'
                             for s in ("bank", "fintech", "all")) + '</tr>')
    parts.append('</tbody></table></div>')
    parts.append('<h2>Добор выборки</h2><p>Откройте нужные запросы. Проверьте регион, период и номер '
                 'страницы. Сохраните непустую выдачу в data/search под указанным именем. '
                 'Фильтры работодателей и ролей действуют и для общего поиска.</p>')
    states = {p.get("file"): p for p in summary.get("pages", [])}
    parts.append('<div class="panel"><table><thead><tr><th>Поиск на HH</th><th>Файл</th>'
                 '<th>Ссылок в файле</th></tr></thead><tbody>')
    for name, title, url in extra_queries(config):
        count = states.get(name, {}).get("unique_ids", "—")
        parts.append(f'<tr><td>{link(url, title)}</td><td><code>{name}</code></td><td>{count}</td></tr>')
    parts.append('</tbody></table></div>')
    parts.append('<h2>Проверка выдачи</h2><ol>'
                 '<li>Откройте поиск и сохраните страницу списка вакансий через Ctrl+S в '
                 '<code>data/search</code>. Для каждой страницы используйте новое имя, например <code>business_01.html</code>.</li>'
                 '<li>В терминале повторите <code>uv run python scripts/hh_search.py --open</code>.</li>'
                 '<li>Для анализа требований нужны полные карточки. Их можно сохранить в <code>data/raw</code> под именем '
                 '<code>ID.html</code>. Статусы обновятся при повторном запуске.</li></ol>')
    parts.append('<p><small>Папка для выдачи</small><br><code>' + e(str(SOURCE)) + '</code></p>')
    parts.append(f'<p>Страниц выдачи обработано успешно — {summary["parsed_pages"]} из {summary["input_pages"]}. '
                 f'Уникальных ссылок — {len(rows)}. Повторов между страницами — {summary["repeats"]}.</p>')
    detail = summary.get("diagnostics")
    if detail:
        parts.append(f'<p>Расширенная проверка по ID обнаружила описания у {detail["description"]} вакансий, '
                     f'блоки требований у {detail["requirements_section"]}, поля навыков у {detail["skills_field"]}. '
                     'Это диагностика выдачи. Для включения в корпус проверяется полная карточка.</p>')
    if summary["warnings"]:
        parts.append('<p class="warn">' + e(" ".join(summary["warnings"])) + '</p>')
    for status, label in STATES.items():
        subset = [row for row in rows if row["status"] == status]
        if not subset:
            continue
        parts.append('<details' + (' open' if status == 'candidate' else '') +
                     f'><summary>{label} ({len(subset)})</summary><table><thead><tr><th>Вакансия</th>'
                     '<th>Работодатель</th><th>Направление</th><th>Основание</th><th>ID</th></tr></thead><tbody>')
        for row in subset:
            title = row["title"] or "Открыть карточку"
            parts.append('<tr><td>' + link(row["url"], title) + '</td><td>' + e(row["employer"] or "Не распознан") +
                         '</td><td>' + e(NAMES.get(row["role"], "Проверить")) + '</td><td>' +
                         e(REASON_TEXT.get(row["reason"], row["reason"])) + '</td><td class="mono">' +
                         e(row["vacancy_id"]) + '</td></tr>')
        parts.append('</tbody></table></details>')
    parts.append('<p><small>Обновлено ' + e(summary["created_at"]) +
                 ' · Страница работает локально. Переход на HH выполняется по клику.</small></p></main></body></html>')
    return ''.join(parts)


def csv_row(row):
    # Защита при открытии строк внешнего происхождения в табличных редакторах.
    out = dict(row)
    for k in ("title", "employer", "group", "source_page"):
        if str(out[k]).lstrip().startswith(("=", "+", "-", "@")):
            out[k] = "'" + str(out[k])
    return out


def run():
    config = read_json(CONFIG)
    companies = employer_index(config)
    overrides = read_overrides(CONFIG.parent / "overrides.csv")
    SOURCE.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if not (SOURCE / ".gitignore").exists():
        (SOURCE / ".gitignore").write_text("*\n", encoding="utf-8")
    raw, audit, _, _ = collect_offline(RAW, companies, overrides)
    saved = {r["vacancy_id"]: r for r in raw}
    rejected = {x["vacancy_id"]: x["reason"] for x in audit if x["status"] == "excluded"}
    by_role = Counter(r["role"] for r in raw)
    seen = {}
    stats, rows, repeats = [], {}, 0
    pages = sorted(f for f in SOURCE.iterdir() if f.is_file() and not f.is_symlink()
                   and f.suffix.lower() in {".htm", ".html"})
    for num, path in enumerate(pages, 1):
        try:
            if path.stat().st_size > MAX_BYTES:
                batch, status = {}, "file_too_large"
            else:
                batch, status = parse_list(decode_html(path.read_bytes()), seen)
        except (OSError, ValueError, RecursionError, AssertionError):
            batch, status = {}, "unreadable_html"
        stats.append({"page": num, "file": path.name, "status": status, "unique_ids": len(batch)})
        for key, row in batch.items():
            row["source_page"] = path.name
            if key not in rows:
                rows[key] = row
                continue
            repeats += 1
            prev = rows[key]
            for field in ("title", "employer"):
                if not prev[field]:
                    prev[field] = row[field]
                elif row[field] and normalize(prev[field]) != normalize(row[field]):
                    prev["conflict"] = True
            prev["description_chars"] = max(prev["description_chars"], row["description_chars"])
            prev["snippet"] |= row["snippet"]
    for row in rows.values():
        row["status"], row["reason"] = candidate_status(row, companies, saved, rejected, overrides)
    items = list(rows.values())
    counts = Counter(r["status"] for r in items)
    warnings = []
    for item in stats:
        if item["status"] == "ok":
            continue
        hint = ("Нет ссылок. Проверьте, есть ли вакансии в сохранённой выдаче."
                if item["status"] == "no_results_or_unknown_markup" else "Проверьте сохранённую страницу.")
        warnings.append(f'{item["file"]} ({item["status"]}). {hint}')
    if any(x["status"] == "parse_error" for x in audit):
        warnings.append("В data/raw есть файлы, которые не удалось разобрать как полные карточки.")
    if not companies.get(employer_key("Сбер. IT")):
        warnings.append("Проверьте, установлен ли расширенный config/sample.json с вариантами названий банков.")
    summary = {
        "created_at": utc_now(), "input_pages": len(pages),
        "parsed_pages": sum(s["status"] == "ok" for s in stats), "pages": stats,
        "unique_links": len(rows), "repeats": repeats,
        "with_company": sum(bool(r["employer"]) for r in items),
        "with_description_field": sum(bool(r["description_chars"]) for r in items),
        "with_snippet": sum(bool(r["snippet"]) for r in items),
        "selection_counts": dict(counts), "full_cards": len(raw),
        "by_role": {r: by_role[r] for r in ROLES}, "warnings": warnings,
    }
    detail = diagnostics(seen)
    summary["diagnostics"] = detail
    write_json(OUTPUT / "summary.json", summary)
    write_csv(OUTPUT / "candidates.csv", SOURCE_FIELDS, (csv_row(r) for r in items))
    page = OUTPUT / "index.html"
    page.write_text(render(config, items, summary), encoding="utf-8")
    print(f"Папка для HTML выдачи — {SOURCE}")
    print(f"Страниц разобрано {summary['parsed_pages']} из {len(pages)}. Уникальных ссылок {len(items)}.")
    print(f"Распознан работодатель у {summary['with_company']}. Поле описания у {summary['with_description_field']}.")
    print(f"Подходят предварительно {counts['candidate']}. На проверку {counts['review']}.")
    print(f"Полных принятых карточек в data/raw — {len(raw)}. По ролям {summary['by_role']}.")
    print(f"Вне отбора {counts['excluded']}. В выдаче уже сохранено {counts['saved']}. Отклонено при разборе {counts['rejected']}.")
    print(f"Источники по ID — HTML {detail['dom']}, встроенный JSON {detail['embedded']}, JSON-LD {detail['jsonld']}.")
    print(f"Расширенная проверка — описаний {detail['description']}, от 500 символов {detail['description_500plus']}, "
          f"блоков требований {detail['requirements_section']}, кратких текстов {detail['short_text']}, "
          f"полей навыков {detail['skills_field']}.")
    if detail["parse_warning"] or detail["unreadable_description"]:
        print("Некоторые блоки не удалось разобрать. Значения могут быть занижены.")
    for warning in warnings:
        print(warning)
    print(f"Локальная страница — {page}")
    return page


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true", help="Открыть локальную страницу в браузере")
    args = parser.parse_args()
    try:
        result = run()
        if args.open:
            webbrowser.open(result.resolve().as_uri())
    except (OSError, KeyError, ValueError, TypeError) as exc:
        print(f"Не удалось выполнить проверку — {exc}", file=sys.stderr)
        raise SystemExit(2)
