import importlib.util
import tempfile
import time
import unittest
from pathlib import Path

from chloe import adaptive


class Training(unittest.TestCase):
    def test_router(self):
        db = adaptive.Outcomes(":memory:")
        self.addCleanup(db.db.close)
        now = time.time()
        self.assertIn("40", db.train())
        for i in range(40):
            db.record("файлы", [("list_folder", True), ("search_files", False)], now-100+i)
        self.assertIn("Обновила", db.train())
        self.assertIn("мало новых", db.train())
        self.assertEqual(db.recommend("файлы")[0][0], "list_folder")
        db.reset()
        self.assertIsNone(db.db.execute("SELECT * FROM routing").fetchone())

    @unittest.skipUnless(importlib.util.find_spec("torch"), "не установлен PyTorch")
    def test_language(self):
        from chloe import language as lm
        import torch

        old = torch.get_num_threads()
        self.addCleanup(torch.set_num_threads, old)
        torch.set_num_threads(1)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            corpus = root / "data.txt"
            corpus.write_text("пример текста " * 300, encoding="utf8")
            result = lm.train(corpus, 1, root)
            self.assertLess(result["loss"], result["initial"])
            model, stats = lm.load(root / "active.pt")
            self.assertEqual(stats, result)
            self.assertEqual(sum(p.numel() for p in model.parameters() if p.requires_grad), result["parameters"])
            tokens = torch.tensor([[1, 2, 3], [1, 2, 4]])
            logits = model(tokens)
            torch.testing.assert_close(logits[0, :2], logits[1, :2])
            previous = (root / "active.pt").read_bytes()
            corpus.write_text("x")
            with self.assertRaises(ValueError):
                lm.train(corpus, 1, root)
            self.assertEqual(previous, (root / "active.pt").read_bytes())
