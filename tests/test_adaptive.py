"""Локальное обучение и проверка правок на одноразовом репозитории."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from chloe import adaptive as a, lab, sandbox
from chloe.tools import improve, run_tool
from chloe.signals import interrupt

PATCH = """--- a/chloe/sample.py
+++ b/chloe/sample.py
@@ -1 +1 @@
-x = 1
+x = 2
--- /dev/null
+++ b/tests/test_repair_sample.py
@@ -0,0 +1,5 @@
+import unittest
+from chloe.sample import x
+class Check(unittest.TestCase):
+    def test_value(self):
+        self.assertEqual(x, 2)
"""


class Learning(unittest.TestCase):
    def setUp(self):
        self.store = a.Outcomes(":memory:")
        self.addCleanup(self.store.db.close)
        patch = mock.patch.object(a, "store", self.store)
        patch.start()
        self.addCleanup(patch.stop)
        interrupt.clear()

    def test_learn_then_change_and_forget(self):
        for _ in range(3):
            with a.session("Найди файл secret.txt"):
                a.observe("list_folder", False)
                a.observe("search_files", True)
        with a.session("Где файл?"):
            self.assertIn("search_files", a.hint())
        self.assertEqual(self.store.ranking("файлы")[0][2], 3)
        self.assertNotIn("secret", str(list(self.store.db.iterdump())))
        for _ in range(9):
            self.store.record("файлы", [("search_files", False), ("list_folder", True)])
        with a.session("Покажи файлы"):
            self.assertIn("list_folder", a.hint())
        self.assertEqual(self.store.ranking("файлы", time.time() + 31*a.DAY), [])
        self.store.reset()
        self.assertEqual(self.store.ranking("файлы"), [])

    def test_direct_feedback_only_once(self):
        with a.session("покажи файл"):
            a.observe("read_text_file", True)
        self.assertIsNotNone(a.feedback("это не помогло"))
        self.assertIsNone(a.feedback("это помогло"))
        self.assertLess(self.store.ranking("файлы")[0][1], 0.5)
        self.store.record("файлы", [("list_folder", True)], now=1)
        self.assertFalse(self.store.rate(True, now=302))

    def test_last_tool_after_retry(self):
        self.store.record("файлы", [("list_folder", False), ("search_files", True), ("list_folder", True)])
        self.assertTrue(self.store.rate(False))
        self.assertEqual(self.store.db.execute("SELECT tool FROM tool_outcomes WHERE rating=0").fetchone()[0], "list_folder")

    def test_one_request_one_vote(self):
        with a.session("Найди файл"):
            for _ in range(9):
                a.observe("search_files", True)
        self.assertEqual(self.store.ranking("файлы"), [])

    def test_disabled_and_interrupted(self):
        with mock.patch("chloe.permissions.permissions.level", return_value="block"), a.session("файл"):
            a.observe("list_folder", True)
        try:
            with a.session("файл"):
                a.observe("list_folder", True)
                interrupt.set()
        finally:
            interrupt.clear()
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM tool_outcomes").fetchone()[0], 0)

    def test_auto_budget_and_recurrence(self):
        claim = self.store.claim
        self.assertEqual([claim("a", "bug", i) for i in range(5)], [0, 0, 3, 0, 0])
        self.assertFalse(any(claim("b", "bug", i) for i in range(6)))
        self.assertFalse(any(claim("a", "bug", 2*a.DAY+i) for i in range(4)))
        self.assertEqual(claim("b", "bug", 2*a.DAY), 0)

    def test_alias_checked_before_read(self):
        with mock.patch("chloe.tools.permissions.check", return_value=("block", "запрет")) as check, \
                mock.patch.dict("chloe.tools.HANDLERS", read_text_file=mock.Mock()) as handlers:
            self.assertTrue(run_tool("read_text_file", {"filename": "secret.txt"})[2])
            check.assert_called_once_with("read_text_file", {"path": "secret.txt"})
            handlers["read_text_file"].assert_not_called()
        self.assertEqual(a.normalize_args("delete_path", {"file": "a"}), {"file": "a"})
        self.assertEqual(a.normalize_args("read_text_file", {"path": "a", "file": "b"})["path"], "a")

    def test_fault_grouping_only_metadata(self):
        from chloe.tools.files import tool_search_files
        with mock.patch.object(improve, "automatic_enabled", return_value=True), mock.patch.object(improve, "_launch") as launch:
            for i in range(4):
                try:
                    tool_search_files({"query": 123456})
                except AttributeError as exc:
                    improve.observe_fault("search_files", exc)
        launch.assert_called_once()
        self.assertNotIn("123456", str(launch.call_args))
        self.assertEqual(launch.call_args.args[0]["module"], "chloe/tools/files.py")

    def test_reset_declined(self):
        self.store.record("файлы", [("search_files", True)])
        with mock.patch.object(improve, "confirm", return_value=False):
            improve.tool_self_improve({"action": "reset"})
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM tool_outcomes").fetchone()[0], 1)


class Repair(unittest.TestCase):
    def test_provider_stays_local(self):
        client = mock.Mock()
        message = mock.Mock(content="local")
        client.chat.completions.create.return_value = mock.Mock(choices=[mock.Mock(message=message)], usage=None)
        with mock.patch.multiple(lab.config, PROVIDER="ollama", MODEL_STRONG="local-model", ANTHROPIC_KEY="unused"), \
                mock.patch("chloe.thinking.openai_chat.make_clients", return_value={"ollama": client}):
            self.assertEqual(lab.ask_model("тест"), "local")
            self.assertEqual(client.chat.completions.create.call_args.kwargs["model"], "local-model")
            client.close.assert_called_once()

    def test_failed_then_revised(self):
        db = lab.Lab(":memory:")
        self.addCleanup(db.db.close)
        issue = {"key": "x", "title": "сбой", "automatic": True, "module": "chloe/sample.py"}
        def propose(problem, store):
            return store.add(problem, "code", "ошибка", diff=PATCH, files=lab.diff_files(PATCH)), None
        with mock.patch.object(improve, "lab", db), mock.patch.object(improve, "automatic_enabled", return_value=True), \
                mock.patch.object(lab, "propose", side_effect=propose) as ask, mock.patch.object(improve, "_say"), \
                mock.patch.object(lab, "_git", return_value=mock.Mock(stdout="abc")), \
                mock.patch.object(lab, "test_patch", side_effect=[(False, "сбой теста"), (True, "успех")]), \
                mock.patch.object(lab, "apply") as apply:
            improve._work(issue)
            self.assertEqual(ask.call_count, 2)
            self.assertIn("сбой теста", ask.call_args.args[0]["retry"]["report"])
            self.assertEqual((db.get(1)["status"], db.get(2)["status"]), ("failed", "ready"))
            self.assertEqual(db.get(2)["base_sha"], "abc")
            apply.assert_not_called()

    def test_false_success(self):
        for text, code in (("Ran 0 tests in 0s\nOK", 0), ("Ran 4 tests in 1s\nOK", 1),
                           ("Ran 4 tests in 1s\nOK\nFAILED", 0)):
            self.assertFalse(lab._passed(dict(ran=True, code=code, output=text)))
        self.assertFalse(lab._passed(dict(ran=True, code=0, output="Ran 1 test in 1s\nOK (skipped=1)"), exact=1))

    def test_changed_base(self):
        with mock.patch.object(lab, "_git", return_value=mock.Mock(stdout="def")):
            with self.assertRaisesRegex(lab.LabError, "версия изменилась"):
                lab.apply(dict(kind="code", status="ready", base_sha="abc", diff=PATCH))

    def test_real_regression(self):
        if not sandbox.available():
            self.skipTest("нет песочницы")
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            root = Path(tmp)
            for package in ("chloe", "tests"):
                (root / package).mkdir()
                (root / package / "__init__.py").touch()
            source = root / "chloe/sample.py"
            source.write_text("x = 1\n")
            for cmd in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"]):
                subprocess.run(["git", "-C", tmp, *cmd], check=True)
            with mock.patch.multiple(lab, PROJECT=tmp, PYTHON=sys.executable):
                ok, report = lab.test_patch(PATCH, regression=True)
                self.assertTrue(ok, report)
                self.assertFalse(lab.test_patch(PATCH.replace("Equal(x, 2)", "Equal(x, 1)"), regression=True)[0])
                self.assertFalse(lab.test_patch(PATCH.replace("+x = 2", "+x = 3"), regression=True)[0])
                self.assertEqual(source.read_text(), "x = 1\n")
                self.assertFalse((root / "tests/test_repair_sample.py").exists())
