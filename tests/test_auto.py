"""Локальные тесты автоматического добора без сетевого доступа."""
import csv
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from vacancy_market import auto, finance, search, refill
from vacancy_market.common import CONFIG, read_json
from vacancy_market.online import AccessStopped

HTML = ('<div data-qa="vacancy-serp__vacancy"><a href="/vacancy/900000001" '
        'data-qa="serp-item__title">Junior бизнес-аналитик</a>'
        '<span data-qa="vacancy-serp__vacancy-employer-text">Сбер</span></div>')
CARD = (Path(__file__).parent / "fixtures/900000001.html").read_text(encoding="utf-8")


class TestAutomatic(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.raw, self.out, self.source = root / "raw", root / "output", root / "search"
        for path in (self.raw, self.out, self.source):
            path.mkdir()
        config = root / "sample.json"
        config.write_bytes(CONFIG.read_bytes())
        self.cfg = read_json(config)
        for mod in (finance, auto):
            stack.enter_context(patch.multiple(mod, CONFIG=config, RAW=self.raw, OUT=self.out))
        stack.enter_context(patch.multiple(search, CONFIG=config, RAW=self.raw, SOURCE=self.source,
                                           OUTPUT=self.out / "selection"))

    def test_plan(self):
        plan = finance.queries(self.cfg)
        keys = {refill.query_key(url) for _, _, url in plan}
        self.assertEqual(len(keys), len(plan))
        self.assertFalse(keys & {refill.query_key(url) for _, _, url in search.extra_queries(self.cfg)})
        self.assertEqual(len({name for name, _, _ in plan}), len(plan))

    def test_search_stop_archive_resume(self):
        fetch = Mock(side_effect=[HTML, CARD])
        auto.run(fetch, self.cfg, 1, [], [])
        self.assertEqual(fetch.call_count, 2)
        finance.archive()
        with ZipFile(self.out / "audit_finance.zip") as z:
            self.assertEqual(set(z.namelist()), {"candidates.csv", "summary.json", "vacancies.json"})
            records = json.loads(z.read("vacancies.json"))["vacancies"]
            self.assertEqual(len(records), 1)
        with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        no_requests = Mock()
        auto.run(no_requests, self.cfg, 1, records, rows)
        no_requests.assert_not_called()
        self.assertEqual((self.raw / "900000001.html").read_bytes(), CARD.encode())

    def test_exact_duplicate_then_continue(self):
        fetch = Mock(side_effect=[HTML + HTML.replace("900000001", "900000002"),
                                  CARD, CARD.replace("900000001", "900000002")])
        with patch.object(finance, "queries", return_value=finance.queries(self.cfg)[:1]):
            auto.run(fetch, self.cfg, 2, [], [])
        self.assertEqual(len(list(self.raw.glob("*.html"))), 1)
        self.assertEqual(read_json(self.out / "auto_progress.json")["skipped"]["900000002"],
                         "exact_description_duplicate")

    def test_resume_after_block(self):
        with self.assertRaises(AccessStopped):
            auto.run(Mock(side_effect=[HTML, AccessStopped("captcha")]), self.cfg, 1, [], [])
        search.run()
        with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        fetch = Mock(return_value=CARD)
        auto.run(fetch, self.cfg, 1, [], rows)
        fetch.assert_called_once_with("https://hh.ru/vacancy/900000001")

    def test_browser_limits(self):
        page = Mock(url="https://hh.ru/robots.txt")
        page.goto.return_value.status = 200
        page.goto.return_value.text.return_value = "User-agent: *\nDisallow: /search/"
        client = auto.Browser(page, 4)
        with self.assertRaises(AccessStopped):
            client.get("https://hh.ru/search/vacancy?text=test")
        self.assertEqual(page.goto.call_count, 1)
        client.last = 0
        page.goto.return_value.status = 429
        with self.assertRaises(AccessStopped):
            client.get("https://hh.ru/vacancy/900000001")
        page.content.assert_not_called()
        page.goto.return_value.status = 200
        client.last = 0
        page.url = "https://hh.ru/vacancy/900000001"
        page.content.return_value = "<title>Проверка безопасности</title>"
        with self.assertRaises(AccessStopped):
            client.get(page.url)

    def test_from_56_to_100(self):
        def card(n):
            return CARD.replace("900000001", str(n)).replace("Подготовка презентаций", f"Задача {n}")
        for n in range(900000001, 900000057):
            (self.raw / f"{n}.html").write_text(card(n), encoding="utf-8")
        records = auto.collection.collect_offline(self.raw, auto.employer_index(self.cfg), {})[0]
        self.assertEqual(len(records), 56)
        listing = "".join(HTML.replace("900000001", str(n)) for n in range(900000001, 900000110))
        def get(url):
            return listing if "/search/" in url else card(int(url.split("/")[-1]))
        fetch = Mock(side_effect=get)
        auto.run(fetch, self.cfg, 100, records, [])
        self.assertEqual(fetch.call_count, 45)
        finance.archive()
        with ZipFile(self.out / "audit_finance.zip") as z:
            corpus = json.loads(z.read("vacancies.json"))["vacancies"]
            self.assertEqual(len({r["description"] for r in corpus}), 100)
            self.assertEqual(len(corpus), 100)
            self.assertEqual(json.loads(z.read("summary.json"))["full_cards"], 100)
        self.assertFalse((self.out / "vacancies.sqlite3").exists())

    def test_direct_product_titles(self):
        from vacancy_market.classification import classify_role
        self.assertEqual(classify_role("Продакт-аналитик")[0], "product")
        self.assertEqual(classify_role("Аналитик по продукту")[0], "product")
        self.assertIsNone(classify_role("Кредитный аналитик")[0])
