"""Полный цикл при запрете поиска, без сетевых обращений."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from vacancy_market import auto, catalog, finance, search
from vacancy_market.common import CONFIG, read_json, utc_now
from vacancy_market.online import AccessStopped
from tests.test_auto import HTML, CARD


def detail(key="900000001"):
    return CARD.replace("900000001", key).replace("</body>", '<time data-qa="vacancy-date">' + utc_now() + '</time></body>')


class TestCatalog(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.raw, self.out, self.source = root / "raw", root / "output", root / "search"
        for path in (self.raw, self.out, self.source):
            path.mkdir()
        self.config = root / "sample.json"
        self.config.write_bytes(CONFIG.read_bytes())
        self.stack.enter_context(patch.multiple(search, CONFIG=self.config, SOURCE=self.source,
                                                 OUTPUT=self.out / "selection", RAW=self.raw))
        self.stack.enter_context(patch.multiple(finance, RAW=self.raw, CONFIG=self.config, OUT=self.out))
        self.stack.enter_context(patch.multiple(catalog, SOURCES={}, PAGES=("data-analyst",)))
        self.client = Mock()
        self.client.allowed.side_effect = lambda url: "/search/" not in url
        self.url = catalog.ROOT + "data-analyst"

    def run_catalog(self, rows=(), target=1, records=()):
        catalog.collect(self.client, self.config, self.raw, self.out, target, records, rows)
        return read_json(self.out / "catalog_progress.json")

    def test_pagination_and_preflight(self):
        html = ('<a href="https://foo.ru/vacancies/data-analyst?page=1">2</a>'
                '<a href="/search/vacancy?page=1">2</a>'
                '<a href="/vacancies/data-analyst?page=2">3</a>'
                '<a href="?page=1&amp;hhtmFrom=vacancy_search_list">2</a>')
        nxt = self.url + "?page=1&hhtmFrom=vacancy_search_list"
        self.assertEqual(catalog.next_page(self.url, html), nxt)
        self.client.get.side_effect = [HTML.replace("Сбер", "Не банк") + html,
                                       HTML.replace("900000001", "900000002"), detail("900000002")]
        stats = self.run_catalog()
        self.assertEqual(stats["unique"], 1)
        self.assertEqual([x.args[0] for x in self.client.get.call_args_list],
                         [self.url, nxt, "https://hh.ru/vacancy/900000002"])
        self.assertEqual(stats["status"], "target")
        self.assertTrue((self.raw / "900000002.html").is_file())

    def test_denied_catalog_not_requested(self):
        self.client.allowed.side_effect = lambda url: "/vacancy/" in url
        self.assertEqual(self.run_catalog()["pages"][0]["status"], "robots_denied")
        self.client.get.assert_not_called()

    def test_review_not_in_sample(self):
        (self.raw / "900000001.html").write_text(detail(), encoding="utf-8")
        rows = [dict(vacancy_id="900000002", title="Аналитик данных / Data Scientist", group="Сбер",
                     employer="Сбер", status="review", reason="second_position", source_page="old.html", role="data")]
        self.client.get.side_effect = [None, detail("900000002")]
        self.run_catalog(rows)
        finance.archive()
        with ZipFile(self.out / "audit_finance.zip") as z:
            self.assertEqual(len(json.loads(z.read("vacancies.json"))["vacancies"]), 1)
            self.assertEqual(json.loads(z.read("review_only.json"))[0]["vacancy_id"], "900000002")
            self.assertIn("catalog_progress.json", z.namelist())
            self.assertFalse(any(f.endswith(".html") for f in z.namelist()))
        self.assertFalse((self.raw / "900000002.html").exists())

    def test_no_date_and_expired(self):
        self.client.get.side_effect = [HTML, CARD]
        self.assertEqual(self.run_catalog()["counts"], {"review": 1})
        self.assertFalse(list(self.raw.glob("*.html")))

    def test_recover_after_stop(self):
        self.client.get.side_effect = [HTML, AccessStopped("HTTP 429")]
        with self.assertRaises(AccessStopped):
            self.run_catalog()
        self.assertEqual(read_json(self.out / "catalog_progress.json")["reason"], "HTTP 429")
        search.run()
        import csv
        with (search.OUTPUT / "candidates.csv").open(encoding="utf-8-sig") as src:
            rows = list(csv.DictReader(src))
        self.client.get.side_effect = [detail()]
        self.assertEqual(self.run_catalog(rows)["unique"], 1)

    def test_data_title_listing(self):
        page = Mock(url="https://hh.ru/robots.txt")
        page.goto.return_value.status = 200
        page.goto.return_value.text.return_value = "User-agent: *\nDisallow: /search/"
        browser = auto.Browser(page, 4)
        browser.last = 0
        page.url = self.url
        page.content.return_value = HTML
        self.assertEqual(browser.get(self.url), HTML)
        self.assertFalse(browser.allowed("https://hh.ru/search/vacancy?text=abc"))

    def test_seed_and_duplicate_title(self):
        self.client.get.side_effect = [None, detail(), detail("900000002")]
        with patch.object(catalog, "SOURCES", {"900000001": ("test", "Сбер", "business"),
                                                "900000002": ("test", "Сбер", "business")}):
            stats = self.run_catalog(target=2)
        self.assertEqual(stats["counts"], {"saved": 1, "exact_description_duplicate": 1})

    def test_links_on_existing_cards_are_only_hints(self):
        (self.raw / "900000003.html").write_text(detail("900000003") + HTML + HTML, encoding="utf-8")
        self.client.get.side_effect = [detail().replace("Подготовка презентаций", "Формирование отчётов")]
        report = self.run_catalog(records=[dict(source_file="900000003.html", vacancy_id="900000003",
                                                description="Оригинал")], target=2)
        self.client.get.assert_called_once_with("https://hh.ru/vacancy/900000001")
        self.assertEqual(report["origins"]["900000001"], "related:900000003")
        self.assertEqual(report["unique"], 2)

    def test_review_and_manual_exclusion(self):
        row = dict(vacancy_id="900000001", employer="Сбер", title="Аналитик качества данных",
                   role="", group="Сбер", status="review", reason="missing_title_or_conflicting_records",
                   source_page="old.html")
        self.assertEqual(catalog.review_reason(row), row["reason"])
        (self.config.parent / "overrides.csv").write_text(
            "vacancy_id,role,employer_group,level,decision,reason\n900000001,,,,exclude,duplicate\n",
            encoding="utf-8")
        self.client.get.return_value = None
        self.run_catalog(rows=[row])
        self.client.get.assert_called_once_with(self.url)

    def test_restricted_card_then_open(self):
        self.client.get.side_effect = [HTML + HTML.replace("900000001", "900000002"),
                                       catalog.RestrictedCard("900000001"), detail("900000002")]
        report = self.run_catalog()
        self.assertEqual(report["unique"], 1)
        self.assertEqual(report["skipped"]["900000001"], "restricted_card")
        self.assertNotIn("current", report)
        self.assertFalse((self.raw / "900000001.html").exists())
        self.client.get.reset_mock()
        self.run_catalog()
        self.client.get.assert_not_called()

    def test_restriction_vs_global_block(self):
        page = Mock(url="https://hh.ru/robots.txt")
        response = page.goto.return_value
        response.status = 200
        response.text.return_value = "User-agent: *\nDisallow: /search/"
        browser = auto.Browser(page, 4)
        page.url = "https://hh.ru/vacancy/900000001"
        response.status = 403
        body = page.locator.return_value.inner_text
        body.return_value = "Эта страница доступна не всем\nЧтобы увидеть, доступна ли она вам, войдите в личный кабинет"
        browser.last = 0
        with self.assertRaises(catalog.RestrictedCard):
            browser.get(page.url)
        body.return_value = "Forbidden"
        browser.last = 0
        with self.assertRaisesRegex(AccessStopped, "HTTP 403"):
            browser.get(page.url)
        page.url = self.url
        browser.last = 0
        with self.assertRaisesRegex(AccessStopped, "HTTP 403"):
            browser.get(page.url)

    def test_unknown_denial_stops_and_keeps_id(self):
        self.client.get.side_effect = [HTML, AccessStopped("HTTP 403")]
        with self.assertRaises(AccessStopped):
            self.run_catalog()
        report = read_json(self.out / "catalog_progress.json")
        self.assertEqual(report["current"]["vacancy_id"], "900000001")
        self.assertNotIn("900000001", report["skipped"])
