"""Регрессии по заголовкам и навыкам. Используются короткие синтетические примеры."""
import unittest

from vacancy_market.analysis import extract, load_dictionary
from vacancy_market.common import SKILLS
from vacancy_market.html_parser import extract_requirements


class TestPilotSkills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dictionary = load_dictionary(SKILLS)

    def matches(self, text):
        row = dict(vacancy_id="1", role="data", level="junior", requirement_text=text,
                   description=text)
        return extract([row], {"1": []}, self.dictionary)[0]["1"]

    def test_plural_heading(self):
        for heading in ("Наши пожелания к кандидатам", "Требования к кандидатам",
                        "Пожелания к соискателям", "Требования к соискателям"):
            text = f"Задачи\nExcel\n{heading}: BRD\nSQL\nЧто мы предлагаем\nPython"
            self.assertEqual(extract_requirements(text)[0], "BRD\nSQL")
        self.assertEqual(extract_requirements("Обсуждаем пожелания к кандидатам\nSQL")[0], "")

    def test_soft_skills(self):
        self.assertEqual(self.matches("Проактивность, дисциплина и умение договариваться"),
                         {"initiative", "discipline", "negotiation"})
        self.assertFalse(self.matches("Финансовая дисциплина и дисциплина платежей"))
        self.assertEqual(self.matches("Согласование требований с несколькими подразделениями"),
                         {"stakeholders", "requirement_analysis"})
        self.assertNotIn("stakeholders", self.matches("Согласование требований"))

    def test_excel_toolpak(self):
        self.assertEqual(self.matches("Excel (пакет анализа данных)"), {"excel", "excel_toolpak"})
        self.assertIn("data_analysis", self.matches("Excel, пакет анализа данных и анализ данных"))
        self.assertFalse(self.matches("Вакансия data-аналитика"))

    def test_data_tools(self):
        self.assertEqual(self.matches("GreenPlum, NoSQL, SQLAlchemy, Hadoop, pyodbc, openpyxl, APScheduler"),
                         {"greenplum", "nosql", "sqlalchemy", "hadoop", "pyodbc", "openpyxl", "apscheduler"})
        self.assertEqual(self.matches("PG SQL, PostgreSQL, оптимизация запросов, оконные функции"),
                         {"sql", "postgresql", "query_optimization", "window_functions"})
        self.assertEqual(self.matches("Витрины данных, математическое моделирование, работа с большим объемом данных"),
                         {"data_marts", "math_modeling", "large_datasets"})

    def test_business_and_product(self):
        self.assertEqual(self.matches("BRD, финансовый учёт, блокчейн, цифровые валюты"),
                         {"brd", "financial_accounting", "blockchain", "digital_currency"})
        self.assertEqual(self.matches("Согласование бизнес-и функциональных требований, ИИ-инструменты"),
                         {"requirement_analysis", "ai_tools"})
        self.assertNotIn("ai_tools", self.matches("ИИ-инструменты не требуются"))
