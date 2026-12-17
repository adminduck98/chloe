"""Запасной мозг: Gemini не ответил — эту же просьбу делает DeepSeek. Сеть не нужна — мозги подменены."""
import unittest
from unittest import mock

from chloe import config, thinking
from chloe.thinking import gemini
from chloe.voice import voice

voice.enabled = False


class Backup(unittest.TestCase):
    def setUp(self):
        thinking._backup.update(clients=None, messages=[])

    def run_think(self, text, deepseek_key="k", gemini_error=RuntimeError("503 занята")):
        seen = {}

        def fake_openai(clients, messages, user_text, route):
            seen["model"], seen["clients"] = route.model, clients
            return "ответил DeepSeek"

        with mock.patch.object(config, "PROVIDER", "gemini"), mock.patch.object(config, "DEEPSEEK_KEY", deepseek_key), \
                mock.patch.object(thinking, "think_gemini", side_effect=gemini_error), \
                mock.patch.object(thinking, "make_clients", return_value={"deepseek": "клиент"}), \
                mock.patch.object(thinking, "think_openai", side_effect=fake_openai):
            return thinking.think(None, [], text), seen

    def test_gemini_down_deepseek_answers(self):
        answer, seen = self.run_think("привет, как дела")
        self.assertEqual(answer, "ответил DeepSeek")
        self.assertEqual(seen["model"], config.FAST_DEFAULT["deepseek"])
        self.assertEqual(seen["clients"], {"deepseek": "клиент"})

    def test_hard_request_goes_to_strong_deepseek(self):
        _, seen = self.run_think("удали файл с рабочего стола")
        self.assertEqual(seen["model"], config.STRONG_DEFAULT["deepseek"])

    def test_without_deepseek_key_the_error_stays(self):
        with self.assertRaises(RuntimeError):
            self.run_think("привет", deepseek_key=None)

    def test_gemini_answers_deepseek_not_called(self):
        with mock.patch.object(config, "PROVIDER", "gemini"), mock.patch.object(config, "DEEPSEEK_KEY", "k"), \
                mock.patch.object(thinking, "think_gemini", return_value="ответил Gemini"), \
                mock.patch.object(thinking, "think_openai") as ds:
            self.assertEqual(thinking.think(None, [], "привет"), "ответил Gemini")
        ds.assert_not_called()


class Providers(unittest.TestCase):
    def test_only_gemini_and_deepseek(self):
        self.assertEqual(set(config.FAST_DEFAULT), {"gemini", "deepseek"})
        self.assertEqual(config.OPENAI_STYLE, {"deepseek"})

    def test_missing_gemini_model_is_skipped(self):
        self.assertIn(404, gemini.COOLDOWN)   # gemini-3-flash-preview больше нет — не ошибка всей просьбы


if __name__ == "__main__":
    unittest.main()
