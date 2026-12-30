"""Разбор HTML без браузера, API и сторонних зависимостей."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

from .common import canonical_url, normalize, vacancy_id_from_url

VOID = set("area base br col embed hr img input link meta param source track wbr".split())
BLOCK = set("p div li ul ol h1 h2 h3 h4 h5 h6 br section article table tr blockquote".split())
HIDDEN = {"script", "style", "noscript", "svg", "template"}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    content: list = field(default_factory=list)

    def walk(self):
        yield self
        for item in self.content:
            if isinstance(item, Node):
                yield from item.walk()

    def text(self, lines: bool = False, scripts: bool = False) -> str:
        def render(node):
            if isinstance(node, str):
                return node
            if node.tag in HIDDEN and not scripts:
                return ""
            value = "".join(render(x) for x in node.content)
            if node.tag in BLOCK:
                return "\n" + value + "\n"
            return value
        raw = render(self).replace("\xa0", " ")
        if lines:
            return "\n".join(x for line in raw.splitlines() if (x := re.sub(r"\s+", " ", line).strip()))
        return re.sub(r"\s+", " ", raw).strip()


class Tree(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].content.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].content.append(Node(tag, {key: value or "" for key, value in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].content.append(data)


class ParseError(ValueError):
    pass


def first_text(nodes, qa: tuple[str, ...], *, lines=False):
    for key in qa:
        for node in nodes:
            if key in node.attrs.get("data-qa", "").split():
                value = node.text(lines=lines)
                if value:
                    return value
    return ""


def jsonld_job(nodes):
    def find(obj):
        if isinstance(obj, dict):
            type_ = obj.get("@type", [])
            if type_ == "JobPosting" or (isinstance(type_, list) and "JobPosting" in type_):
                yield obj
            for child in obj.values():
                yield from find(child)
        elif isinstance(obj, list):
            for child in obj:
                yield from find(child)
    for node in nodes:
        if node.tag == "script" and node.attrs.get("type", "").lower() == "application/ld+json":
            try:
                raw = "".join(x for x in node.content if isinstance(x, str))
                yield from find(json.loads(raw))
            except (ValueError, RecursionError):
                continue


def clean_markup(value) -> str:
    return Tree(str(value or "")).root.text(lines=True)


def redact(text: str) -> str:
    text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-zА-Яа-я]{2,}\b", "[email удалён]", text)
    return re.sub(r"(?<!\d)(?:\+7|8)[\s(.-]*\d{3}[\s).-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)", "[телефон удалён]", text)


START = re.compile(
    r"^(?:(?:наши |основные |ключевые )?требования(?: к (?:кандидат(?:у|ам)|соискател(?:ю|ям)|вам|тебе))?"
    r"|(?:наши )?пожелания к (?:кандидат(?:у|ам)|соискател(?:ю|ям))"
    r"|(?:что )?(?:мы )?(?:ждем|ожидаем) от (?:вас|тебя|кандидата|соискателя|будущего коллеги)"
    r"|что (?:важно(?: для нас)?|нужно|необходимо|мы ожидаем)"
    r"|от (?:вас|тебя|кандидата|кандидатов|соискателя) (?:мы )?(?:ждем|ожидаем)"
    r"|(?:что )?(?:нам|для нас) важн(?:о|ы)(?:,? чтобы (?:вы|ты))?|наши ожидания(?: от кандидата)?"
    r"|мы (?:ждем|ожидаем),? что (?:ты|вы)"
    r"|(?:вам|тебе) подойдет (?:эта )?вакансия,? если у (?:вас|тебя) есть"
    r"|вы (?:нам подходите|наш кандидат)|мы (?:ждем|ожидаем)"
    r"|будет (?:плюсом|преимуществом)|requirements|qualifications"
    r"|what (?:we expect|you bring|you need)|must have|nice to have)\s*[:.?!]?\s*$",
    re.I,
)
STOP = re.compile(
    r"^(?:(?:(?:ваши|твои|ключевые|основные|должностные) )?(?:обязанности|задачи)"
    r"|чем (?:предстоит|нужно|будете|будешь|ты будешь|вы будете|тебе предстоит|вам предстоит) заниматься"
    r"|(?:вам|тебе) предстоит(?: заниматься)?"
    r"|что (?:предстоит|нужно(?: будет)?|ты будешь|вы будете) делать|условия(?: работы)?"
    r"|(?:что )?мы (?:предлагаем|даем)(?: (?:вам|тебе))?|что предлагаем|у нас"
    r"|что (?:мы )?предлагаем (?:взамен|в ответ)|что (?:тебя|вас) ждет"
    r"|о компании|о команде|о проекте|преимущества|бонусы|этапы отбора|responsibilities|benefits"
    r"|what we offer|about (?:us|the company))\s*[:.?!]?\s*$",
    re.I,
)


def normalize_heading(line: str) -> str:
    return normalize(line.replace("\u200b", "").replace("\ufeff", "")).lstrip("•-* ")


def only_optional_headings(description: str) -> bool:
    """Сигнал для проверки, если найден только заголовок желательных навыков."""
    optional = False
    for line in description.splitlines():
        heading = normalize_heading(line).partition(":")[0]
        if START.fullmatch(heading):
            if not heading.startswith(("будет плюсом", "будет преимуществом", "nice to have")):
                return False
            optional = True
    return optional


def section_lines(description: str):
    """Исправляем только явное противоречие между заголовком и первым пунктом."""
    lines = description.splitlines()
    for i, line in enumerate(lines):
        heading = normalize_heading(line)
        if i + 1 < len(lines) and (START.fullmatch(heading) or STOP.fullmatch(heading)):
            following = normalize_heading(lines[i + 1])
            if START.fullmatch(heading) and re.match(
                    r"оформление (?:на |по )?(?:срочный |бессрочный )?трудов\w* договор", following):
                yield "Условия"
                continue
            if heading.startswith("чем предстоит заниматься") and following.startswith("высшее образование"):
                # Для смены раздела нужны также явные требования к опыту или знаниям.
                if any(re.match(r"(?:опыт работы|(?:отличное )?знание)\b", normalize_heading(item))
                       for item in lines[i + 2:i + 4]):
                    yield "Требования"
                    continue
        yield line


def extract_requirements(description: str) -> tuple[str, str]:
    result = []
    active = False
    for line in section_lines(description):
        normalized = normalize_heading(line)
        if START.fullmatch(normalized):
            active = True
            continue
        if STOP.fullmatch(normalized):
            active = False
            continue
        # Заголовок и первый пункт на одной строке.
        prefix, colon, tail = normalized.partition(":")
        if colon and START.fullmatch(prefix):
            active = True
            original_tail = line.split(":", 1)[1].strip()
            if original_tail:
                result.append(original_tail)
            continue
        if colon and STOP.fullmatch(prefix):
            active = False
            continue
        if line.strip() and active:
            result.append(line.strip())
    return "\n".join(result), "description_section" if result else "not_identified"


def unique_values(values):
    seen = set()
    result = []
    for value in values:
        cleaned = re.sub(r"\s+", " ", str(value)).strip()
        key = normalize(cleaned)
        if cleaned and key not in seen:
            result.append(cleaned)
            seen.add(key)
    return result


def page_ids(nodes):
    ids = set()
    for n in nodes:
        url = ""
        if n.tag == "link" and "canonical" in n.attrs.get("rel", "").split():
            url = n.attrs.get("href", "")
        if n.tag == "meta" and n.attrs.get("property") == "og:url":
            url = n.attrs.get("content", "")
        if url and (vid := vacancy_id_from_url(urljoin("https://hh.ru", url))):
            ids.add(vid)
    return ids


def search_links(html: str) -> list[str]:
    nodes = list(Tree(html).root.walk())
    result = []
    for node in nodes:
        if node.tag != "a":
            continue
        href = urljoin("https://hh.ru/", node.attrs.get("href", ""))
        if (vid := vacancy_id_from_url(href)):
            result.append(canonical_url(vid))
    return list(dict.fromkeys(result))


EXPERIENCE_CODES = {
    "noExperience": "Без опыта",
    "between1And3": "1–3 года",
    "between3And6": "3–6 лет",
    "moreThan6": "Более 6 лет",
}

# В блоке условий рядом со стажем встречаются формат работы и график.
# Читаем только интервалы, подписанные как опыт, и явное отсутствие опыта.
HEADER_EXPERIENCE = re.compile(
    r"\b(?:без опыта(?: работы)?|нет опыта(?: работы)?|опыт(?: работы)? не требуется"
    r"|(?:требуемый )?опыт(?: работы)?\s*[:—-]?\s*"
    r"(?:от\s+\d+\s*(?:лет|года?)?\s+до\s+\d+"
    r"|\d+\s*[-–—−‑‐]\s*\d+|(?:от|более|свыше)\s+\d+|\d+\s*\+)"
    r"\s*(?:лет|года?)\b)",
    re.I,
)


def saved_vacancy_fields(nodes, vid: str) -> tuple[str, list[str]]:
    """Запасной источник только для стажа и тегов открытой вакансии с тем же ID."""
    for node in nodes:
        if node.tag != "template" or node.attrs.get("id") != "HH-Lux-InitialState":
            continue
        try:
            data = json.loads("".join(item for item in node.content if isinstance(item, str)))
            vacancy = data["vacancyView"]["vacancyFull"]["vacancy"]
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
        if not isinstance(vacancy, dict) or str(vacancy.get("vacancyId")) != vid:
            continue
        experience = EXPERIENCE_CODES.get(str(vacancy.get("workExperience")), "")
        tags = []
        raw_tags = vacancy.get("keySkills")
        for item in raw_tags if isinstance(raw_tags, list) else ():
            name = item.get("name") if isinstance(item, dict) else item
            if isinstance(name, str) and name.strip():
                tags.append(name.strip())
        return experience, tags
    return "", []


def extract_experience(nodes, job: dict, saved_experience: str) -> str:
    value = first_text(nodes, ("vacancy-experience", "vacancy-experience-text",
                               "work-experience-text", "vacancy-header-experience"))
    if value:
        return value
    terms = first_text(nodes, ("vacancy-header-terms",))
    match = HEADER_EXPERIENCE.search(terms)
    if match:
        return re.sub(r"^(?:требуемый )?опыт(?: работы)?\s*[:—-]?\s*(?=\d|от\b|более\b|свыше\b)",
                      "", match.group(), flags=re.I)
    if saved_experience:
        return saved_experience
    req = job.get("experienceRequirements")
    if isinstance(req, str) and req.strip():
        return req.strip()
    if isinstance(req, dict) and isinstance(req.get("monthsOfExperience"), (int, float)):
        return f"{req['monthsOfExperience']:g} месяцев (JSON-LD)"
    return first_text(nodes, ("experience",))


def extract_location(nodes, job: dict) -> str:
    # При склейке соседних span в адресе пропадали разделители города и метро.
    address = first_text(nodes, ("vacancy-view-raw-address", "vacancy-view-location",
                                 "vacancy-view-address"), lines=True)
    if address:
        parts = [re.sub(r",(?=[^\s\d])", ", ", line).strip(" ,") for line in address.splitlines()]
        return ", ".join(part for part in parts if part)
    place = job.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    if isinstance(place, dict) and isinstance(place.get("address"), dict):
        return str(place["address"].get("addressLocality") or "")
    return ""


def parse_vacancy(html: str, *, url: str = "", filename_id: str = "") -> dict:
    nodes = list(Tree(html).root.walk())
    # Проверка страницы вакансии и идентичности ID (не ID рекомендованной вакансии).
    jobs = list(jsonld_job(nodes))
    job = jobs[0] if len(jobs) == 1 else {}
    ids = page_ids(nodes)
    if url:
        if not (vid := vacancy_id_from_url(url)):
            raise ParseError("Некорректный URL вакансии")
        ids.add(vid)
    if isinstance(job.get("url"), str):
        if vid := vacancy_id_from_url(urljoin("https://hh.ru/", job["url"])):
            ids.add(vid)
    if filename_id:
        ids.add(filename_id)
    if len(ids) != 1:
        raise ParseError("Нет однозначного ID вакансии (canonical/og:url/URL или имя файла)")
    vid = next(iter(ids))

    title = first_text(nodes, ("vacancy-title",)) or str(job.get("title") or "")
    if not title:
        title = next((node.text() for node in nodes if node.tag == "h1" and node.text()), "")
    org = job.get("hiringOrganization", {})
    employer = first_text(nodes, ("vacancy-company-name-text", "vacancy-company-name"))
    if not employer and isinstance(org, dict):
        employer = str(org.get("name") or "")
    description = first_text(nodes, ("vacancy-description",), lines=True) or clean_markup(job.get("description"))
    if not title.strip() or not employer.strip() or not description.strip():
        raise ParseError("Нет названия, работодателя или описания: открыта не карточка вакансии, изменена вёрстка либо доступ ограничен")

    archive = any("vacancy-archive" in n.attrs.get("data-qa", "") or "vacancy-archived" in n.attrs.get("data-qa", "") for n in nodes)
    archive = archive or any(normalize(n.text()) in {"вакансия в архиве", "вакансия перенесена в архив"} for n in nodes if n.tag in {"h1", "h2", "h3", "span", "p"})

    saved_experience, saved_tags = saved_vacancy_fields(nodes, vid)
    tags = []
    for n in nodes:
        if any(qa in n.attrs.get("data-qa", "").split() for qa in ("skills-element", "skills-element-text", "vacancy-skill", "vacancy-key-skill")):
            if n.text():
                tags.append(n.text())
        elif n.attrs.get("data-qa") in {"skills-list", "vacancy-key-skills", "key-skills"}:
            tags.extend(child.text() for child in n.walk() if "bloko-tag__text" in child.attrs.get("class", "").split())
    skills_json = job.get("skills")
    if isinstance(skills_json, list):
        tags.extend(str(x) for x in skills_json if isinstance(x, str))
    elif isinstance(skills_json, str):
        tags.extend(re.split(r"[,;\n]", skills_json))
    if not any(t.strip() for t in tags):
        tags.extend(saved_tags)
    requirement_text, requirement_source = extract_requirements(description)
    # В JobPosting qualifications может быть отдельно от description.
    qualifications = job.get("qualifications")
    if isinstance(qualifications, str) and qualifications.strip():
        qualification_text = clean_markup(qualifications)
        if qualification_text and qualification_text not in requirement_text:
            requirement_text = "\n".join(x for x in (requirement_text, qualification_text) if x)
            requirement_source = "jsonld_qualifications" if requirement_source == "not_identified" else "section_and_jsonld"
    location = extract_location(nodes, job)
    date = str(job.get("datePosted") or "") or first_text(nodes, ("vacancy-publication-time", "vacancy-date"))
    valid_through = str(job.get("validThrough") or "")
    experience = extract_experience(nodes, job, saved_experience)
    return {"vacancy_id": vid, "url": canonical_url(vid), "title": title, "employer": employer,
            "description": redact(description), "requirement_text": redact(requirement_text),
            "requirement_source": requirement_source, "key_skills": unique_values(tags),
            "location": location, "experience": experience, "published_at": date, "valid_through": valid_through,
            "salary": first_text(nodes, ("vacancy-salary", "vacancy-salary-compensation-type")), "archived": archive}
