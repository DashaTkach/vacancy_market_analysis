"""Сверка наблюдений по ID. Изменения не попадают в рабочую БД до публикации."""
from datetime import datetime, time, timezone

from .classification import enroll
from .common import normalize
from .market_sources import instant
from .snapshot import validate_unique


def date_bound(text, *, end=False):
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if len(text) == 10 and end:
        dt = datetime.combine(dt.date(), time.max)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def classify(item, before, companies, overrides, period):
    """Ручные решения относятся только к ранее проверенной роли и компании."""
    item = dict(item)
    expected = item.pop("_expected", None)
    key = item["vacancy_id"]
    captured = instant(item["captured_at"])
    override = overrides.get(key, {})
    if item["archived"]:
        return None, "archived"
    if override.get("decision") == "exclude":
        return None, "excluded"
    expires = date_bound(item.get("valid_through"), end=True)
    if expires and expires < captured:
        return None, "expired"
    published = date_bound(item.get("published_at"))
    if published and published > captured:
        return None, "review_date"
    if not before and (not published or (captured - published).total_seconds() > period * 86400):
        return None, "review_date"
    if before and before["manual_reason"] and not override:
        same = all(normalize(item[f]) == normalize(before[f]) for f in ("title", "employer", "description"))
        if not same:
            return None, "review_manual"
        override = dict(decision="include", employer_group=before["employer_group"], role=before["role"],
                        reason=before["manual_reason"])
        if before["level_source"] == "manual":
            override["level"] = before["level"]
        if before["requirement_source"] == "manual_section":
            item.update(requirement_source="manual_section", requirement_text=before["requirement_text"])
    record, why = enroll(item, companies, {key: override})
    if not record:
        return None, "review_" + why
    if expected and (record["employer_group"], record["role"]) != expected:
        return None, "review_listing"
    if before and before["employer_group"] != record["employer_group"] and not override:
        return None, "review_employer"
    if before and before["manual_reason"].startswith("Расширенная выборка.") and not (
            record["manual_reason"].startswith("Расширенная выборка.")):
        record["manual_reason"] = "Расширенная выборка. " + record["manual_reason"]
    return record, "ok"


def merge(current, inactive, observations, unavailable, companies, overrides, period, *, as_of=None):
    """as_of только для сетевой проверки. Импорт папки обрабатывает лишь переданные ID."""
    result = dict(current)
    inactive = dict(inactive)
    events = {key: "not_checked" for key in current}
    events.update(unavailable)
    owners = {normalize(v["description"]): key for key, v in current.items()}
    for key in sorted(observations, key=lambda k: (k not in current, k)):
        observed = observations[key]
        before = current.get(key)
        stamp = observed["captured_at"]
        previous = before or inactive.get(key)
        if previous and instant(stamp) <= instant(previous["captured_at"]):
            events[key] = "older_or_same"
            continue
        record, reason = classify(observed, before, companies, overrides, period)
        if reason in {"archived", "expired", "excluded"} and before:
            owners.pop(normalize(before["description"]))
            del result[key]
            inactive[key] = dict(captured_at=stamp, reason=reason)
        if not record:
            events[key] = reason
            continue
        text = normalize(record["description"])
        if owners.get(text, key) != key:
            events[key] = "duplicate_description"
            continue
        if before:
            owners.pop(normalize(before["description"]))
            fields = ("title", "employer", "employer_group", "role", "level", "experience", "salary",
                      "location", "description", "requirement_text", "key_skills", "valid_through", "published_at")
            events[key] = "changed" if any(before.get(k) != record.get(k) for k in fields) else "confirmed"
        else:
            events[key] = "reopened" if key in inactive else "new"
        owners[text] = key
        result[key] = record
        inactive.pop(key, None)

    if as_of:
        for key, row in list(result.items()):
            # Истечение срока по последней версии не означает подтверждённое закрытие.
            expires = date_bound(row.get("valid_through"), end=True)
            if expires and expires < instant(as_of):
                events[key] = "expired"
                inactive[key] = dict(captured_at=as_of, reason="expired")
                del result[key]
    if not result:
        raise ValueError("Получился пустой срез. Предыдущий срез сохранён.")
    validate_unique(result.values())
    return result, inactive, events
