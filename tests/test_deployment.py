import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chloe import deployment as d, lab, sandbox

PATCH = """--- a/chloe/shorts.py
+++ b/chloe/shorts.py
@@ -1,2 +1,2 @@
 def default_count(n):
-    return n / 0
+    return n / 2
--- /dev/null
+++ b/tests/test_repair_count.py
@@ -0,0 +1,5 @@
+import unittest
+from chloe.shorts import default_count
+class Check(unittest.TestCase):
+    def test_count(self):
+        self.assertEqual(default_count(4), 2)
"""


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = lab.Lab(":memory:")
        self.addCleanup(self.db.db.close)
        patch = mock.patch.multiple(lab, PROJECT=tmp.name, PYTHON=sys.executable)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("tests", "chloe"):
            (self.root/name).mkdir()
            (self.root/name/"__init__.py").touch()
        self.file = self.root/"chloe/shorts.py"
        self.file.write_text("def default_count(n):\n    return n / 0\n")
        (self.root/"tests/test_old.py").write_text(
            "import unittest\nfrom chloe.shorts import default_count\nclass T(unittest.TestCase):\n"
            "    def test_old(self):\n        self.assertTrue(callable(default_count))\n")
        for args in (["init", "-q"], ["config", "user.name", "test"], ["config", "user.email", "t@t"],
                     ["add", "."], ["commit", "-qm", "original"]):
            subprocess.run(["git", "-C", tmp.name, *args], check=True)
        iid = self.db.add({"title": "число"}, "code", "деление", diff=PATCH, files=lab.diff_files(PATCH))
        self.db.set(iid, status="ready", base_sha=d.clean_head())
        self.item = d.automatic_item(self.db.get(iid), "chloe/shorts.py")
        self.assertIsNotNone(self.item)

    def test_scope(self):
        self.assertNotIn("tests/", self.item["diff"])
        before = self.file.read_text()
        for replacement in ("n / func()", "2", "n or 1", "n / 1\n    print(2)"):
            self.assertFalse(d.arithmetic_only(before, before.replace("n / 0", replacement), {"default_count"}))

    def test_revert(self):
        with mock.patch.object(sandbox, "available", return_value=True), mock.patch.object(d, "healthy", return_value=False):
            with self.assertRaisesRegex(lab.LabError, "автоматически отменена"):
                d.deploy(self.db, self.item)
        self.assertEqual(self.db.get(1)["status"], "undone")
        self.assertIn("n / 0", self.file.read_text())
        self.assertEqual(lab._git("rev-list", "--count", "HEAD").stdout.strip(), "3")
        d.clean_head()

    def test_conflict_preserves_edit(self):
        def edit(*_):
            self.file.write_text("# правка пользователя")
            return False
        with mock.patch.object(sandbox, "available", return_value=True), mock.patch.object(d, "healthy", side_effect=edit):
            with self.assertRaisesRegex(lab.LabError, "откат остановлен"):
                d.deploy(self.db, self.item)
        self.assertEqual(self.db.get(1)["status"], "conflict")
        self.assertEqual(self.file.read_text(), "# правка пользователя")

    @unittest.skipUnless(sandbox.available(), "нет песочницы")
    def test_real_deployment(self):
        # Воспроизводим ошибку результата на исходной версии.
        self.file.write_text("def default_count(n):\n    return n / 4\n")
        lab._git("commit", "-qam", "wrong result")
        patch = PATCH.replace("n / 0", "n / 4")
        ok, report = lab.test_patch(patch, regression=True)
        self.assertTrue(ok, report)
        self.db.set(1, base_sha=d.clean_head(), diff=patch)
        d.deploy(self.db, d.automatic_item(self.db.get(1), "chloe/shorts.py"))
        self.assertEqual(self.db.get(1)["status"], "applied")
        self.assertIn("n / 2", self.file.read_text())
        self.assertFalse((self.root/"tests/test_repair_count.py").exists())

    def test_restart_during_verification(self):
        with mock.patch.object(sandbox, "available", return_value=True), mock.patch.object(d, "healthy", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                d.deploy(self.db, self.item)
        self.assertEqual(self.db.get(1)["status"], "verifying")
        self.assertTrue(d.recover(self.db))
        self.assertFalse(d.recover(self.db))
        self.assertIn("n / 0", self.file.read_text())
        self.assertEqual(self.db.get(1)["status"], "undone")

    @unittest.skipUnless(sandbox.available(), "нет песочницы")
    def test_real_failure_reverts(self):
        broken = dict(self.item, diff=self.item["diff"].replace("n / 2", "n / 3"))
        with self.assertRaisesRegex(lab.LabError, "автоматически отменена"):
            d.deploy(self.db, broken)
        self.assertIn("n / 0", self.file.read_text())
        self.assertEqual(self.db.get(1)["status"], "undone")
