"""Воспроизводимые правила включения вакансий, классификации роли и грейда."""
from __future__ import annotations

import csv
import re
from pathlib import Path
from datetime import datetime

from .common import normalize, ROLES, LEVELS

ROLE_PATTERNS = {
    "business": r"(?<!\w)(?:бизнес[\s\-]*аналитик\w*|аналитик\s+бизнес[\s\-]*процесс\w*|business[\s\-]*analyst)(?!\w)",
    "product": r"(?<!\w)(?:продуктов\w*\s+аналитик\w*|аналитик\s+продукт\w*|аналитик\s+по\s+продукту|продакт[\s\-]*аналитик|product[\s\-]*analyst)(?!\w)",
    "data": (r"(?<!\w)(?:аналитик\w*\s+данных|(?:data|bi)[\s\-]*analyst|"
             r"(?:data|дата|bi)[\s\-]*аналитик\w*)(?!\w)"),
}
LEVEL_PATTERNS = {
    "junior": r"(?<!\w)(?:junior|jr\.?|младш\w*|стаж[её]р\w*|intern|trainee)(?!\w)",
    "middle": r"(?<!\w)(?:middle|mid|мидл\w*)(?!\w)",
    "senior": r"(?<!\w)(?:senior|sr\.?|lead|principal|старш\w*|ведущ\w*|главн\w*)(?!\w)",
}


def classify_role(title: str) -> tuple[str | None, str]:
    title = normalize(title)
    matches = [role for role, p in ROLE_PATTERNS.items() if re.search(p, title)]
    if re.search(r"(?<!\w)(?:руководител\w*|директор\w*|head\s+of)(?!\w)", title):
        if matches and "/" in title:
            return None, "hybrid_title"
        return None, "management_title"
    if re.search(r"\bбизнес[\s-]+системн\w*\s+аналитик\w*\b", title):
        return None, "hybrid_title"
    # Гибридные бизнес/системные позиции отправляются на ручную проверку.
    if "business" in matches and re.search(r"системн\w*|system\s+analyst|бизнес-системн", title):
        return None, "hybrid_title"
    return (matches[0], "title") if len(matches) == 1 else (None, "ambiguous_title" if matches else "role_not_in_scope")


def classify_level(title: str, experience: str) -> tuple[str, str]:
    title = normalize(title)
    matches = [level for level, pattern in LEVEL_PATTERNS.items() if re.search(pattern, title)]
    if len(matches) == 1:
        return matches[0], "explicit_title"
    if len(matches) > 1:
        return "unknown", "ambiguous_title"
    exp = normalize(experience)
    if re.search(r"без опыта|нет опыта|no experience|опыт не требуется", exp):
        return "junior", "experience_proxy"
    if re.search(r"(?:более|свыше|от)\s*6\s*(?:лет|год)|6\s*\+|more than\s+6|over\s+6", exp):
        return "senior", "experience_proxy"
    if re.search(r"3\s*(?:-|до|to)\s*6|от\s*3\s*(?:лет|год\w*)?\s*до\s*6", exp):
        return "middle", "experience_proxy"
    if re.search(r"1\s*(?:-|до|to)\s*3|от\s*1\s*(?:год\w*)?\s*до\s*3", exp):
        return "junior", "experience_proxy"
    # Число месяцев в JSON-LD обычно задаёт лишь нижнюю границу, не грейд.
    return "unknown", "not_identified"


def employer_key(value: str) -> str:
    value = normalize(value)
    value = re.sub(r'["«»“”]', '', value)
    value = re.sub(r"\s*\((?:пао|ао|ооо|акционерное общество)\)\s*$", "", value)
    value = re.sub(r"^(?:пао|ао|ооо)\s+", "", value)
    return re.sub(r"\s+", " ", value).strip()


def employer_index(config: dict) -> dict:
    result = {}
    for group, aliases in config["employer_aliases"].items():
        for alias in [group, *aliases]:
            key = employer_key(alias)
            if key in result and result[key] != group:
                raise ValueError(f"Неоднозначный алиас работодателя: {alias}")
            result[key] = group
    return result


def read_overrides(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {}
    result = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not {"vacancy_id", "employer_group", "role", "level", "decision", "reason"}.issubset(reader.fieldnames or []):
            raise ValueError("Неверные столбцы overrides.csv; см. пример")
        for row in reader:
            row = {k: (v or "").strip() for k, v in row.items()}
            vid = row["vacancy_id"]
            if not vid.isdigit() or vid in result or not row["reason"]:
                raise ValueError(f"Нужны уникальный ID и обоснование ручной проверки: {vid}")
            if row["role"] and row["role"] not in ROLES:
                raise ValueError(f"Неверная роль {vid}")
            if row["level"] and row["level"] not in LEVELS:
                raise ValueError(f"Неверный грейд {vid}")
            if row["decision"] not in {"", "include", "exclude"}:
                raise ValueError(f"Неверное решение {vid}")
            result[vid] = row
    return result


# Уточнения для выдачи и полного корпуса. Изменения после проверки —
# в config/overrides.csv, обязательно с обоснованием.
def selection_check(title, employer, override):
    title = normalize(title)
    key = employer_key(employer)
    if override.get("decision") == "include":
        # Базовые правила по роли, работодателю и архиву всё равно действуют.
        return None
    if not override.get("role"):
        if re.search(r"^(?:старший |ведущий )?(?:преподаватель|лектор|учитель)\b", title):
            return "excluded", "teaching_position"
        # Отдельная профессия по другую сторону косой черты. KYC/AML и т.п. не затрагиваются.
        other = (r"(?:data[\s-]+(?:scientist|engineer)|разработчик\w*|(?:инженер|архитектор)\w*\s+данных|"
                 r"владелец|специалист по работе с)")
        if ("/" in title and classify_role(title)[0] and
                re.search(rf"(?:/\s*(?:(?:senior|junior|middle|lead)\s+)?{other}\b|\b{other}\s*/)", title)):
            return "review", "second_position"
    if not override.get("employer_group"):
        if key in {"псб страхование", "страховая компания сбербанк страхование", "сбербанк страхование"}:
            return "excluded", "insurance_company"
        if key in {"сбербанк аст", "сбербанк-аст"}:
            return "excluded", "outside_employer_list"
        if (key in {"ozon банк", "озон банк", "ozon fintech", "ozon финтех"}
                and re.search(r"\b(?:ozon|озон)\s+страхование\b", title)
                and classify_role(title)[0]):
            return "review", "check_business_unit"
    return None


def enroll(record: dict, employers: dict, overrides: dict) -> tuple[dict | None, str]:
    override = overrides.get(record["vacancy_id"], {})
    if record.get("archived"):
        return None, "archived"
    try:
        expiry = datetime.fromisoformat(record.get("valid_through", "").replace("Z", "+00:00"))
        capture = datetime.fromisoformat(record["captured_at"])
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=capture.tzinfo)
        if expiry < capture:
            return None, "expired_at_capture"
    except (ValueError, TypeError):
        pass
    if override.get("decision") == "exclude":
        return None, "manual_exclude: " + override["reason"]
    check = selection_check(record["title"], record["employer"], override)
    if check:
        return None, check[1]
    employer = employers.get(employer_key(record["employer"]))
    employer_reason = "exact_allowlist"
    if override.get("employer_group"):
        employer = override["employer_group"]
        employer_reason = "manual: " + override["reason"]
    if not employer:
        return None, "employer_not_confirmed"
    role, role_source = classify_role(record["title"])
    if override.get("role"):
        role, role_source = override["role"], "manual"
    if not role:
        return None, role_source
    level, level_source = classify_level(record["title"], record["experience"])
    if override.get("level"):
        level, level_source = override["level"], "manual"
    result = dict(record, employer_group=employer, employer_confirmation=employer_reason, role=role, role_source=role_source,
                  level=level, level_source=level_source, manual_reason=override.get("reason", ""))
    return result, "accepted"
