"""Фоновые задания проверяются до перехода к следующему шагу."""
import queue
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from chloe import background, missions as ms
from chloe.tools import media, team, task
from chloe.verification import scope


class Waiting(unittest.TestCase):
    def setUp(self):
        self.store = ms.Missions(":memory:")
        self.addCleanup(self.store.db.close)
        self.q = queue.Queue()
        self.jobs = {}
        for patcher in (mock.patch.object(ms, "missions", self.store),
                        mock.patch.object(ms, "_feed", dict(step=None, pushed=0.0)),
                        mock.patch.object(media, "jobs", self.jobs),
                        mock.patch("chloe.signals.commands", self.q),
                        mock.patch("chloe.signals.busy.is_set", return_value=False),
                        mock.patch("chloe.voice.voice", saying="", awaiting=False, recognizing=False, last_loud=0),
                        mock.patch("chloe.settings.settings.get", return_value=False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.mid = self.store.create("Ролик", ["Подготовить материал", "Проверить результат"])["id"]
        self.store.approve(self.mid)
        self.now = time.time()
        ms.tick(now=self.now)
        self.attempt = self.q.get_nowait().attempt

    def report(self):
        return task.tool_mission(dict(action="report", id=self.mid, outcome="done", result="Подготовлен материал"))

    def test_no_early_success_and_no_relaunch(self):
        with scope(self.attempt), mock.patch.object(media.threading, "Thread") as thread:
            jid = media._start("film", "тест", lambda: None)
            self.assertIn("уже начата", self.report())
            self.assertTrue(self.attempt.guard("make_film", {}))
            thread.assert_called_once()
        ms.tick(now=self.now+10)
        self.assertTrue(self.q.empty())
        self.assertIn("Жду медиа", ms.describe(self.store.get(self.mid)))
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "test.mp4"
            f.write_bytes(b"sample")
            self.jobs[jid].update(state="готово", result=[str(f)])
            ms.tick(now=self.now+20)
            audit = self.q.get_nowait()
            self.assertIn("test.mp4", audit)
            self.assertTrue(audit.attempt.audit)
            with scope(audit.attempt):
                self.assertIn("Записала шаг", self.report())
            self.assertEqual(self.store.get(self.mid)["done_n"], 1)

    def test_empty_result_blocks(self):
        self.attempt.wait_for("media", 5)
        self.jobs[5] = dict(state="готово", result=[], kind="film")
        ms.tick(now=self.now+20)
        self.assertEqual(self.store.get(self.mid)["status"], "blocked")
        self.assertTrue(self.q.empty())

    def test_package_requires_description(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.jobs[1] = dict(state="готово", result=[tmp], kind="publish")
            self.assertFalse(background.media_result(1)[0])
            (Path(tmp) / "описание.txt").write_text("Текст")
            self.assertTrue(background.media_result(1)[0])
            with mock.patch("chloe.permissions.permissions.in_vault", return_value=True):
                self.assertFalse(background.media_result(1)[0])

    def test_timeout(self):
        self.attempt.wait_for("media", 7)
        self.jobs[7] = dict(state="работаю")
        ms.tick(now=self.now+background.MAX_WAIT+10)
        self.assertEqual(self.store.get(self.mid)["status"], "blocked")

    def test_wait_both(self):
        rows = {1: dict(status="готово", report="Первый"), 2: dict(status="работает")}
        with scope(self.attempt), mock.patch("chloe.agents.delegate", side_effect=[1, 2]) as delegate:
            team.tool_delegate(dict(agent="developer", task="Разобрать", partner="projects", partner_task="Составить отчёт"))
            self.assertTrue(all(c.kwargs["read_only"] for c in delegate.call_args_list))
        with mock.patch("chloe.agents.runs.get", side_effect=rows.get):
            ms.tick(now=self.now+10)
            self.assertTrue(self.q.empty())
            rows[2].update(status="готово", report="Второй")
            ms.tick(now=self.now+20)
            text = self.q.get_nowait()
            self.assertIn("Первый", text)
            self.assertIn("Второй", text)

    def test_cancel_stops_pair(self):
        self.attempt.wait_for("agents", 1, 2)
        with mock.patch("chloe.agents.stop") as stop:
            self.store.cancel(self.mid)
            self.assertEqual(stop.call_args_list, [mock.call(1), mock.call(2)])
        ms.tick(now=self.now+10)
        self.assertTrue(self.q.empty())
