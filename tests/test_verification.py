"""Сквозные проверки без сети, микрофона и модели."""
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from chloe import missions as ms
from chloe.memory import Memory
from chloe.tools import run_tool
from chloe.verification import Attempt, scope


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "db"
        self.store = ms.Missions(self.path)
        self.addCleanup(self.store.db.close)
        patcher = mock.patch.object(ms, "missions", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mid = self.store.create("Документы", ["Создать файл отчета", "Создать папку"])["id"]
        self.step = self.store.begin_step(self.store.approve(self.mid))
        self.attempt = Attempt(self.mid, self.step["id"], self.step["started"])
        context = scope(self.attempt)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def report(self, result="Сохранён файл отчёта"):
        return run_tool("mission", dict(id=self.mid, action="report", outcome="done", result=result))

    def test_file_verified_then_audit_without_repeating(self):
        self.assertTrue(self.report()[2])
        self.assertFalse(run_tool("write_text_file", dict(path="result.txt", content="отчёт\n"))[2])
        self.attempt.audit = True
        self.assertFalse(self.report()[2])
        self.assertTrue(self.report()[2])
        record = self.store.get(self.mid)
        self.assertEqual(record["steps"][0]["checks"], "write_text_file")
        self.assertIn("write_text_file", ms.describe(record, True))
        other = ms.Missions(self.path)
        self.addCleanup(other.db.close)
        self.assertEqual(other.experience("Создать файл отчёта"), "write_text_file")
        self.assertFalse(other.experience("Включить музыку"))
        with mock.patch("chloe.permissions.permissions.level", return_value="block"):
            self.assertFalse(other.experience("Создать файл отчёта"))

    def test_permission_denied_cannot_be_reported_as_done(self):
        with mock.patch("chloe.tools.permissions.check", return_value=("block", "нет доступа")):
            self.assertTrue(run_tool("create_folder", {"path": "denied"})[2])
        self.assertTrue(self.report()[2])
        self.assertEqual(self.store.get(self.mid)["steps"][0]["status"], "running")

    def test_second_step_has_its_own_evidence(self):
        self.assertFalse(run_tool("write_text_file", dict(path="a.txt", content="ok"))[2])
        self.assertFalse(self.report()[2])
        step = self.store.begin_step(self.store.get(self.mid))
        with scope(Attempt(self.mid, step["id"], step["started"])):
            self.assertTrue(self.report()[2])
            self.assertFalse(run_tool("create_folder", {"path": "docs"})[2])
            self.assertFalse(self.report("Папка docs создана")[2])
        m = self.store.get(self.mid)
        self.assertEqual(m["status"], "done")
        self.assertEqual([s["checks"] for s in m["steps"]], ["write_text_file", "create_folder"])

    def test_background_plans_do_not_hide_running_step(self):
        for i in range(22):
            self.store.create("План %d" % i, ["Первый", "Второй"])
        self.assertEqual(self.store.active()["id"], self.mid)
        self.assertEqual(self.store.recover(), 1)
        self.assertFalse(self.store.is_current(self.attempt))

    def test_failed_readback(self):
        with mock.patch.object(pathlib.Path, "read_bytes", return_value=b"wrong"):
            self.assertTrue(run_tool("write_text_file", dict(path="broken.txt", content="ok"))[2])
        self.assertTrue(self.report()[2])

    def test_command_error_blocks_unrelated_success(self):
        with mock.patch.dict("chloe.tools.HANDLERS", run_command=lambda args: "Код 1\n"):
            self.assertTrue(run_tool("run_command", {"command": "test"})[2])
        with mock.patch.dict("chloe.tools.HANDLERS", run_command=lambda args: "Код 0\n"):
            self.assertFalse(run_tool("run_command", {"command": "other"})[2])
        run_tool("create_folder", {"path": "reports"})
        self.assertTrue(self.report()[2])
        self.assertEqual(self.store.get(self.mid)["done_n"], 0)

    def test_stale_report_rejected(self):
        self.store.report(self.mid, "failed")
        self.store.begin_step(self.store.resume(self.mid))
        self.attempt.observe("create_folder", {}, False)
        with self.assertRaisesRegex(ms.MissionError, "другой попытке"):
            self.store.report(self.mid, "done", "Файл записан", attempt=self.attempt)

    def test_skip_is_not_a_success(self):
        self.store.report(self.mid, "failed", "нет доступа")
        m = self.store.skip(self.mid)
        self.assertEqual((m["done_n"], m["skipped_n"]), (0, 1))
        self.assertNotIn("нет доступа", ms.step_request(m, m["current"]))

    def test_generic_result_rejected(self):
        with self.assertRaises(ms.MissionError):
            self.store.report(self.mid, "done", "Готово!")

    def test_old_database(self):
        path = self.path.with_name("legacy")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE mission_steps (id INTEGER PRIMARY KEY, title TEXT)")
        db.execute("INSERT INTO mission_steps VALUES (1, 'старый шаг')")
        db.commit()
        db.close()
        migrated = ms.Missions(path)
        self.addCleanup(migrated.db.close)
        self.assertEqual(tuple(migrated.db.execute("SELECT title, checks FROM mission_steps").fetchone()),
                         ("старый шаг", None))


class Recall(unittest.TestCase):
    def test_synonyms_short_names_and_skip(self):
        with tempfile.TemporaryDirectory() as root:
            memory = Memory(pathlib.Path(root) / "memory.json")
            a = memory.add("Расходы на проект Git", "работа")
            b = memory.add("Расходы за апрель", "деньги")
            self.assertEqual(memory.relevant("траты git", limit=1), [a])
            self.assertEqual(memory.relevant("expenses", skip_ids=[a["id"]]), [b])
            self.assertFalse(memory.relevant("траты", limit=0))
