import gzip
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("torch"), "не установлен PyTorch")
class FreeChat(unittest.TestCase):
    def setUp(self):
        from chloe.language import LanguageModel, save, torch
        from chloe.word_model import fit
        from chloe.pack_conversation import pack

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        model = self.root / "model.pt"
        self.target = self.root / "out.pt"
        self.lex = self.root / "lex.gz"
        torch.manual_seed(3)
        self.addCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)
        save(model, dict(weights=LanguageModel().state_dict(), stats=dict(train_pairs=4, loss=1., initial=2.)))
        samples = [("Зачем нужны книги?", "Книги помогают узнать новое."),
                   ("Какие книги ты читаешь?", "Книги помогают узнать мир.")] * 2
        samples.extend([("На улице снег?", "Погода за окном ясная.")] * 30)
        counts = fit(samples)
        self.assertNotIn(samples[0][1], json.dumps(counts, ensure_ascii=False))
        self.lex.write_bytes(gzip.compress(json.dumps(counts).encode()))
        pack(model, self.lex, self.target)

    def test_offline_and_context(self):
        from chloe.conversation import Conversation
        with patch("socket.socket.connect", side_effect=AssertionError("сеть")), \
             patch("chloe.dialogue.Chat.reply", side_effect=AssertionError("шаблон")):
            bot = Conversation(self.target, seed=7)
            with patch.object(bot.model, "forward", wraps=bot.model.forward) as call:
                self.assertTrue(bot.reply("Расскажи о книгах!").endswith("."))
                self.assertGreater(call.call_count, 1)
            bot.reply("а дальше?")
            self.assertLessEqual(len(bot.turn), 96)
            bot.clear()
            self.assertFalse(bot.turn)
            self.assertFalse(bot.previous)
            with self.assertRaises(ValueError):
                bot.reply(" ")

    def test_padding(self):
        from chloe.conversation import Conversation
        chat = Conversation(self.target)
        single = chat.probabilities(b"prefix", [" да"])[0]
        combined = chat.probabilities(b"prefix", [" да", " невозможно"])[0]
        self.assertAlmostEqual(single, combined, places=5)

    def test_bad_pack_preserves_target(self):
        from chloe.pack_conversation import pack
        previous = self.target.read_bytes()
        self.lex.write_bytes(b"broken")
        with self.assertRaises(OSError):
            pack(self.root/"model.pt", self.lex, self.target)
        self.assertEqual(previous, self.target.read_bytes())

    def test_answer_mask(self):
        from chloe.tune_answers import batch
        from chloe.language import WINDOW
        x, y = batch([("Кто?", "Я"), ("Длинный" * 100, "ответ" * 100)])
        self.assertEqual(x.shape, (2, WINDOW))
        self.assertEqual(y.shape, (2, WINDOW-1))
        self.assertEqual(y[0][y[0] != -100].tolist(), list("Я".encode())+[3])
        self.assertTrue((x[:, 1:][y != -100] == y[y != -100]).all())

    def test_excludes_validation_and_duplicate_answers(self):
        from chloe.word_model import corpus
        for file in ("train.parquet", "extra.parquet", "validation.parquet"):
            (self.root/file).touch()
        with patch("chloe.word_model.pairs", side_effect=[
                [("Контроль", "Первый")], [("контроль", "А"), ("Вопрос", "Ответ")],
                [("Другое", "ответ"), ("Новый", "Первый")]]):
            self.assertEqual(list(corpus(self.root)), [("Вопрос", "Ответ")])
