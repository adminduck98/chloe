"""Конвейер серии одной командой (роадмап 2.1): сценарий → уровень → голос по времени → пакет к публикации."""
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from chloe import cartoon as C
from chloe import level_plan as LP

SCRIPT = """# Мия и золотой блок
Утро в деревне сакуры. Мия готова к забегу!
По тропинке блестят монетки — собираем! [монеты]
А вот загадочный блок. Ударь его, Мия! [блок]
Ой, шипы! Прыгай! [шипы]
Яма! Разбег — и вперёд! [яма]
Вот и портал. До завтра, друзья! [портал]
"""


class Parse(unittest.TestCase):
    def test_title_and_tags(self):
        s = C.parse(SCRIPT)
        self.assertEqual(s["title"], "Мия и золотой блок")
        self.assertEqual([b["action"] for b in s["beats"]], [None, "coins", "block", "spikes", "gap", "portal"])
        self.assertEqual(s["beats"][1]["text"], "По тропинке блестят монетки — собираем!")

    def test_guess_without_brackets_and_empty_brackets(self):
        s = C.parse("Мия перепрыгивает яму\nПросто бежит, прыгать не надо []")
        self.assertEqual([b["action"] for b in s["beats"]], ["gap", None])

    def test_unknown_tag_clear_error(self):
        with self.assertRaises(C.CartoonError) as e:
            C.parse("Летит [дракон]")
        self.assertIn("дракон", str(e.exception))

    def test_json_from_screenplay(self):
        s = C.parse('{"title": "Т", "scenes": [{"narration": "Монетки!", "action": "монеты"}, {"narration": ""}]}')
        self.assertEqual(s["beats"], [{"text": "Монетки!", "action": "coins"}])


class Level(unittest.TestCase):
    def plan(self, durations):
        s = C.parse(SCRIPT)
        times, end = C.timeline(s["beats"], durations)
        return s, times, end, C.plan_for(s["beats"], times, end)

    def test_actions_happen_while_voice_speaks(self):
        s, times, end, plan = self.plan([2.5, 3.0, 3.0, 2.0, 2.2, 2.6])
        kinds = [k for _, k, _ in plan.features]
        self.assertEqual(kinds, ["coins", "block", "spikes", "gap", "portal"])
        for (col, kind, n), beat in zip(plan.features, [times[1], times[2], times[3], times[4]]):
            t = LP.WAIT + (col - LP.START) / LP.SPEED                       # когда героиня у препятствия
            self.assertLess(abs(t - beat[2]), 1.2, kind)
        self.assertGreaterEqual(plan.seconds, end)                          # ролик не короче голоса

    def test_close_phrases_dont_merge_jumps_and_level_passes(self):
        _, _, _, plan = self.plan([0.8] * 6)                                # фразы очень короткие — препятствия теснятся
        cols = [(c, k) for c, k, _ in plan.features]
        for (a, ka), (b, _) in zip(cols, cols[1:]):
            self.assertGreaterEqual(b - a, LP.WIDTH.get(ka, 1) + LP.SPACE)
        ev = plan.events(15, plan.seconds)
        self.assertEqual(len(ev[-1]["taken"]), len(plan.coins))             # все монеты собраны
        self.assertIsNotNone(ev[-1]["block_hit"])
        for col, kind, n in plan.features:                                  # над шипами и ямой — в воздухе
            if kind in ("spikes", "gap"):
                for k in range(n * 10):
                    x = col + k / 10
                    self.assertTrue(plan.hero(LP.WAIT + (x - LP.START) / LP.SPEED)[2], (kind, x))

    def test_plan_file_roundtrip(self):
        _, _, _, plan = self.plan([2.0] * 6)
        with tempfile.TemporaryDirectory() as d:
            p = LP.Plan.load(plan.save(pathlib.Path(d) / "p.json"))
        self.assertEqual(p.features, plan.features)
        self.assertAlmostEqual(p.seconds, plan.seconds)
        self.assertEqual(LP.Plan.load(None).features, LP.Plan().features)  # без файла — демо, как раньше


@unittest.skipUnless(shutil.which("ffmpeg"), "нужен ffmpeg")
class Sound(unittest.TestCase):
    def test_voice_track_places_phrases(self):
        from chloe import studio

        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            tone = d / "a.mp3"
            studio.run_ffmpeg(["-f", "lavfi", "-i", "sine=f=440:d=1", tone])
            out = C.voice_track([(tone, 1.0, []), (None, 1.0, []), (tone, 1.0, [])], [(0.5, 1.5, 1), (2, 3, 2.5), (4, 5, 4.5)],
                                7.0, d / "v.wav")
            self.assertAlmostEqual(studio.duration(out), 7.0, delta=0.1)

    def test_package_without_model(self):
        from PIL import Image

        from chloe import studio

        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            Image.new("RGB", (1080, 1920), (120, 180, 90)).save(d / "f.png")
            video = d / "ep.mp4"
            studio.run_ffmpeg(["-loop", "1", "-i", d / "f.png", "-f", "lavfi", "-i", "anullsrc", "-t", "3", "-pix_fmt", "yuv420p",
                               "-shortest", video])
            s = C.parse(SCRIPT)

            def no_model(*a):
                raise RuntimeError("нет сети")

            with mock.patch("chloe.publish.suggestions", return_value=[]):
                report = C.package(video, s, [(0.2, 0.8, "Утро"), (0.8, 1.4, "в деревне.")], d / "pub", ask=no_model,
                                   progress=lambda *_: None)
            pub = d / "pub"
            text = (pub / "описание.txt").read_text(encoding="utf-8")
            self.assertIn("Мия и золотой блок", text)
            self.assertIn("мультик", text)                                  # запасные теги
            self.assertTrue((pub / "обложка.jpg").exists() and (pub / "субтитры-ru.srt").exists())
            self.assertEqual(Image.open(pub / "обложка.jpg").size, (1080, 1920))
            self.assertTrue(any("нейросеть" in r for r in report))


if __name__ == "__main__":
    unittest.main()
