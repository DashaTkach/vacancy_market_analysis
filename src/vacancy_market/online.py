"""Необязательный HTTP-сбор для случаев, когда получено разрешение площадки.
Не имитирует браузер, не авторизуется, не обходит отказ/капчу/robots.txt.
"""
from __future__ import annotations

import time
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, urlencode, unquote
from urllib.request import build_opener, Request, HTTPRedirectHandler
from urllib.robotparser import RobotFileParser


class AccessStopped(RuntimeError):
    pass


def same_host(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and p.hostname in {"hh.ru", "www.hh.ru"} and p.port in (None, 443) and p.username is None


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not same_host(newurl) or any(x in newurl.casefold() for x in ("captcha", "/account/login", "account/signup")):
            raise AccessStopped("Перенаправление за разрешённые пределы или на проверку доступа; сбор остановлен")
        # Перенаправление на другой путь требует отдельной проверки robots.txt.
        original = urlparse(req.full_url)
        new = urlparse(newurl)
        if (original.path, original.query, original.hostname) != (new.path, new.query, new.hostname):
            raise AccessStopped("HTTP-перенаправление на другой ресурс; сбор остановлен")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def robots_wildcard_allows(raw: str, agent: str, url: str) -> bool:
    """Учёт шаблонов * и $ из robots.txt (RobotFileParser обрабатывает их не полностью)."""
    groups = []
    agents, rules = [], []
    for line in raw.splitlines():
        key, sep, value = line.split("#", 1)[0].partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        elif key in {"allow", "disallow"} and agents and value:
            rules.append((key, value))
    if agents:
        groups.append((agents, rules))
    selected, specificity = [], -1
    agent = agent.lower()
    for names, directives in groups:
        lengths = [len(name) if name != "*" else 0 for name in names if name and (name == "*" or name in agent)]
        if not lengths:
            continue
        length = max(lengths)
        if length > specificity:
            selected, specificity = list(directives), length
        elif length == specificity:
            selected.extend(directives)
    parsed = urlparse(url)
    path = unquote(parsed.path + ("?" + parsed.query if parsed.query else ""))
    matches = []
    for action, pattern in selected:
        pattern = unquote(pattern)
        anchored = pattern.endswith("$")
        pattern = pattern[:-1] if anchored else pattern
        regex = "^" + ".*".join(re.escape(part) for part in pattern.split("*")) + ("$" if anchored else "")
        if re.search(regex, path):
            matches.append((len(pattern.replace("*", "")), action == "allow"))
    # При совпадении одинаковой специфичности Allow имеет приоритет.
    return not matches or max(matches)[1]


class AuthorizedClient:
    AGENT = "VacancyMarketResearch"

    def __init__(self, contact: str, delay: float):
        if not contact.strip() or any(x in contact for x in ("\r", "\n")):
            raise ValueError("Укажите контакт исследователя в --contact")
        self.opener = build_opener(SafeRedirect())
        self.agent = f"{self.AGENT}/1.0 ({contact.strip()})"
        self.delay = max(4.0, float(delay))
        self.last = 0.0
        self.robots = RobotFileParser("https://hh.ru/robots.txt")
        # Без доступных правил robots не начинаем автоматизированный сбор.
        raw = self._fetch("https://hh.ru/robots.txt", check_robots=False)
        if "<html" in raw[:500].casefold():
            raise AccessStopped("robots.txt не получен как текст; сбор остановлен")
        self.robots_raw = raw
        self.robots.parse(raw.splitlines())
        robots_delay = self.robots.crawl_delay(self.AGENT) or 0
        rate = self.robots.request_rate(self.AGENT)
        self.delay = max(self.delay, float(robots_delay), rate.seconds / rate.requests if rate and rate.requests else 0)

    def _fetch(self, url: str, check_robots: bool = True) -> str:
        if not same_host(url):
            raise AccessStopped("URL вне разрешённого домена")
        if check_robots and (not self.robots.can_fetch(self.AGENT, url) or not robots_wildcard_allows(self.robots_raw, self.AGENT, url)):
            raise AccessStopped(f"robots.txt запрещает запрошенный адрес: {url}")
        time.sleep(max(0.0, self.delay - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        req = Request(url, headers={"User-Agent": self.agent, "Accept": "text/html,text/plain;q=0.9", "Accept-Language": "ru"})
        try:
            with self.opener.open(req, timeout=30) as response:
                if response.status != 200 or not same_host(response.geturl()):
                    raise AccessStopped("Неожиданный статус или адрес ответа")
                raw = response.read(12_000_001)
                if len(raw) > 12_000_000:
                    raise AccessStopped("Страница превышает лимит 12 МБ")
                encoding = response.headers.get_content_charset() or "utf-8"
                html = raw.decode(encoding, errors="replace")
        except HTTPError as exc:
            raise AccessStopped(f"HTTP {exc.code}; сбор остановлен. Retry-After: {exc.headers.get('Retry-After', 'нет')}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AccessStopped(f"Ошибка сети, сбор остановлен: {exc}") from exc
        # Не отправляем запросы после обнаружения блокирующей страницы.
        low = html.casefold()
        if any(s in low for s in ('data-qa="captcha', 'name="captcha', 'подтвердите, что вы не робот', 'подтвердите, что вы человек', '<title>captcha', 'access denied</title>', 'проверка безопасности</title>')):
            raise AccessStopped("Обнаружена CAPTCHA/ограничение доступа; сбор остановлен")
        return html

    def fetch(self, url: str) -> str:
        return self._fetch(url)


def search_url(query: str, page: int, config: dict) -> str:
    params = {"text": query, "search_field": "name", "area": config["area"], "period": config["period_days"],
              "items_on_page": config["items_per_page"], "page": page}
    return "https://hh.ru/search/vacancy?" + urlencode(params)
