"""Отчёт владельцу: деньги по моделям, работа по журналу; в понедельник — в утренней сводке."""
import time
import unittest
from unittest import mock

from chloe import report, usage


class Report(unittest.TestCase):
    def test_money_and_text(self):
        day = time.strftime("%Y-%m-%d")
        with mock.patch.object(usage, "load", return_value={day: {"deepseek-flash": {"usd": 0.5}, "claude-haiku-5-5": {"usd": 0.25}}}):
            m = report.money(7)
            txt = report.text(7)
        self.assertAlmostEqual(m["brain_usd"], 0.75)
        self.assertIn("deepseek-flash $0.50", txt)
        self.assertIn("$100 в месяц", txt)



if __name__ == "__main__":
    unittest.main()
