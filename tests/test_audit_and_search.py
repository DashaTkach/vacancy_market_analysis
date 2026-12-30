"""Проверка добора, банковских навыков и противоречивых заголовков."""
import unittest
from urllib.parse import parse_qs, urlparse
from vacancy_market.analysis import extract, load_dictionary
from vacancy_market.common import CONFIG, SKILLS, read_json
from vacancy_market.html_parser import extract_requirements
from vacancy_market.search import extra_queries


class TestAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dictionary = load_dictionary(SKILLS)

    def match(self, text, tags=()):
        sample = dict(vacancy_id="7", role="business", level="middle",
                      requirement_text=extract_requirements(text)[0], description=text)
        strict, _, _, _, _ = extract([sample], {"7": list(tags)}, self.dictionary)
        return strict["7"]

    def test_inconsistent_headings(self):
        text = ("Чем предстоит заниматься:\nПодготовка презентаций\n"
                "Чем предстоит заниматься:\nВысшее образование;\nОпыт работы от двух лет;\n"
                "Знание Excel\nБудет плюсом:\nНавыки коммуникации\n"
                "Наши пожелания к кандидатам:\nОформление на срочный трудовой договор;\nМенторство")
        self.assertEqual(self.match(text), {"excel", "communication"})

    def test_no_invented_requirements(self):
        self.assertEqual(self.match("Чем нужно заниматься:\nSQL и Python"), set())
        self.assertEqual(self.match("Чем предстоит заниматься:\nВысшее образование\nSQL"), set())
        self.assertEqual(self.match("Требования:\nОформление ТЗ\nSQL"), {"technical_spec", "sql"})

    def test_abs_and_lists(self):
        text = ("Нам важно:\nОпыт работы с АБС «ЦФТ Банк» (ИБСО)\n"
                "Навыки подготовки пояснительных записок, обоснований, требований, технических заданий")
        self.assertEqual(self.match(text, ["ИБСО", "ЦФТ"]),
                         {"abs_core", "cft_ibso", "technical_spec", "requirement_analysis"})

    def test_tags_are_not_titles(self):
        self.assertFalse(self.match("Требования: опыт бизнес-аналитика", ["Брокер", "аналитик", "B2B"]))
        self.assertEqual(self.match("", ["бизнес-аналитика", "ЗПИФ", "ОПИФ", "Антифрод"]),
                         {"business_analysis", "investment_funds", "antifraud"})

    def test_search_plan(self):
        config = read_json(CONFIG)
        plan = extra_queries(config)
        self.assertEqual(len(plan), 10)
        self.assertEqual(len(set(n for n, _, _ in plan)), len(plan))
        self.assertEqual(len(set(url for _, _, url in plan)), len(plan))
        for name, _, url in plan:
            self.assertRegex(name, r"^[a-z_]+0[12]\.html$")
            p = urlparse(url)
            self.assertEqual((p.scheme, p.hostname, p.path), ("https", "hh.ru", "/search/vacancy"))
            qs = parse_qs(p.query)
            self.assertIn('NAME:', qs['text'][0])
            self.assertEqual(int(qs['area'][0]), config["area"])
            self.assertEqual(int(qs['period'][0]), config["period_days"])
            self.assertEqual(int(qs.get("page", ["0"])[0]), int(name.endswith("02.html")))
