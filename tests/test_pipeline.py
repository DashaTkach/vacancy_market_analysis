from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from vacancy_market.collection import main as collect, collect_offline
from vacancy_market.db_init import main as create
from vacancy_market.db_load import load
from vacancy_market.analysis import analyze, extract, load_dictionary, profile, main as analyze_cli
from vacancy_market.classification import classify_level, classify_role, employer_index
from vacancy_market.common import CONFIG, SKILLS, read_json
from vacancy_market.html_parser import parse_vacancy, ParseError, search_links
from vacancy_market.online import AuthorizedClient, AccessStopped, robots_wildcard_allows

FIX = Path(__file__).parent / "fixtures"


def html(vid, title, employer="Сбер", experience="3–6 лет", body="<p>Требования:</p><p>SQL, Python. Командная работа.</p>", extra=""):
    return f'''<html><head><link rel="canonical" href="https://hh.ru/vacancy/{vid}"></head><body><h1 data-qa="vacancy-title">{title}</h1><span data-qa="vacancy-company-name">{employer}</span><span data-qa="vacancy-experience">{experience}</span><div data-qa="vacancy-description">{body}</div>{extra}</body></html>'''


class TestParser(unittest.TestCase):
    def test_dom(self):
        data = parse_vacancy((FIX / "900000001.html").read_text(encoding="utf-8"))
        self.assertEqual(data["vacancy_id"], "900000001")
        self.assertEqual(data["key_skills"], ["SQL", "BPMN"])
        self.assertIn("SQL, BPMN", data["requirement_text"])
        self.assertNotIn("Power BI", data["requirement_text"])
        self.assertEqual(data["employer"], "Сбер")

    def test_jsonld(self):
        data = parse_vacancy((FIX / "900000002.html").read_text(encoding="utf-8"))
        self.assertEqual(data["employer"], "Т-Банк")
        self.assertEqual(data["location"], "Москва")
        self.assertIn("A/B", data["requirement_text"])
        self.assertEqual(data["key_skills"], ["Python", "SQL"])

    def test_conflicting_id_and_invalid_page(self):
        with self.assertRaises(ParseError):
            parse_vacancy(html(123, "Аналитик данных"), filename_id="124")
        with self.assertRaises(ParseError):
            parse_vacancy("<html><h1>Проверка безопасности</h1></html>", filename_id="1")

    def test_search_links_canonical(self):
        page = '<a href="/vacancy/123?query=x">one</a><a href="https://spb.hh.ru/vacancy/123">two</a><a href="https://hh.ru.evil/vacancy/456">bad</a><a href="/vacancy/999">three</a>'
        self.assertEqual(search_links(page), ["https://hh.ru/vacancy/123", "https://hh.ru/vacancy/999"])

    def test_role_level(self):
        self.assertEqual(classify_role("Бизнес-аналитик"), ("business", "title"))
        self.assertEqual(classify_role("Lead product analyst")[0], "product")
        self.assertIsNone(classify_role("Бизнес-аналитик / системный аналитик")[0])
        self.assertEqual(classify_level("Junior Data Analyst", "более 6 лет"), ("junior", "explicit_title"))
        self.assertEqual(classify_level("Data Analyst", "Опыт работы: 3–6 лет"), ("middle", "experience_proxy"))
        self.assertEqual(classify_level("Middle/Senior Data Analyst", "3–6 лет")[0], "unknown")

    def test_robots_wildcard(self):
        rules="User-agent: *\nDisallow: /search/*\nAllow: /search/vacancy$"
        self.assertFalse(robots_wildcard_allows(rules, "VacancyMarketResearch", "https://hh.ru/search/vacancy?text=analyst"))
        self.assertTrue(robots_wildcard_allows(rules, "VacancyMarketResearch", "https://hh.ru/search/vacancy"))

    def test_online_robot_refusal(self):
        with patch.object(AuthorizedClient, "_fetch", return_value="User-agent: *\nDisallow: /search/"):
            c = AuthorizedClient("research@example.invalid", 4)
        with self.assertRaises(AccessStopped):
            c.fetch("https://hh.ru/search/vacancy?text=analyst")


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.raw = self.root / "raw"; self.raw.mkdir()
        self.out = self.root / "out"; self.db = self.out / "vacancies.sqlite3"
        self.profile_dir = self.out / "analysis"

    def tearDown(self):
        self.temp.cleanup()

    def collect(self):
        return collect(["--input-dir",str(self.raw),"--output-dir",str(self.out),"--overwrite"])

    def run_pipeline(self):
        self.assertEqual(create(["--db",str(self.db)]),0)
        self.assertEqual(self.collect(),0)
        return load(self.out / "vacancies.json", self.db)

    def read_csv(self,filename):
        with (self.profile_dir / filename).open(encoding="utf-8-sig",newline="") as f:
            return list(csv.DictReader(f))

    def test_three_fixtures_and_filters(self):
        for f in FIX.glob("*.html"):
            shutil.copyfile(f,self.raw / f.name)
        shutil.copyfile(FIX / "900000001.html", self.raw / "duplicate.html")
        (self.raw / "900000004.html").write_text(html(900000004, "Аналитик данных", "Неизвестный работодатель"),encoding="utf-8")
        (self.raw / "900000005.html").write_text(html(900000005, "Системный аналитик"),encoding="utf-8")
        (self.raw / "900000006.html").write_text(html(900000006, "Аналитик данных", extra='<span data-qa="vacancy-archive">Вакансия в архиве</span>'),encoding="utf-8")
        self.assertEqual(self.run_pipeline(),3)
        # Повторный импорт того же снимка идемпотентен.
        self.assertEqual(load(self.out / "vacancies.json", self.db), 3)
        summary=analyze(self.db, SKILLS,self.profile_dir)
        self.assertEqual(summary["n_vacancies"],3)
        self.assertFalse(summary["minimum_met"])
        self.assertEqual(summary["n_covered"],3)
        rows=self.read_csv("profile_by_level.csv")
        def row(level, id_): return next(r for r in rows if r["level"]==level and r["skill_id"]==id_)
        self.assertEqual(row("junior","sql")["n_with_skill"],"1")
        self.assertEqual(row("junior","python")["n_with_skill"],"0")
        self.assertEqual(row("junior","power_bi")["n_with_skill"],"0")
        self.assertEqual(row("senior","sql")["n_with_skill"],"0") # NoSQL не совпадает с SQL
        self.assertEqual(row("unknown","sql")["share_pct"],"")
        ext=self.read_csv("profile_by_level_extended.csv")
        self.assertEqual(next(r for r in ext if r["level"]=="senior" and r["skill_id"]=="sql")["n_with_skill"],"1")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertEqual(db.execute("SELECT count(*) FROM vacancies").fetchone()[0],3)
        self.assertEqual(analyze_cli(["--db",str(self.db),"--output-dir",str(self.profile_dir)]),2)
        self.assertEqual(analyze_cli(["--db",str(self.db),"--output-dir",str(self.profile_dir),"--allow-small"]),0)

    def test_108_synthetic_vacancies(self):
        count=0
        for role in ["бизнес-аналитик", "продуктовый аналитик", "аналитик данных"]:
            for level in ["Junior","Middle","Senior"]:
                for i in range(12):
                    count+=1
                    vid=910000000+count
                    (self.raw / f"{vid}.html").write_text(html(vid, f"{level} {role}", body="<p>Требования:</p><p>SQL, SQL. Командная работа.</p>"), encoding="utf-8")
        self.assertEqual(self.run_pipeline(),108)
        summary=analyze(self.db,SKILLS,self.profile_dir)
        self.assertTrue(summary["minimum_met"])
        rows=self.read_csv("profile_by_role_level.csv")
        sql_rows=[r for r in rows if r["skill_id"]=="sql" and r["level"]!="unknown"]
        self.assertEqual(len(sql_rows),9)
        self.assertTrue(all(r["n_with_skill"]=="12" and r["share_pct"]=="100.0" for r in sql_rows))

    def test_bad_json_does_not_replace_database(self):
        shutil.copyfile(FIX / "900000001.html",self.raw / "900000001.html")
        self.assertEqual(self.run_pipeline(),1)
        path=self.out / "vacancies.json"
        obj=read_json(path)
        obj["vacancies"].append(obj["vacancies"][0]);obj["metadata"]["n_included"]=2
        path.write_text(json.dumps(obj),encoding="utf-8")
        with self.assertRaises(ValueError):
            load(path,self.db,replace=True)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM vacancies").fetchone()[0],1)

    def test_manual_review(self):
        (self.raw / "10.html").write_text(html(10,"Аналитик","Новый Финтех"), encoding="utf-8")
        override={"10":{"employer_group":"Новый Финтех","role":"data","level":"middle","decision":"include","reason":"Проверено описание и профиль компании (синтетический тест)"}}
        result,audit,_,_=collect_offline(self.raw,employer_index(read_json(CONFIG)),override)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["role_source"],"manual")
        self.assertEqual(result[0]["level_source"],"manual")


if __name__ == "__main__":
    unittest.main()
