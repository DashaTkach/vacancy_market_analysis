"""Обезличенные примеры вёрстки. Сеть и пользовательские HTML для этих тестов не нужны."""
from __future__ import annotations

import json
import unittest
from collections import defaultdict
from html import escape

from vacancy_market.analysis import extract, load_dictionary
from vacancy_market.classification import classify_level
from vacancy_market.common import SKILLS
from vacancy_market.html_parser import parse_vacancy, extract_requirements


def card(terms="", *, extra="", description="<p>Требования: SQL</p>"):
    return (
        '<link rel="canonical" href="https://hh.ru/vacancy/501">'
        '<h1 data-qa="vacancy-title">Бизнес-аналитик</h1>'
        '<div data-qa="vacancy-company-name">Учебный банк</div>'
        '<div data-qa="vacancy-header-schedule">График 5/2, рабочие часы 8</div>'
        '<div data-qa="vacancy-header-terms"><div>Условия</div>'
        f'<p>{terms}</p></div><div data-qa="vacancy-description">{description}</div>{extra}'
    )


def state(vid, code, tags):
    data = {"vacancyView": {"vacancyFull": {"vacancy": {
        "vacancyId": vid, "workExperience": code, "keySkills": tags,
    }}}, "other": {"keySkills": ["Внешний тег"]}}
    return '<template id="HH-Lux-InitialState">' + escape(json.dumps(data)) + '</template>'


class TestVacancyMarkup(unittest.TestCase):
    def test_terms_separated_from_place_and_schedule(self):
        html = card('Опыт 1–3 года<!-- -->&nbsp;<span>·</span> Работа в офисе')
        r = parse_vacancy(html)
        self.assertEqual(r["experience"], "1–3 года")
        self.assertEqual(classify_level(r["title"], r["experience"]), ("junior", "experience_proxy"))

    def test_variants(self):
        examples = {"Нет опыта": "junior", "Без опыта работы": "junior",
                    "Опыт не требуется": "junior", "Опыт работы: от 1 года до 3 лет": "junior",
                    "Опыт 3—6 лет": "middle", "Опыт более 6 лет": "senior"}
        for label, expected in examples.items():
            with self.subTest(label=label):
                r = parse_vacancy(card("Удалённо · " + label + " · Полный день"))
                self.assertEqual(classify_level(r["title"], r["experience"]), (expected, "experience_proxy"))

    def test_experience_from_same_card_only(self):
        r = parse_vacancy(card(extra=state(501, "between3And6", [{"name": "SQL"}, "SQL", "Excel"])))
        self.assertEqual(r["experience"], "3–6 лет")
        self.assertEqual(r["key_skills"], ["SQL", "Excel"])
        r = parse_vacancy(card("Удалённо", extra=state(502, "moreThan6", ["Иное"]),
                               description="<p>Нашей компании 3–6 лет.</p>"))
        self.assertEqual(r["experience"], "")
        self.assertEqual(r["key_skills"], [])
        self.assertEqual(classify_level(r["title"], r["experience"])[0], "unknown")

    def test_requirements_and_boundaries(self):
        desc = ("<p>Задачи:</p><li>Python</li><p><strong>Нам важно:</strong></p>"
                "<li>Excel, Power Query, Power BI и сводные таблицы.</li>"
                "<li>Усидчивость, макросы и внимательность к деталям.</li>"
                "<p>Мы предлагаем:</p><li>Бесплатное обучение SQL</li>")
        row = parse_vacancy(card(description=desc, extra=state("501", "between1And3", [])))
        self.assertEqual(row["key_skills"], [])
        self.assertEqual(row["requirement_source"], "description_section")
        self.assertEqual(len(row["requirement_text"].splitlines()), 2)
        row.update(role="business", level="junior")
        strict, _, evidence, _, _ = extract([row], defaultdict(list), load_dictionary(SKILLS))
        self.assertEqual(strict["501"], {"excel", "power_bi", "power_query", "pivot_tables",
                                        "perseverance", "attention", "macros"})
        self.assertEqual({e["source"] for e in evidence}, {"requirement"})

    def test_inline_headers(self):
        text = "Задачи: Python\nНам важно: SQL\nЧто мы предлагаем: Excel"
        self.assertEqual(extract_requirements(text), ("SQL", "description_section"))
        self.assertEqual(extract_requirements("Нам важно работать с заказчиками\nSQL"),
                         ("", "not_identified"))

    def test_priority_and_bad_state(self):
        extra = ('<template id="HH-Lux-InitialState">{invalid}</template>'
                 '<div data-qa="vacancy-view-raw-address"><div>Город,<span>Метро</span></div>'
                 '<div>Улица, 5</div></div>')
        r = parse_vacancy(card("Опыт 1–3 года", extra=extra))
        self.assertEqual(r["location"], "Город, Метро, Улица, 5")
        self.assertEqual(classify_level("Senior Data Analyst", r["experience"]),
                         ("senior", "explicit_title"))
        self.assertEqual(classify_level("Middle/Senior Data Analyst", r["experience"])[0], "unknown")


if __name__ == "__main__":
    unittest.main()
