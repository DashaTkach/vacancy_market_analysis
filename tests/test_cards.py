import tempfile
import unittest
from pathlib import Path

from vacancy_market.cards import choose, render, save
from vacancy_market.classification import employer_index
from vacancy_market.common import CONFIG, canonical_url, read_json


class TestCards(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(vacancy_id=str(900000001+i), role=role, group=group, title="<test>",
                          employer="Банк", status="candidate") for i, (role, group) in enumerate(
                              (("business", "Сбер"), ("product", "Т-Банк"), ("data", "Ozon Банк")))]
        self.banks = employer_index(read_json(CONFIG))

    def test_queue(self):
        rows = [dict(self.rows[0], status="saved", vacancy_id="4"), self.rows[0],
                dict(self.rows[0], vacancy_id="5"), *self.rows]
        queue = choose(rows, 3)
        self.assertEqual(list(queue.values()), self.rows)
        self.assertEqual(list(choose(rows, 3, 3)), ["5"])
        self.assertNotIn("<test>", render(queue))

    def test_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            for row in self.rows:
                name = row["vacancy_id"] + ".html"
                url = canonical_url(row["vacancy_id"])
                raw = (Path(__file__).parent / "fixtures" / name).read_bytes()
                args = Path(tmp), self.banks, {}
                self.assertFalse(save(b"<html/>", url, row, *args)[0])
                self.assertFalse(save(raw, url, dict(row, group="Other"), *args)[0])
                self.assertFalse(save(raw, url.replace("hh.ru", "example.org"), row, *args)[0])
                self.assertTrue(save(raw, url, row, *args)[0])
                self.assertFalse(save(raw+b" ", url, row, *args)[0])
                self.assertEqual((Path(tmp) / name).read_bytes(), raw)

    def test_batch_and_retry(self):
        from unittest.mock import Mock
        from vacancy_market.cards import capture
        queue = choose(self.rows, 3)
        tabs = [Mock(url="file:///cards.html"), Mock(url="https://hh.ru/vacancy/777")]
        for row in self.rows:
            key = row["vacancy_id"]
            tab = Mock(url=canonical_url(key))
            tab.content.return_value = (Path(__file__).parent / "fixtures" / (key + ".html")).read_text("utf-8")
            tabs.append(tab)
        context = Mock(pages=tabs)
        tabs[-1].content.side_effect = [RuntimeError("Loading"), tabs[-1].content.return_value]
        with tempfile.TemporaryDirectory() as tmp:
            capture(context, queue, Path(tmp), self.banks, {}, RuntimeError)
            self.assertEqual(list(queue), ["900000003"])
            capture(context, queue, Path(tmp), self.banks, {}, RuntimeError)
            self.assertFalse(queue)
            self.assertEqual(len(list(Path(tmp).glob("*.html"))), 3)
            tabs[1].content.assert_not_called()
            tabs[2].content.assert_called_once()

    def test_continuous_queue(self):
        rows = [dict(self.rows[i % 3], vacancy_id=str(i+1)) for i in range(41)]
        queue = choose(rows + rows, None)
        self.assertEqual(len(queue), 41)
        self.assertEqual(len(choose(rows, None, 10)), 31)
        self.assertEqual(render(queue, True).count('target="_blank"'), 41)
        self.assertNotIn("Enter", render(queue, True))
        self.assertIn("Enter", render(queue))

    def test_watch_opened_tabs(self):
        from unittest.mock import Mock
        from vacancy_market.cards import watch
        index = Mock(url="file:///cards.html")
        index.is_closed.return_value = False
        index.wait_for_timeout.side_effect = [None, RuntimeError("unexpected loop")]
        tabs = [Mock(url=canonical_url(r["vacancy_id"])) for r in self.rows]
        for tab, row in zip(tabs, self.rows):
            tab.is_closed.return_value = False
            tab.content.return_value = (Path(__file__).parent / "fixtures" /
                                        (row["vacancy_id"] + ".html")).read_text("utf-8")
        other = Mock(url="https://hh.ru/vacancy/888")
        other.is_closed.return_value = False
        index.context.pages = [index, other, *tabs]
        queue = choose(self.rows, None)
        with tempfile.TemporaryDirectory() as tmp:
            watch(index, queue, Path(tmp), self.banks, {}, RuntimeError)
            self.assertFalse(queue)
            self.assertEqual(len(list(Path(tmp).glob("*.html"))), 3)
        other.content.assert_not_called()
        other.close.assert_not_called()
        for tab in tabs:
            tab.close.assert_called_once()
        self.assertEqual(index.evaluate.call_count, 3)

    def test_watch_keeps_invalid_tab(self):
        from unittest.mock import Mock
        from vacancy_market.cards import watch
        index = Mock(url="file:///cards.html")
        index.is_closed.side_effect = [False, True]
        tab = Mock(url=canonical_url("900000001"))
        tab.is_closed.return_value = False
        tab.content.return_value = "<html></html>"
        index.context.pages = [index, tab]
        queue = choose(self.rows, 1)
        with tempfile.TemporaryDirectory() as tmp:
            watch(index, queue, Path(tmp), self.banks, {}, RuntimeError)
            self.assertEqual(len(queue), 1)
            self.assertFalse(list(Path(tmp).iterdir()))
            tab.close.assert_not_called()
