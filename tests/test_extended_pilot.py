"""Проверка выделения основного и дополнительного разделов требований."""
import unittest
from vacancy_market.analysis import extract, load_dictionary
from vacancy_market.common import SKILLS
from vacancy_market.html_parser import extract_requirements, only_optional_headings


class TestExtendedPilot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dictionary = load_dictionary(SKILLS)

    def evaluate(self, description, tags=()):
        requirements, _ = extract_requirements(description)
        row = dict(vacancy_id="77", role="data", level="junior",
                   description=description, requirement_text=requirements)
        strict, _, _, unmatched, _ = extract([row], {"77": tags}, self.dictionary)
        return strict["77"], unmatched

    def test_primary_before_optional(self):
        for heading in ("Для нас важны", "Мы ждём, что ты", "Мы ожидаем, что вы",
                        "Вам подойдет вакансия, если у Вас есть"):
            with self.subTest(heading=heading):
                text = f"Вам предстоит:\nJira\n{heading}:\nSQL\nБудет плюсом: Hive\nМы предлагаем:\nPython"
                self.assertEqual(extract_requirements(text)[0], "SQL\nHive")
                self.assertEqual(self.evaluate(text)[0], {"sql", "hive"})
                self.assertFalse(only_optional_headings(text))

    def test_inline_and_stop(self):
        for stop in ("Вам предстоит", "Вам предстоит заниматься", "Что нужно делать"):
            text = f"Мы ждём, что ты: SQL\n{stop}: Python\nJira"
            self.assertEqual(extract_requirements(text)[0], "SQL")
        self.assertEqual(extract_requirements("Для нас важны идеи команды\nSQL")[0], "")

    def test_optional_warning(self):
        self.assertTrue(only_optional_headings("Опыт\nSQL\nБудет плюсом: Python"))
        self.assertFalse(only_optional_headings("Что мы предлагаем:\nОбучение"))
        self.assertFalse(only_optional_headings("Требования: SQL\nБудет плюсом: Python"))

    def test_domain_tag_deduplication(self):
        skills, unmatched = self.evaluate("Для нас важны: FineBI", [
            "fineBI", "кредитный процесс", "методология кредитного процесса",
            "Крупный бизнес", "Разработка бизнес-требований", "Продуктовая аналитика"])
        self.assertEqual(skills, {"finebi", "credit_process", "product_analytics", "requirement_analysis"})
        self.assertEqual([u["tag"] for u in unmatched], ["Крупный бизнес"])

    def test_skills_in_context(self):
        text = ("Для нас важны:\nСистемное и продуктовое мышление, навыки фасилитации\n"
                "Умение общаться с заказчиками и выявлять бизнес-требования\n"
                "Аргументировать выводы, навыки публичных выступлений")
        self.assertEqual(self.evaluate(text)[0], {"systems_thinking", "product_thinking",
            "facilitation", "stakeholders", "requirement_analysis", "negotiation", "public_speaking"})

    def test_roles_are_not_tools(self):
        self.assertFalse(self.evaluate(
            "Требования:\nОпыт работы как ML-инженер или продуктовый аналитик\n"
            "FineBI не нужен\nУсловия: предоставляем обучение Python")[0])
        self.assertEqual(self.evaluate("Требования: ML-модели, sklearn, scikit-learn, LLM")[0],
                         {"ml", "sklearn", "llm"})
