import importlib.util
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("torch"), "обучение не установлено")
class LocalDialogue(unittest.TestCase):
    def test_context(self):
        from chloe.dialogue import Chat
        chat = Chat.__new__(Chat)
        chat.name, chat.last = "", None
        with patch.object(chat, "classify", return_value=15):
            self.assertIn("Азиз", chat.reply("Меня зовут Азиз"))
            self.assertIn("Азиз", chat.reply("Как меня зовут?"))
            self.assertEqual(chat.reply("сколько будет 25 * 6?"), "150")
            self.assertIn("ноль", chat.reply("3/0"))

    def test_model_with_new_phrasings(self):
        from chloe.dialogue import Chat, PATH
        if not PATH.exists():
            self.skipTest("Проверяется отдельно с установленными весами")
        chat = Chat()
        phrases = ["привет хлоя", "как у тебя настроение", "кто ты такая", "что ты умеешь делать вообще",
                   "спасибо большое", "пока хлоя", "мне сегодня грустно", "все хорошо", "мне очень скучно",
                   "пошути немного", "я очень устал", "помоги составить план", "сколько времени сейчас",
                   "какая дата сегодня", "ты работаешь офлайн", "а как меня зовут", "давай с тобой поговорим",
                   "мне очень тревожно", "ты сейчас тут", "хочу изучать программирование"]
        for i, text in enumerate(phrases):
            self.assertEqual(chat.classify(text), i, text)
        self.assertIsNone(chat.classify("где находится узбекистан"))
