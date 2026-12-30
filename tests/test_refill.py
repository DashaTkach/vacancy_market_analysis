"""Проверка добора без запросов к HH и без рабочей базы."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from vacancy_market import refill as rf
from vacancy_market import search
from vacancy_market.common import CONFIG, read_json


HTML = ('<div data-qa="vacancy-serp__vacancy"><a href="/vacancy/900000001" '
        'data-qa="serp-item__title">Junior бизнес-аналитик</a>'
        '<span data-qa="vacancy-serp__vacancy-employer-text">Сбер</span></div>')


def page(url, body):
    tab = Mock(url=url)
    tab.is_closed.return_value = False
    tab.content.return_value = body
    tab.close.side_effect = lambda: setattr(tab.is_closed, "return_value", True)
    return tab


class TestRefill(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.source = self.root / "search"
        self.raw = self.root / "raw"
        self.out = self.root / "out"
        for folder in (self.source, self.raw, self.out):
            folder.mkdir()
        config = self.root / "sample.json"
        config.write_bytes(CONFIG.read_bytes())
        stack.enter_context(patch.multiple(search, SOURCE=self.source, OUTPUT=self.out,
                                            RAW=self.raw, CONFIG=config))
        stack.enter_context(patch.multiple(rf, RAW=self.raw, CONFIG=config))
        self.plan = search.extra_queries(read_json(config))
        self.index = page("file:///refill.html", "")
        self.index.goto.side_effect = lambda target: setattr(self.index, "url", target)
        self.index.wait_for_timeout.side_effect = [None] * 5 + [AssertionError("loop")]

    def test_match_search_and_page(self):
        keys = [rf.query_key(url) for _, _, url in self.plan]
        self.assertNotIn(None, keys)
        self.assertEqual(len(set(keys)), 10)
        url = self.plan[0][2]
        self.assertEqual(rf.query_key(url.replace("hh.ru", "spb.hh.ru") + "&page=0"), keys[0])
        self.assertIsNone(rf.query_key(url.replace("hh.ru", "hh.ru.example.org")))
        self.assertIsNone(rf.query_key("https://hh.ru/vacancy/11"))
        self.assertNotEqual(rf.query_key(url + "&page=1"), keys[0])

    def test_no_overwrite(self):
        name = self.plan[0][0]
        self.assertTrue(rf.store_page(self.source, name, HTML)[0])
        self.assertFalse(rf.store_page(self.source, name, HTML + "!")[0])
        self.assertEqual((self.source / name).read_text(encoding="utf-8"), HTML)

    def test_skip_empty_and_existing(self):
        (self.source / self.plan[0][0]).write_text(HTML, encoding="utf-8")
        tab = page(self.plan[1][2], "<h1>Пусто</h1>")
        self.index.context.pages = [self.index, tab]
        def step(ms):
            if self.index.wait_for_timeout.call_count == 2:
                self.index.url += "#cards"
        self.index.wait_for_timeout.side_effect = step
        self.assertTrue(rf.watch_search(self.index, self.plan, self.source, RuntimeError))
        self.assertFalse((self.source / self.plan[1][0]).exists())
        self.assertEqual(rf.render(self.plan, self.source).count('target="_blank"'), 9)
        tab.close.assert_not_called()

    def test_stop_at_access_check(self):
        blocked = page(self.plan[0][2], "<title>Проверка безопасности</title>")
        second = page(self.plan[1][2], HTML)
        self.index.context.pages = [self.index, blocked, second]
        self.assertFalse(rf.watch_search(self.index, self.plan, self.source, RuntimeError))
        second.content.assert_not_called()
        self.assertFalse(list(self.source.iterdir()))

    def test_switch_to_cards_and_resume(self):
        # Десять вкладок в обратном порядке, в них повторяется одна вакансия.
        tabs = [page(url, HTML + f"<!--{name}-->") for name, _, url in reversed(self.plan)]
        fixture = Path(__file__).parent / "fixtures" / "900000001.html"
        card = page("https://hh.ru/vacancy/900000001", fixture.read_text(encoding="utf-8"))
        self.index.context.pages = [self.index, *tabs]
        def go(target):
            self.index.url = target
            if urlsplit(target).path.endswith("/cards.html"):
                self.index.context.pages = [self.index, card]
        self.index.goto.side_effect = go
        rf.run_session(self.index, RuntimeError)
        for name, _, _ in self.plan:
            self.assertIn(name, (self.source / name).read_text(encoding="utf-8"))
        self.assertTrue((self.raw / fixture.name).exists())
        card.close.assert_called_once()
        rf.run_session(self.index, RuntimeError)
        self.assertEqual(read_json(self.out / "summary.json")["selection_counts"], {"saved": 1})
        self.assertEqual(len(list(self.raw.glob("*.html"))), 1)
