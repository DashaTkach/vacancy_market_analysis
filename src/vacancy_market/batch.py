"""Проверка HTML выдачи и очередь для работы с полными карточками HH.

Запуск из корня проекта
    uv run python scripts/hh_batch.py --open
    uv run python scripts/hh_batch.py --size 5 --open

Только локальные файлы. Ничего не загружает с сайта. Браузер открывает
только локальный отчёт. Для перехода на сайт требуется клик по ссылке.
Записывает index.html и сводку без содержимого страниц в data/output/hh_batch.
Не меняет код, исходные HTML, настройки, БД или основной корпус.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import webbrowser
from collections import Counter, defaultdict
from html import escape, unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin

from vacancy_market import search as hh
from vacancy_market.html_parser import clean_markup, extract_requirements, redact

DEST = hh.OUT / "hh_batch"
SEARCH_KEYS = {"vacancysearchresult", "vacanciessearchresult", "vacancysearch",
               "vacancyserp", "vacancies", "searchvacancies", "vacancylist",
               "vacancysearchresults", "vacancyresults", "searchresults", "vacancyitems"}
WRAPPERS = {"state", "initialstate", "props", "pageprops", "payload", "data",
            "results", "result", "items", "searchresult", "list", "content", "entities",
            "item", "vacancy", "vacancydata", "vacancyinfo", "cards", "itemlistelement",
            "vacancycard", "vacancydetails", "vacancyfull", "edges", "node", "response",
            "graph", "serp", "search", "page", "vacanciesbyid", "vacancymap"}
DESCRIPTIONS = {"description", "fulldescription", "descriptionhtml", "vacancydescription",
                "jobdescription", "htmldescription", "descriptiontext", "descriptionraw",
                "rawdescription", "descriptionfull", "descriptionplain", "vacancydescriptionhtml"}
SHORT = {"requirement", "requirements", "qualifications", "responsibility", "responsibilities",
         "snippet", "snippets", "vacancysnippet", "shortdescription", "requirementsnippet",
         "responsibilitysnippet", "requirementtext", "requirementshtml", "requirementsdescription"}
SKILLS = {"skills", "keyskills", "skillnames", "keyskill", "keyskillnames", "skillset"}
FIELDS = DESCRIPTIONS | SHORT | SKILLS
JSON_ERRORS = (ValueError, RecursionError, OverflowError)
PARSE_ERRORS = (ValueError, RecursionError, AssertionError, TypeError, AttributeError, OverflowError)


def norm(key):
    return re.sub("[^a-z0-9]", "", str(key).lower())


class Blocks(HTMLParser):
    """Читаем тело template как текст, сохраняя буквальные HTML-теги внутри строк JSON."""
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.blocks = []
        self.pending = None
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        meta = {key: value or "" for key, value in attrs}
        name = norm(meta.get("id", ""))
        mime = meta.get("type", "").split(";")[0].strip().lower()
        kind = None
        if tag in {"script", "template"} and name in {
                "hhluxinitialstate", "hhinitialstate", "initialstate", "nextdata"}:
            kind = "state"
        elif tag == "script" and mime in ("application/json", "application/ld+json"):
            kind = "linked" if mime == "application/ld+json" else "other"
        if kind:
            self.pending = (tag, kind)
            self.chunks = []
            if tag == "template":
                self.set_cdata_mode(tag)

    def handle_data(self, text):
        if self.pending:
            self.chunks.append(text)

    def handle_endtag(self, tag):
        if self.pending and self.pending[0] == tag:
            self.blocks.append((self.pending[1], "".join(self.chunks)))
            self.pending = None
            self.chunks = []


def variants(text):
    """Исходный JSON имеет приоритет. Никакого выполнения JavaScript."""
    text = text.strip().lstrip("\ufeff").strip()
    if text.startswith("<!--") and text.endswith("-->"):
        text = text[4:-3].strip()
    if text.startswith(")]}',"):
        text = text[5:].strip()
    for _ in range(3):
        yield text
        if text.lower().startswith(("%7b", "%5b", "%22")):
            new = unquote(text)
        else:
            new = unescape(text)
        if new == text:
            return
        text = new


def decode_block(raw):
    for i, text in enumerate(variants(raw)):
        try:
            obj = json.loads(text)
            if isinstance(obj, str):
                obj = json.loads(obj)
                i += 1
            if isinstance(obj, (list, dict)):
                return obj, "raw" if i == 0 else "decoded"
        except JSON_ERRORS:
            pass
    # Если часть страницы повреждена, пробуем только законченные ветви выдачи.
    # Они используются лишь для диагностики и никогда не попадают в основную БД.
    pattern = re.compile(r'"(vacancySearchResult|vacanciesSearchResult|vacancySerp|vacancySearch|vacancies)"\s*:\s*', re.I)
    decoder = json.JSONDecoder()
    for text in variants(raw):
        for i, match in enumerate(pattern.finditer(text)):
            if i >= 12:
                break
            try:
                branch, _ = decoder.raw_decode(text, match.end())
                if isinstance(branch, (list, dict)) and branch:
                    return {match[1]: branch}, "fragment"
            except JSON_ERRORS:
                pass
    return None, "failed"


def linked_ids(obj):
    ids = set()
    identifier = obj.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    if key := hh.vid(identifier):
        ids.add(key)
    for field in ("url", "@id", "mainEntityOfPage"):
        url = obj.get(field)
        if isinstance(url, dict):
            url = url.get("@id")
        if isinstance(url, str):
            try:
                key = hh.vid(hh.vacancy_id_from_url(urljoin("https://hh.ru/", url)))
                if key:
                    ids.add(key)
            except ValueError:
                pass
    return ids


def candidates(obj, known, source, inside=False, depth=0):
    """Сопоставление только по ID с текущей страницы, без склейки по позиции."""
    if depth > 16:
        return
    if isinstance(obj, list):
        for part in obj:
            yield from candidates(part, known, source, inside, depth + 1)
        return
    if not isinstance(obj, dict):
        return
    kind = obj.get("@type", "")
    is_job = kind == "JobPosting" or isinstance(kind, list) and "JobPosting" in kind
    if is_job:
        ids = linked_ids(obj)
        if len(ids) == 1 and ids.issubset(known):
            yield next(iter(ids)), obj
        return
    if source != "linked":
        key = hh.vid(obj.get("vacancyId") or obj.get("vacancy_id"))
        if not key and inside:
            key = hh.vid(obj.get("id"))
        if key and (inside or any(x in obj for x in ("name", "title", "company", "employer"))):
            if key in known:
                yield key, obj
            return
    for field, part in obj.items():
        name = norm(field)
        if name in SEARCH_KEYS or name in WRAPPERS or (inside and field in known):
            if isinstance(part, str) and name in SEARCH_KEYS and part.lstrip().startswith(("[", "{")):
                try:
                    part = json.loads(part)
                except JSON_ERRORS:
                    continue
            yield from candidates(part, known, source, inside or name in SEARCH_KEYS, depth + 1)


def strings(value, depth=0):
    if depth > 5:
        return
    if isinstance(value, str) and value.strip():
        yield value.strip()
    elif isinstance(value, list):
        for part in value:
            yield from strings(part, depth + 1)
    elif isinstance(value, dict):
        for k, item in value.items():
            if norm(k) in {"name", "text", "value", "html", "content", "items", "title", "plain", "raw"} | FIELDS:
                yield from strings(item, depth + 1)


def fields(row, key, depth=0):
    if depth > 4:
        return
    for name, value in row.items():
        field = norm(name)
        if field in FIELDS:
            yield field, value
        elif field in {"details", "content", "vacancy", "vacancydata", "vacancydetails", "vacancyfull",
                       "vacancyinfo", "jobposting", "vacancycard", "job", "info"} and isinstance(value, dict):
            owner = value.get("vacancyId") or value.get("vacancy_id") or value.get("id")
            if owner is None or hh.vid(owner) == key:
                yield from fields(value, key, depth + 1)


def examine(doc, batch, seen, stats, examples):
    known = set(batch)
    nodes = list(hh.Tree(doc).root.walk())
    # Используем прежнюю проверку видимой разметки отдельно от разбора скриптов.
    subset = [n for n in nodes if n.tag not in {"template", "script"}]
    try:
        hh.inspect_search(subset, known, seen)
    except PARSE_ERRORS:
        stats["dom_failed"] += 1
    parser = Blocks()
    parser.feed(doc)
    parser.close()
    if parser.pending:
        stats[parser.pending[1] + "_unclosed"] += 1
    for source, raw in parser.blocks:
        stats[source + "_blocks"] += 1
        if not raw.strip():
            stats[source + "_empty"] += 1
            continue
        obj, method = decode_block(raw)
        stats[source + "_" + method] += 1
        if obj is None:
            continue
        for key, row in candidates(obj, known, source):
            seen[source].add(key)
            if method == "fragment":
                seen["fragment"].add(key)
            for field, value in fields(row, key):
                parts = list(strings(value))
                if not parts:
                    continue
                if field in SKILLS:
                    seen["skills_field"].add(key)
                elif field in SHORT:
                    seen["short_text"].add(key)
                else:
                    try:
                        body = clean_markup(max(parts, key=len))
                    except PARSE_ERRORS:
                        seen["unreadable_description"].add(key)
                        continue
                    if not body:
                        continue
                    seen["description"].add(key)
                    if len(body) >= 500:
                        seen["description_500plus"].add(key)
                    req = extract_requirements(body)[0]
                    if req:
                        seen["requirements_section"].add(key)
                    # Локальный просмотр первых фрагментов, без сохранения исходного JSON.
                    if len(body) > examples.get(key, (0, "", ""))[0]:
                        examples[key] = (len(body), redact(body[:600]), redact(req[:400]))


def inspect_pages():
    rows, seen, stats, examples = {}, defaultdict(set), Counter(), {}
    paths = sorted(p for p in hh.SOURCE.iterdir() if p.suffix.lower() in {".htm", ".html"}
                   and p.is_file() and not p.is_symlink())
    if not paths:
        raise ValueError("В data/search нет страниц выдачи. Оставьте там сохранённый HTML.")
    for path in paths:
        stats["pages"] += 1
        try:
            if path.stat().st_size > hh.MAX_BYTES:
                stats["oversize_pages"] += 1
                continue
            doc = hh.decode_html(path.read_bytes())
            batch, status = hh.parse_list(doc)
            if status != "ok":
                stats["skipped_pages"] += 1
                continue
        except (OSError, *PARSE_ERRORS):
            stats["unreadable_pages"] += 1
            continue
        stats["parsed_pages"] += 1
        for key, row in batch.items():
            if key not in rows:
                rows[key] = row
                continue
            for field in ("title", "employer"):
                if not rows[key][field]:
                    rows[key][field] = row[field]
                elif row[field] and hh.normalize(rows[key][field]) != hh.normalize(row[field]):
                    rows[key]["conflict"] = True
        try:
            examine(doc, batch, seen, stats, examples)
        except PARSE_ERRORS as exc:
            stats["scan_failed_" + type(exc).__name__] += 1
    return rows, seen, stats, examples


def text_summary(summary):
    counts, ids, blocks = (summary[k] for k in ("selection", "ids", "blocks"))
    m = Counter(blocks)
    lines = [
        f"Страниц {m['parsed_pages']} из {m['pages']}. Ссылок {summary['total']}. "
        f"Кандидатов {counts.get('candidate', 0)}. Полных карточек в data/raw {summary['accepted']}.",
        f"Данные HH — блоков {m['state_blocks']}, целиком прочитано {m['state_raw'] + m['state_decoded']}, "
        f"частично {m['state_fragment']}, пустых {m['state_empty']}, "
        f"ошибок {m['state_failed'] + m['state_unclosed']}.",
        f"Сопоставлено по ID — HTML {ids['dom']}, данные HH {ids['state']}, "
        f"прочий JSON {ids['other']}, JSON-LD {ids['linked']}.",
        f"Текст — описаний {ids['description']}, от 500 символов {ids['description_500plus']}, "
        f"блоков требований {ids['requirements_section']}, кратких фрагментов {ids['short_text']}, "
        f"полей навыков {ids['skills_field']}.",
        f"Ошибки других блоков — JSON {m['other_failed'] + m['other_unclosed']}, "
        f"JSON-LD {m['linked_failed'] + m['linked_unclosed']}. "
        f"Ошибок проверки разметки {summary['scan_errors']}.",
    ]
    if summary["raw_errors"]:
        lines.append(f"В data/raw не удалось прочитать файлов — {summary['raw_errors']}. Проверьте имена и тип страниц.")
    if not summary["total"]:
        lines.append("Не удалось сопоставить вакансии. Проверьте содержимое data/search.")
    elif ids["description"] or ids["requirements_section"]:
        lines.append("Есть текст для проверки. Сравните с полной карточкой. В корпус эти фрагменты не добавлены.")
    else:
        lines.append("Описания по ID не обнаружены. Для проверки требований используйте отдельные карточки.")
    return lines


def render(lines, selected, examples, more, raw_count):
    e = escape
    parts = ['''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Проверка карточек HH</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#172f46;font:16px/1.53 "Segoe UI",sans-serif}
main{max-width:920px;margin:auto;padding:36px 20px 60px}h1{font-size:clamp(25px,4vw,36px);line-height:1.2;margin:4px 0 12px}
h2{font-size:20px;margin:26px 0 8px}article,section{background:white;border:1px solid #d6e0e9;border-radius:12px;padding:18px 22px;margin:12px 0}
a{font-weight:600;color:#06599b;text-underline-offset:3px}a:visited{color:#654a89}small{color:#526a80}
.tag{color:#08634c;letter-spacing:1px;font-size:13px;font-weight:700}p{margin:6px 0 10px}
code{font:15px Consolas,monospace;overflow-wrap:anywhere;background:#eef3f8;border-radius:4px;padding:2px 5px}
details{margin-top:12px}summary{cursor:pointer;color:#115987}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:15px/1.5 "Segoe UI",sans-serif}
</style></head><body><main><div class="tag">HH · ЛОКАЛЬНАЯ ПРОВЕРКА</div>''']
    parts.append(f'<h1>Карточки для проверки · {len(selected)}</h1>'
                 f'<p>Уже принято из <code>data/raw</code> — {raw_count}. В очереди — {more}.</p>')
    if selected:
        parts.append('<p>Откройте каждую ссылку. Дождитесь загрузки описания и нажмите <b>Ctrl+S</b>. '
                     'Выберите «Веб-страница, только HTML» и сохраните файл с указанным именем в папку</p>'
                     f'<p><code>{e(str(hh.RAW))}</code></p>')
        for row in selected:
            key = row["vacancy_id"]
            parts.append('<article><small>' + e(row['employer']) + ' · ' +
                         e(hh.NAMES.get(row["role"], "")) + '</small><p>' +
                         hh.link(hh.canonical_url(key), row['title']) +
                         '</p><span>Имя файла</span> <code>' + e(key) + '.html</code>')
            if key in examples:
                length, body, req = examples[key]
                parts.append(f'<details><summary>Посмотреть фрагмент из выдачи · длина описания {length}</summary>'
                             f'<pre>{e(body)}</pre>')
                if req:
                    parts.append(f'<b>Распознанные требования</b><pre>{e(req)}</pre>')
                parts.append('</details>')
            parts.append('</article>')
        parts.append('<p>Если карточка недоступна, пропустите её. Для проверки сохранённых файлов '
                     'в терминале PyCharm выполните команду</p>'
                     '<p><code>uv run python scripts/check_pilot.py --overwrite</code></p>'
                     '<small>Обновятся результаты в data/output/pilot. Рабочая БД останется без изменений.</small>')
    elif not more:
        parts.append('<p>Новых предварительно подходящих вакансий на этих страницах нет. '
                     'Проверьте результаты отбора через <code>uv run python scripts/hh_search.py --open</code>.</p>')
    else:
        parts.append('<p>В data/raw уже есть файлы с такими ID. Проверьте их через '
                     '<code>uv run python scripts/check_pilot.py --overwrite</code>. Не перезаписывайте их вслепую.</p>')
    if examples and not any(r["vacancy_id"] in examples for r in selected):
        parts.append('<p>У других ID найден текст. Для этой партии совпавших фрагментов нет.</p>')
    parts.append('<h2>Что удалось прочитать в выдаче</h2><section>')
    parts.extend('<p>' + e(t) + '</p>' for t in lines)
    parts.append('</section><small>Проверка не меняет корпус. Длина текста не подтверждает полноту описания. '
                 'Ссылки на HH открываются только по клику.</small></main></body></html>')
    return "".join(parts)


def run(size=2):
    cfg = hh.read_json(hh.CONFIG)
    companies = hh.employer_index(cfg)
    overrides = hh.read_overrides(hh.CONFIG.parent / "overrides.csv")
    raw, audit, _, _ = hh.collect_offline(hh.RAW, companies, overrides)
    saved = {r["vacancy_id"]: r for r in raw}
    rejected = {x["vacancy_id"]: x["reason"] for x in audit if x["status"] == "excluded"}
    rows, seen, stats, examples = inspect_pages()
    counts = Counter()
    queue = []
    filled = {f.stem for f in hh.RAW.rglob("*") if f.is_file() and f.suffix.lower() in {".htm", ".html"}}
    for key, row in rows.items():
        state, reason = hh.candidate_status(row, companies, saved, rejected, overrides)
        counts[state] += 1
        if state == "candidate" and key not in filled and ("vacancy_" + key) not in filled:
            queue.append(row)
    # Берём по порядку выдачи, независимо от грейда, длины описания и упомянутых навыков.
    selected = queue[:size]
    fields_in_report = ("dom", "state", "other", "linked", "fragment", "description", "description_500plus",
                        "requirements_section", "short_text", "skills_field", "unreadable_description")
    summary = dict(total=len(rows), accepted=len(raw), blocks=dict(stats), selection=dict(counts),
                   ids={field: len(seen[field]) for field in fields_in_report},
                   scan_errors=sum(n for k, n in stats.items() if k.startswith("scan_failed") or k == "dom_failed")
                               + len(seen["unreadable_description"]),
                   raw_errors=sum(a["status"] == "parse_error" for a in audit),
                   batch=len(selected))
    lines = text_summary(summary)
    DEST.mkdir(parents=True, exist_ok=True)
    hh.write_json(DEST / "summary.json", summary)
    page = DEST / "index.html"
    page.write_text(render(lines, selected, examples, counts["candidate"], len(raw)), encoding="utf-8")
    print("\n".join(lines))
    if selected:
        print("Для проверки выбрано карточек —", len(selected))
    print("Локальная страница —", page)
    return page


def cli():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--open", action="store_true", help="Открыть только локальный отчёт")
    cli.add_argument("--size", type=int, default=2, help="Сколько новых ссылок вывести, от 1 до 50")
    args = cli.parse_args()
    if not 1 <= args.size <= 50:
        cli.error("--size должен быть от 1 до 50")
    try:
        result = run(args.size)
        if args.open:
            webbrowser.open(result.resolve().as_uri())
    except (OSError, ValueError, ImportError, KeyError, TypeError) as err:
        print(f"Проверка не завершена — {err}", file=sys.stderr)
        raise SystemExit(2)
