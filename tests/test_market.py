"""Проверка обновлений на мини-корпусе и подменённом клиенте. Без сети."""
import csv
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import Mock, patch

from tests.test_auto import HTML, CARD
from vacancy_market import catalog, market, market_sources, snapshot
from vacancy_market.classification import employer_index
from vacancy_market.common import CONFIG, read_json, write_json
from vacancy_market.market_merge import merge
from vacancy_market.online import AccessStopped

COMPANIES = employer_index(read_json(CONFIG))
A, B, C = "900000001", "900000002", "900000003"
T1, T2, T3 = (f"2026-12-{day}T08:00:00+00:00" for day in (20, 21, 22))


def html(key, day=T1):
    return CARD.replace(A, key).replace("Подготовка презентаций", "Задача " + key).replace(
        "</body>", f'<time data-qa="vacancy-date">{day}</time></body>')


def item(key, day=T1, **rest):
    record = market_sources.observation(html(key).encode(), key + ".html", day, key=key)
    return dict(record, **rest)


def apply(data, observations, inactive=None, missing=None, as_of=None):
    return merge(data, inactive or {}, observations, missing or {}, COMPANIES, {}, 30, as_of=as_of)


def baseline():
    return apply({}, {k: item(k) for k in (A, B)})[0]


class MergeTests(unittest.TestCase):
    def test_new_changed_and_duplicate(self):
        old = baseline()
        now, _, log = apply(old, {A: item(A, T2, salary="100"), C: item(C, T2)})
        self.assertEqual((len(now), log[A], log[B], log[C]), (3, "changed", "not_checked", "new"))
        self.assertNotEqual(now[A]["salary"], old[A]["salary"])
        copy = item(C, T2, description=old[B]["description"].upper() + "   ")
        now, _, log = apply(old, {C: copy})
        self.assertEqual(now, old)
        self.assertEqual(log[C], "duplicate_description")

    def test_archive_stale_replay_and_reopening(self):
        closed, inactive, events = apply(baseline(), {A: item(A, T2, archived=True)})
        self.assertEqual(events[A], "archived")
        self.assertNotIn(A, closed)
        self.assertNotIn(A, apply(closed, {A: item(A)}, inactive)[0])
        now, inactive, log = apply(closed, {A: item(A, T3)}, inactive)
        self.assertEqual(log[A], "reopened")
        self.assertIn(A, now)
        self.assertFalse(inactive)

    def test_unavailable_is_not_closed(self):
        old = baseline()
        now, _, log = apply(old, {}, missing={A: "http_404_or_410", B: "restricted"}, as_of=T3)
        self.assertEqual(now, old)
        self.assertNotIn("archived", log.values())

    def test_expiration_online_only(self):
        old = baseline()
        old[A]["valid_through"] = T1
        self.assertIn(A, apply(old, {B: item(B, T3)})[0])
        now, _, events = apply(old, {B: item(B, T3)}, as_of=T3)
        self.assertNotIn(A, now)
        self.assertEqual(events[A], "expired")

    def test_manual_review(self):
        old = baseline()
        old[A].update(manual_reason="Расширенная выборка. Банк", role_source="manual",
                      requirement_source="manual_section", requirement_text="SQL")
        now, _, log = apply(old, {A: item(A, T2)})
        self.assertEqual(now[A]["requirement_text"], "SQL")
        self.assertEqual(now[A]["manual_reason"], old[A]["manual_reason"])
        now, _, log = apply(old, {A: item(A, T2, description="Смена задач")})
        self.assertEqual(now, old)
        self.assertEqual(log[A], "review_manual")

    def test_unknown_employer_date_and_empty(self):
        old = baseline()
        for row in (item(C, employer="Вне выборки"), item(C, published_at=""), item(C, published_at=T2)):
            self.assertNotIn(C, apply(old, {C: row})[0])
        with self.assertRaisesRegex(ValueError, "пустой"):
            apply(old, {k: item(k, T2, archived=True) for k in old})


class SourceTests(unittest.TestCase):
    def test_archived_stub_requires_verified_id(self):
        stub = (f'<link rel="canonical" href="https://hh.ru/vacancy/{A}">'
                '<div data-qa="vacancy-archive">Вакансия в архиве</div>').encode()
        record = market_sources.observation(stub, "old.html", T2, key=A)
        self.assertTrue(record["archived"])
        self.assertNotIn(A, apply(baseline(), {A: record})[0])
        with self.assertRaises(ValueError):
            market_sources.observation(stub, "mismatch.html", T2, key=B)
        with self.assertRaises(ValueError):
            market_sources.observation(b"<h1>Access denied</h1>", "blocked.html", T2, key=A)

    def test_latest_by_capture_not_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.html").write_text(html(A, T2), encoding="utf-8")
            (root / "z.html").write_text(html(A, T1), encoding="utf-8")
            (root / "manifest.csv").write_text(f"filename,url,captured_at\na.html,,{T2}\nz.html,,{T1}\n")
            self.assertEqual(market_sources.local(root)[0][A]["captured_at"], T2)

    def test_fresh_catalog_and_known_ids(self):
        client = Mock()
        client.allowed.return_value = True
        client.get.side_effect = [HTML.replace(A, C)] * 3 + [html(C), catalog.RestrictedCard(A), None]
        rows, unknown = market_sources.collect(client, baseline(), COMPANIES, {}, 1, 3)
        self.assertEqual(set(rows), {C})
        self.assertEqual(unknown, {A: "restricted", B: "http_404_or_410"})
        self.assertTrue(all("/search/" not in c.args[0] for c in client.get.call_args_list))

    def test_robots_and_403(self):
        client = Mock()
        client.allowed.return_value = False
        with self.assertRaises(AccessStopped):
            market_sources.collect(client, {}, COMPANIES, {}, 1, 3)
        client.get.assert_not_called()
        client.allowed.return_value = True
        client.get.side_effect = [HTML, AccessStopped("HTTP 403")]
        with self.assertRaises(AccessStopped):
            market_sources.collect(client, {}, COMPANIES, {}, 1, 3)


class StoreTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.seed = self.root / "seed.json"
        self.db = self.root / "db.sqlite"
        self.history = self.root / "market" / "history"
        stack.enter_context(patch.multiple(market, SEED=self.seed, DB=self.db, HISTORY=self.history))
        self.rows = list(baseline().values())
        stack.enter_context(patch.object(snapshot, "FINAL", snapshot.fingerprint(self.rows)))
        write_json(self.seed, dict(vacancies=self.rows))

    def init(self):
        self.assertEqual(market.main(["--init"]), 0)
        return market.current_run()

    def test_update_history_skips_repeat(self):
        first = self.init()
        self.assertEqual(self.init(), first)
        (self.raw / "new.html").write_text(html(C, T2), encoding="utf-8")
        (self.raw / "manifest.csv").write_text(f"filename,url,captured_at\nnew.html,,{T2}\n")
        args = ["--input-dir", str(self.raw)]
        self.assertEqual(market.main(args), 0)
        second = market.current_run()
        self.assertNotEqual(first, second)
        self.assertEqual(read_json(second / "run.json")["previous"], first.name)
        self.assertEqual(read_json(first / "run.json")["total"], 2)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM vacancies").fetchone()[0], 3)
        with (second / "skill_changes.csv").open(encoding="utf-8-sig") as file:
            sql = next(r for r in csv.DictReader(file) if r["skill_id"] == "sql")
            self.assertEqual((sql["previous_n"], sql["current_n"], sql["delta_pp"]), ("2", "3", "0.0"))
        self.assertEqual(market.main(args), 0)
        self.assertEqual(market.main(["--history"]), 0)
        self.assertEqual(len(list(self.history.iterdir())), 2)

    def test_init_rejects_bad_seed(self):
        write_json(self.seed, dict(vacancies=self.rows[:1]))
        self.assertEqual(market.main(["--init"]), 2)
        self.assertFalse(self.db.exists())

    def test_no_loss_on_error(self):
        first = self.init()
        raw = self.db.read_bytes()
        with patch.object(market_sources, "online", side_effect=AccessStopped("HTTP 403")):
            self.assertEqual(market.main(["--online"]), 2)
        with patch.object(market_sources, "local", return_value=({C: item(C, T2)}, {})):
            for target in (market.analysis, market):
                name = "analyze" if target is market.analysis else "transfer"
                with patch.object(target, name, side_effect=OSError("test")):
                    self.assertEqual(market.main(["--input-dir", str(self.raw)]), 2)
        self.assertEqual(self.db.read_bytes(), raw)
        self.assertEqual(list(self.history.iterdir()), [first])

    def test_preexisting_db_backed_up(self):
        db = snapshot.export_sample(self.root / "previous", self.rows[:1], set())
        market.transfer(db, self.db)
        self.init()
        backup, = self.history.parent.glob("before-*.sqlite")
        with closing(sqlite3.connect(backup)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM vacancies").fetchone()[0], 1)

    def test_external_change_and_lock(self):
        self.init()
        with market.locked():
            self.assertEqual(market.main(["--init"]), 2)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE vacancies SET title='test'")
        self.assertEqual(market.main(["--init"]), 2)
