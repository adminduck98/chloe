import datetime as dt
import unittest
from unittest import mock

from chloe import planner
from chloe.goals import Goals
from chloe.missions import Missions
from chloe.verification import Attempt


class Plans(unittest.TestCase):
    def setUp(self):
        self.g, self.m = Goals(":memory:"), Missions(":memory:")
        for db in (self.g, self.m):
            self.addCleanup(db.db.close)
        self.today = dt.date(2026, 12, 1)
        self.goal = self.g.add("Отчёт", stages=["Найди данные", "Подготовь таблицу"], deadline="2026-12-10")
        self.plan = planner.schedule(self.goal, self.today)
        planner.save(self.g, self.goal, self.plan)

    def tick(self, days=0):
        return planner.tick(self.g, self.m, self.today + dt.timedelta(days=days))

    def test_due_verification_and_progress(self):
        self.assertFalse(self.tick(-1))
        m = self.tick()
        self.assertFalse(self.tick())
        for i in range(2):
            s = self.m.begin_step(m)
            a = Attempt(m["id"], s["id"], s["started"], verify_only=bool(s["verify_only"]))
            if i:
                self.assertTrue(a.guard("run_command", {}))
                self.assertFalse(a.guard("read_text_file", {}))
            a.observe("read_text_file", {}, False)
            self.m.report(m["id"], "done", "Данные найдены", attempt=a)
        self.assertFalse(self.tick(1))
        self.assertEqual(self.g.get(1)["progress"], 50)
        self.assertEqual(self.tick(9)["steps"][0]["title"], "Подготовь таблицу")

    def test_cancel_and_stale(self):
        self.m.cancel(self.tick()["id"])
        self.assertFalse(self.tick())
        self.assertEqual(self.g.get(1)["progress"], 0)
        planner.save(self.g, self.goal, self.plan)
        self.g.edit(1, title="Изменено")
        self.assertFalse(self.tick())

    def test_permission_and_stop(self):
        with mock.patch.object(planner.permissions, "check", return_value=("block", "нет")):
            self.assertFalse(self.tick())
        planner.stop(self.g, 1)
        self.assertFalse(self.tick())
