import json
import unittest

from vacancy_market.regions import region_of
from vacancy_market.dashboard import calculate
from vacancy_market.common import SKILLS
from vacancy_market.market import digest
from tests.test_market import baseline


class RegionTests(unittest.TestCase):
    def test_address(self):
        for address, expected in [
            ("Москва, Технопарк, проспект Андропова, 18к1", "Москва"),
            ("Россия, г. Санкт–Петербург, метро", "Санкт-Петербург"),
            ("Благовещенск (Амурская область)", "Амурская область"),
            ("Химки, Беломорская, Юбилейный проспект", "Московская область"),
            ("Московская область, Химки", "Московская область"),
            ("Екатеринбург, улица Горького", "Свердловская область"),
            ("Чебоксары", "Чувашская Республика"),
            ("Ростов-на-Дону", "Ростовская область"),
            ("Самара", "Самарская область"),
            ("Нижний Новгород", "Нижегородская область"),
            ("Ярославль", "Ярославская область"),
            ("Ставрополь", "Ставропольский край"),
        ]:
            with self.subTest(address=address):
                self.assertEqual(region_of(address), expected)

    def test_ambiguous_or_missing(self):
        for address in ("Благовещенск", "Удалённо", "станция Москва", "", None):
            self.assertEqual(region_of(address), "Не определён")

    def test_dashboard_keeps_original_location(self):
        rows = list(baseline().values())
        rows[0]["location"] = "Химки, Юбилейный проспект"
        rows[1]["location"] = ""
        payload = json.dumps([rows, {r["vacancy_id"]: [] for r in rows}])
        first, second = calculate(payload, digest(SKILLS))["rows"]
        self.assertEqual(first["region"], "Московская область")
        self.assertEqual(first["location"], rows[0]["location"])
        self.assertEqual(second["region"], "Не определён")
