import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import httpx
import requests

from chloe import agents, config, local_memory, persona
from chloe.memory import Memory
from chloe.thinking import openai_chat as oc
from chloe.tools import team, web
from chloe.verification import Attempt, scope
from chloe.vision import Vision


class Local(unittest.TestCase):
    def test_local_start_without_keys(self):
        env = dict(os.environ, CHLOE_PROVIDER="ollama", CHLOE_OLLAMA_MODEL="my-local")
        subprocess.run([sys.executable, "-c", "from chloe import config as c; "
                        "assert c.has_key() and c.MODEL_FAST == 'my-local'"], env=env, check=True)

    @mock.patch.multiple(config, PROVIDER="ollama", MODEL_FAST="qwen3:8b", MODEL_STRONG="deepseek-local",
                         MODEL_EYES="vision", ANTHROPIC_KEY="unused")
    def test_local_wire(self):
        clients = oc.make_clients()
        self.assertEqual(list(clients), ["ollama"])
        self.addCleanup(clients["ollama"].close)
        self.assertTrue(oc.sees("vision"))
        self.assertFalse(oc.sees("qwen3:8b"))
        self.assertEqual(oc.backups("claude"), ["qwen3:8b"])

        def reply(client, request, **kwargs):
            self.assertEqual(str(request.url), "http://127.0.0.1:11434/v1/chat/completions")
            body = json.loads(request.content)
            self.assertEqual(body["model"], "deepseek-local")
            self.assertNotIn("thinking", body)
            self.assertIn("tools", body)
            return httpx.Response(200, request=request, json={"id": "local", "object": "chat.completion",
                "created": 1, "model": body["model"], "choices": [{"index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Ответ"}}]})

        with mock.patch.object(httpx.Client, "send", reply):
            msg, _ = oc.chat(clients, [{"role": "user", "content": "Привет"}], "deepseek-local")
            self.assertEqual(msg.content, "Ответ")

    @mock.patch.dict(os.environ, CHLOE_EMBED_MODEL="test")
    def test_semantic_search(self):
        with tempfile.TemporaryDirectory() as root:
            m = Memory(Path(root) / "m.json")
            a = m.add("Питомца зовут Барсик", "дом")
            local_memory._cache.clear()
            with mock.patch.object(local_memory, "_embed", return_value=[(1, 0), (1, 0)]) as embed:
                self.assertEqual(m.relevant("Кто у меня мурлычет?"), [a])
                m.relevant("Кошка")
                self.assertEqual(embed.call_args.args[1], ["Кошка"])
                with mock.patch("chloe.permissions.permissions.level", return_value="block"):
                    self.assertEqual(m.relevant("Кошка"), [])
                    self.assertEqual(embed.call_count, 2)
            with mock.patch.object(local_memory, "_embed", side_effect=httpx.ConnectError("offline")):
                self.assertEqual(m.relevant("Барсик"), [a])

    def test_one_retry(self):
        with scope(Attempt(1, 2, 3)), mock.patch("chloe.permissions.permissions.check", return_value=None), \
                mock.patch.object(requests, "get", side_effect=[requests.Timeout(), mock.Mock(text="<p>текст</p>")]) as get:
            self.assertIn("текст", web.tool_read_web_page({"url": "https://example.org"}))
            self.assertEqual(get.call_count, 2)

    def test_no_retry_on_denial(self):
        with scope(Attempt(1, 2, 3)), mock.patch("chloe.permissions.permissions.check", return_value=("block", "")), \
                mock.patch.object(requests, "get", side_effect=requests.Timeout()) as get:
            with self.assertRaises(requests.Timeout):
                web.tool_read_web_page({"url": "https://example.org"})
            self.assertEqual(get.call_count, 1)

    def test_parallel(self):
        runs = agents.Runs(":memory:")
        self.addCleanup(runs.db.close)
        both = threading.Barrier(2, timeout=3)
        done = threading.Barrier(3, timeout=5)

        def work(*args, **kwargs):
            both.wait()
            return "готово", "отчёт", 0, set()

        def announce(*args):
            done.wait()

        with mock.patch.object(agents, "runs", runs), mock.patch.object(agents, "run_agent", work), \
                mock.patch.object(team, "_announce", announce):
            result = team.tool_delegate(dict(agent="developer", task="Проверь код", partner="researcher",
                                             partner_task="Найди статьи"))
            self.assertIn("Параллельно", result)
            done.wait()
            self.assertEqual([r["status"] for r in runs.recent()], ["готово", "готово"])

    def test_tone(self):
        with persona.reply_tone("ответь спокойно"):
            self.assertEqual(persona.mood("Хорошо"), "soft")
            self.assertEqual(persona.mood("Опасно"), "serious")
        self.assertEqual(persona.mood("Хорошо"), "neutral")

    def test_new_privacy_rule(self):
        vision = Vision(clock=lambda: 10)
        vision.title, vision.frame, vision.frame_at = "Счета", b"jpeg", 10
        with mock.patch.object(vision, "private_words", return_value=["счета"]):
            self.assertIsNone(vision.fresh_frame())
