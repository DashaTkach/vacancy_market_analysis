"""Проверка заголовков, словаря и единицы счёта на коротких примерах."""
import unittest
from collections import defaultdict

from vacancy_market.analysis import extract, load_dictionary, profile
from vacancy_market.common import SKILLS
from vacancy_market.html_parser import extract_requirements, parse_vacancy


class TestRequirementSections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dictionary = load_dictionary(SKILLS)

    def evaluate(self, text, tags=()):
        sample = dict(vacancy_id="42", role="business", level="middle",
                      requirement_text=extract_requirements(text)[0], description=text)
        matches, _, evidence, extras, covered = extract(
            [sample], defaultdict(list, {"42": list(tags)}), self.dictionary)
        return sample, matches, evidence, extras, covered

    def test_what_matters_and_benefits(self):
        html = ('<link rel="canonical" href="https://hh.ru/vacancy/42">'
                '<h1 data-qa="vacancy-title">Бизнес-аналитик</h1>'
                '<span data-qa="vacancy-company-name">Учебный банк</span>'
                '<div data-qa="vacancy-description">'
                '<p>Ключевые задачи:</p><p>Разработка на Python</p>'
                '<p><b>Что важно для нас:</b></p>'
                '<li>Навыки моделирования процессов (IDEF0, BPMN)</li>'
                '<li>Оптимизация процессов</li><li>Знание BI-систем</li>'
                '<p>Что предлагаем:</p><p>Обучение SQL</p></div>')
        row = parse_vacancy(html)
        self.assertEqual(len(row["requirement_text"].splitlines()), 3)
        _, matches, _, _, _ = self.evaluate(row["description"])
        self.assertEqual(matches["42"], {"idef0", "bpmn", "process_model", "process_optimization", "bi"})

    def test_candidate_wording_and_stop(self):
        for heading in ("Что мы ждем от кандидата:", "Что мы ждём от кандидата?",
                        "Что ожидаем от соискателя", "Что важно для нас", "Что для нас важно:",
                        "Мы ожидаем от кандидата", "Нам важно:", "Что мы ждем от тебя"):
            with self.subTest(heading=heading):
                text = "Задачи: Excel\n" + heading + "\nSQL\nКлючевые задачи: Python\nJira"
                self.assertEqual(extract_requirements(text), ("SQL", "description_section"))
        text = "Что мы ждём от кандидата: SQL\nЧем ты будешь заниматься:\nPython"
        self.assertEqual(extract_requirements(text)[0], "SQL")
        self.assertEqual(extract_requirements("Что важно для нас обсудить на встрече\nSQL")[0], "")

    def test_optional_section_and_names(self):
        text = ("Что важно для нас:\nIDEF 0 и BPMN\nЧто предлагаем: гибкий график\n"
                "Будет плюсом: Jira\nУсловия работы:\nSQL")
        self.assertEqual(extract_requirements(text)[0], "IDEF 0 и BPMN\nJira")
        self.assertEqual(self.evaluate(text)[1]["42"], {"idef0", "bpmn", "jira"})

    def test_banking_and_process_tags(self):
        tags = ["Анализ бизнес-процессов", "Описание бизнес-процессов", "KYC", "AML",
                "Подготовка презентаций", "Анализ данных", "Бизнес-анализ"]
        _, matches, _, extras, _ = self.evaluate(
            "Что мы ждем от кандидата:\nОпыт KYC/AML, 115-ФЗ, подготовки ТЗ и постановки задач", tags)
        self.assertFalse(extras)
        self.assertEqual(matches["42"], {"process_analysis", "process_model", "kyc", "aml",
            "presentation_preparation", "data_analysis", "business_analysis", "bank_regulation",
            "technical_spec", "task_setting"})

    def test_distinct_mention_in_text_and_tags(self):
        row, strict, evidence, _, covered = self.evaluate(
            "Что мы ждем от кандидата:\nKYC и AML\nKYC и BPMN", ["KYC", "BPMN", "KYC"])
        self.assertEqual({e["source"] for e in evidence if e["skill_id"] == "kyc"}, {"tag", "requirement"})
        result = profile([row], self.dictionary, strict, covered, [("business", "middle")])
        self.assertEqual(next(r for r in result if r["skill_id"] == "kyc")["n_with_skill"], 1)

    def test_soft_skills_and_negatives(self):
        text = ("Что мы ждём от кандидата:\nВнимательность к деталям, структурность, "
                "самостоятельность и ответственность за результат.")
        self.assertEqual(self.evaluate(text)[1]["42"],
                         {"attention", "structured_thinking", "independence", "responsibility"})
        self.assertFalse(self.evaluate(
            "Требования:\nБизнес-аналитик, YAML, структурность данных, SQL не нужен")[1]["42"])
        self.assertFalse(self.evaluate("Ключевые задачи:\nПодготовка ТЗ\nЧто предлагаем:\nBPMN")[1]["42"])

    def test_presentation_is_not_public_speaking(self):
        text = ("Нам важно:\nНавыки подготовки понятных емких наглядных презентаций (PowerPoint)\n"
                "Работа с большими массивами данных\nПонимание процессов разработки")
        self.assertFalse(self.evaluate("Требования: подготовка данных для презентаций")[1]["42"])
        self.assertEqual(self.evaluate(text)[1]["42"], {"presentation_tools", "presentation_preparation",
                         "large_datasets", "development_process"})


if __name__ == "__main__":
    unittest.main()
