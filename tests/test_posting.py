import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from chloe import posting as p
from chloe.social import Social, SocialError


class Posting(unittest.TestCase):
    def setUp(self):
        self.store = Social(":memory:")
        self.addCleanup(self.store.db.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/"demo.mp4"
        self.file.write_bytes(b"1234ftypvideo")
        self.confirm = Mock(return_value=True)
        self.settings = dict(privacy="SELF_ONLY", ai_generated=False)
        for context in (patch.dict(os.environ, CHLOE_IG_USER_ID="123", CHLOE_IG_TOKEN="ig", CHLOE_TIKTOK_TOKEN="tt"),
                        patch.object(p.requests, "request")):
            self.http = context.start()
            self.addCleanup(context.stop)
        self.ig = {"id":"123","username":"demo"}
        self.tt = dict(creator_username="me", privacy_level_options=["SELF_ONLY"])

    def replies(self, *objects):
        self.http.side_effect = [Mock(status_code=200, json=Mock(return_value=obj)) for obj in objects]

    def prepare(self, network):
        post = self.store.add(network,"текст",media=[self.file])
        p.approve(self.store,post,self.settings,self.confirm)
        return self.store.get(post["id"])

    def test_instagram(self):
        self.replies(self.ig, self.ig, {"id":"345"}, {"success":True}, {"status_code":"FINISHED"}, {"id":"999"})
        post = self.prepare("instagram")
        self.assertTrue(self.confirm.call_args.kwargs["force"])
        self.assertIn("подтверждена",p.dispatch(self.store,post))
        self.assertIn("уже",p.dispatch(self.store,post))
        self.assertEqual(self.store.get(post["id"])["result"],"999")
        self.assertEqual(self.http.call_count,6)

    def test_tiktok(self):
        self.replies(*[dict(data=obj,error={"code":"ok"}) for obj in
                       (self.tt,self.tt,dict(upload_url="https://open-upload.tiktokapis.com/x",publish_id="123"),{},
                        dict(status="PUBLISH_COMPLETE"))])
        # Последний фрагмент TikTok подтверждает кодом 201.
        responses = list(self.http.side_effect)
        responses[3].status_code = 201
        self.http.side_effect = responses
        post = self.prepare("tiktok")
        self.assertIn("подтверждена", p.dispatch(self.store,post))
        put = self.http.call_args_list[3]
        self.assertNotIn("Authorization",put.kwargs["headers"])
        self.assertFalse(put.kwargs["allow_redirects"])

    def test_changed_video(self):
        self.replies(self.ig)
        post = self.prepare("instagram")
        self.file.write_bytes(b"1234ftypdifferent")
        self.assertIn("изменился",p.dispatch(self.store,post))
        self.assertFalse(self.store.due_now())
        self.http.assert_called_once()

    def test_wrong_user(self):
        self.replies(self.ig,dict(self.ig,username="other"))
        self.assertIn("Сменился",p.dispatch(self.store,self.prepare("instagram")))
        self.assertEqual(self.http.call_count,2)

    def test_no_consent(self):
        self.replies(self.ig)
        self.confirm.return_value = False
        self.assertEqual(self.prepare("instagram")["status"],"draft")
        self.assertFalse(self.store.due_now())

    def test_privacy_required(self):
        self.settings.clear()
        self.replies(dict(data=self.tt,error={"code":"ok"}))
        with self.assertRaises(SocialError):
            self.prepare("tiktok")
        self.confirm.assert_not_called()
