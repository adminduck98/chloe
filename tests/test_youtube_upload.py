"""Загрузка проверяется без сети и реального аккаунта."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chloe import youtube_upload as upload
from chloe.tools.youtube import tool_youtube


class Send(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "ролик.mp4"
        self.file.write_bytes(b"video")
        self.args = dict(action="send", path=str(self.file), title="Демо")
        self.confirm = self.patch("chloe.voice.confirm", return_value=True)
        self.patch("chloe.youtube_upload.connected", return_value=True)
        self.patch("chloe.youtube_upload.gc.access_token", return_value="local")
        self.patch("chloe.youtube_upload._identity", return_value="Канал")
        self.post = self.patch("requests.post", return_value=mock.Mock(
            status_code=200, headers={"Location": "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=test"}))
        self.put = self.patch("requests.put")
        self.put.return_value.status_code = 201
        self.put.return_value.json.return_value = {"id": "abcdefghijk", "status": {"privacyStatus": "private"}}

    def patch(self, name, **kw):
        patch = mock.patch(name, **kw)
        self.addCleanup(patch.stop)
        return patch.start()

    def test_private_default(self):
        self.assertIn("YouTube принял", tool_youtube(self.args))
        self.assertTrue(self.confirm.call_args.kwargs["force"])
        self.assertIn("Канал", self.confirm.call_args.args[0])
        self.assertEqual(self.post.call_args.kwargs["json"]["status"], {"privacyStatus": "private"})
        self.assertFalse(self.put.call_args.kwargs["allow_redirects"])

    def test_no_consent(self):
        self.confirm.return_value = False
        tool_youtube(self.args)
        self.post.assert_not_called()
        self.put.assert_not_called()

    def test_no_redirect_to_other_host(self):
        self.post.return_value.headers["Location"] = "https://example.org/upload"
        self.assertIn("Не могу", tool_youtube(self.args))
        self.put.assert_not_called()

    def test_file_changed(self):
        def change(*args, **kw):
            self.file.write_bytes(b"changed")
            return True
        self.confirm.side_effect = change
        self.assertIn("изменился", tool_youtube(self.args))
        self.post.assert_not_called()

    def test_actual_visibility(self):
        self.assertIn("Не могу подтвердить", tool_youtube(dict(self.args, privacy="public")))
        self.assertIn("общедоступный", self.confirm.call_args.args[0])
        self.put.assert_called_once()

    def test_vault(self):
        with mock.patch("chloe.permissions.permissions.in_vault", return_value=True):
            self.assertIn("Отказано", tool_youtube(self.args))
        self.post.assert_not_called()

    def test_no_duplicate_after_disconnect(self):
        from chloe.tools import run_tool
        from chloe.verification import Attempt, scope
        import requests

        self.put.side_effect = requests.Timeout()
        with scope(Attempt(1, 1, 0)):
            self.assertIn("Не могу подтвердить", tool_youtube(self.args))
            result, _, failed = run_tool("youtube", self.args)
            self.assertTrue(failed)
            self.assertIn("не отправляй повторно", result)
        self.put.assert_called_once()

    def test_ideas(self):
        from chloe.youtube_api import next_episodes

        self.assertIn("нет просмотров", next_episodes({"top": []}))
        result = next_episodes(dict(days=28, top=[
            dict(title="Охват", views=1000, subscribersGained=2),
            dict(title="Темп", views=100, averageViewPercentage=88),
            dict(title="Серия", views=200, subscribersGained=5),
        ]))
        for expected in ("Охват", "Темп", "Серия", "25.0", "88.0"):
            self.assertIn(expected, result)
