from pathlib import Path
import tempfile
import unittest
from unittest import mock

from chloe import handoff as h, social


class Share(unittest.TestCase):
    def test_consent_and_revocation(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(h, "_ticket", None), \
                mock.patch.object(h, "social", social.Social(":memory:")):
            self.addCleanup(h.social.db.close)
            path = Path(folder)/"test.mp4"
            path.write_bytes(b"demo")
            p = h.social.add("tiktok", "Подпись", media=[path])
            h.prepare(p, mock.Mock(return_value=False))
            self.assertIsNone(h.fetch())
            consent = mock.Mock(return_value=True)
            h.prepare(p, consent)
            self.assertTrue(consent.call_args.kwargs["force"])
            key = h.fetch()["key"]
            path.write_bytes(b"changed")
            self.assertEqual(h.fetch(key, 0), (b"demo", "video/mp4"))
            self.assertIsNone(h.fetch("wrong", 0))
            self.assertIsNone(h.fetch(key, -1))
            h.social.update(p["id"], text="Другое")
            self.assertIsNone(h.fetch(key, 0))
            h.prepare(h.social.get(p["id"]), consent)
            with mock.patch.object(h.time, "monotonic", return_value=1e20):
                self.assertIsNone(h.fetch())
