"""Проверка отбора по локальной выдаче. Сеть и рабочая БД не требуются."""
from html import escape
import json
import unittest

from vacancy_market import search as hh
from vacancy_market.classification import employer_index, employer_key, enroll
from vacancy_market.common import CONFIG, read_json


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.banks = employer_index(read_json(CONFIG))

    def status(self, title, company, override=None):
        row = dict(vacancy_id="123", title=title, employer=company)
        return hh.candidate_status(row, self.banks, {}, {}, {"123": override or {}})[0]

    def test_exact_employers(self):
        for name in ("ОТП Банк. Бизнес", "Сбер. Экспертам и руководителям",
                     "Московский Кредитный Банк. Эксперты", "РЕАЛИСТ БАНК",
                     "МТС Банк. Бизнес и процессы", "Азиатско-Тихоокеанский Банк"):
            self.assertIn(employer_key(name), self.banks)
            self.assertEqual(self.status("Бизнес-аналитик", name), "candidate")
        self.assertEqual(self.status("Бизнес аналитик", "ООО Новый Банк ХХХ"), "review")

    def test_scope_and_hybrids(self):
        for title in ("Системный/Бизнес-аналитик", "Бизнес-аналитик / владелец",
                      "Бизнес-аналитик проекта / Специалист по работе с СКЗИ"):
            self.assertEqual(self.status(title, "Сбер"), "review")
        self.assertEqual(self.status("Бизнес-аналитик KYC/AML", "Сбер"), "candidate")
        self.assertEqual(self.status("Преподаватель в ИТ-школу (бизнес-аналитика)", "Сбер"), "excluded")
        self.assertEqual(self.status("Бизнес-аналитик", "ООО ПСБ Страхование"), "excluded")
        self.assertEqual(self.status("Бизнес-аналитик", "Сбербанк АСТ"), "excluded")
        self.assertEqual(self.status("Бизнес-аналитик, Ozon Страхование", "Ozon Банк"), "review")

    def test_full_card_and_override(self):
        record = dict(vacancy_id="123", title="Бизнес-аналитик/владелец", employer="МТС Банк. Бизнес и процессы",
                      captured_at="2026-03-01T10:00:00+03:00", experience="1–3 года")
        self.assertEqual(enroll(record, self.banks, {}), (None, "second_position"))
        manual = {"123": {"role": "business", "decision": "include", "reason": "Проверены задачи"}}
        self.assertEqual(enroll(record, self.banks, manual)[1], "accepted")
        self.assertEqual(enroll(dict(record, archived=True), self.banks, manual)[1], "archived")
        self.assertEqual(self.status(record["title"], record["employer"], manual["123"]), "candidate")
        self.assertEqual(self.status("Аналитик данных", "Сбер", {"decision": "exclude"}), "excluded")

    def test_diagnostics_by_id(self):
        body = "<p>Требования</p><p>SQL</p>" + "x" * 510
        state = {"vacancySearchResult": {"vacancies": [
            {"vacancyId": 123, "details": {"descriptionHtml": body, "keySkills": [{"name": "Python"}]}},
            {"vacancyId": 124, "snippet": {"requirement": "Excel"}, "company": {"description": body}},
            {"vacancyId": 125, "details": {"vacancyId": 126, "description": body}}]},
            "profile": {"id": 124, "description": body}, "secret": "abc"}
        html = '<template id="HH-Lux-InitialState">' + escape(json.dumps(state)) + '</template>'
        html += '<script type="application/ld+json">' + json.dumps(
            {"@type": "JobPosting", "url": "https://hh.ru/vacancy/123", "description": "abc"}) + '</script>'
        seen = {}
        for _ in range(2):
            rows, status = hh.parse_list(html, seen)
            self.assertEqual((len(rows), status), (3, "ok"))
        d = hh.diagnostics(seen)
        self.assertEqual([d[k] for k in ("description", "description_500plus", "requirements_section",
                                          "short_text", "skills_field", "jsonld", "embedded")], [1,1,1,1,1,1,3])
        self.assertNotIn("abc", json.dumps(d))
        self.assertFalse(d["parse_warning"])

    def test_dom_diagnostics(self):
        html = ('<div data-qa="vacancy-serp__vacancy"><a href="/vacancy/123" '
                'data-qa="serp-item__title">Аналитик данных</a>'
                '<div data-qa="vacancy-serp__vacancy-description">SQL</div></div>')
        seen = {}
        self.assertEqual(hh.parse_list(html, seen)[1], "ok")
        self.assertEqual(hh.diagnostics(seen)["description"], 1)
        self.assertEqual(hh.parse_list("<h1>Проверка безопасности</h1>", seen)[1], "access_check")
