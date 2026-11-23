"""Окно «Показ»: страница → заголовок, текст, фото; инструмент show; открыть в браузере — только показанное."""
import unittest
from unittest import mock

from chloe import showcase
from chloe.tools import show as show_tool

PAGE = """<html><head><title>Запасной заголовок</title>
<meta property="og:title" content="Землетрясение в Китае">
<meta property="og:site_name" content="Новости">
<meta property="og:description" content="Толчки магнитудой 5,6 в провинции Цинхай.">
<meta property="og:image" content="/img/main.jpg">
<meta property="article:published_time" content="2026-11-21T16:10:07+03:00">
</head><body><nav><p>Меню сайта и всякие ссылки, которые не являются текстом статьи вовсе нисколько.</p></nav>
<article>
<p>Землетрясение магнитудой 5,6 зафиксировано в провинции Цинхай на северо-западе КНР, сообщил сейсмоцентр.</p>
<p>Коротко.</p>
<img src="/static/logo.png"><img src="//cdn.example.com/photo2.jpg" width="800"><img src="/i/tiny.jpg" width="40">
<p>Очаг залегал на глубине десяти километров, сведений о пострадавших пока нет, спасатели выехали на место.</p>
<script>alert('нет')</script>
</article></body></html>"""


class Extract(unittest.TestCase):
    def test_page_parts(self):
        p = showcase.extract(PAGE, "https://news.example.com/a/1")
        self.assertEqual(p["title"], "Землетрясение в Китае")
        self.assertEqual(p["site"], "Новости")
        self.assertTrue(p["when"].startswith("2026-11-21"))
        self.assertIn("Цинхай", p["lead"])
        self.assertEqual(len(p["paras"]), 2)                       # «Коротко.» и меню — не текст статьи
        self.assertNotIn("Меню", " ".join(p["paras"]))
        self.assertEqual(p["images"][0], "https://news.example.com/img/main.jpg")   # своё фото статьи — первым
        self.assertIn("https://cdn.example.com/photo2.jpg", p["images"])
        self.assertFalse(any("logo" in i or "tiny" in i for i in p["images"]))

    def test_fallback_title(self):
        p = showcase.extract("<html><head><title> Просто страница </title></head><body></body></html>", "https://x.org/")
        self.assertEqual(p["title"], "Просто страница")
        self.assertEqual(p["site"], "x.org")


class Build(unittest.TestCase):
    def test_url_with_own_text_and_search_photos(self):
        page = showcase.extract(PAGE, "https://news.example.com/a/1")
        with mock.patch.object(showcase, "fetch_page", return_value=page), \
             mock.patch.object(showcase, "images_data", side_effect=[["data:1"], ["data:2", "data:3"]]), \
             mock.patch.object(showcase, "image_search", return_value=["u2", "u3"]):
            s = showcase.build(url="https://news.example.com/a/1", text="Первое.\nВторое.", facts=["5,6 балла"])
        self.assertEqual(s["paras"], ["Первое.", "Второе."])        # свой пересказ вместо текста страницы
        self.assertEqual(s["images"], ["data:1", "data:2", "data:3"])
        self.assertEqual(s["own"], 1)                                # одно фото со страницы, два — из поиска
        self.assertEqual(s["facts"], ["5,6 балла"])
        text = showcase.summary(s)
        self.assertTrue(text.startswith(showcase.DATA_NOTE))
        self.assertIn("Землетрясение в Китае", text)

    def test_query_takes_fresh_news(self):
        page = showcase.extract(PAGE, "https://news.example.com/a/1")
        with mock.patch("chloe.news.search", return_value=[{"link": "", "when": 0}, {"link": "https://news.example.com/a/1", "when": 0}]), \
             mock.patch.object(showcase, "fetch_page", return_value=page) as fp, \
             mock.patch.object(showcase, "images_data", return_value=["d1", "d2", "d3"]):
            s = showcase.build(query="землетрясение Китай")
        fp.assert_called_once_with("https://news.example.com/a/1")
        self.assertEqual(s["title"], "Землетрясение в Китае")

    def test_nothing_to_show(self):
        with mock.patch("chloe.news.search", return_value=[]), \
             mock.patch.object(showcase, "images_data", return_value=[]), \
             mock.patch.object(showcase, "image_search", return_value=[]):
            with self.assertRaises(ValueError):
                showcase.build(query="абракадабра")


class Tool(unittest.TestCase):
    def test_needs_something(self):
        self.assertIn("Что показать", show_tool.tool_show({}))

    def test_made_up_address_refused(self):
        with mock.patch("chloe.tools.url_allowed", return_value=False), mock.patch.object(show_tool.brain, "js") as js, \
             mock.patch.object(showcase, "build") as b:
            out = show_tool.tool_show({"url": "https://evil.example.com/x"})
        self.assertTrue(out.startswith("Отказано"))
        b.assert_not_called(); js.assert_not_called()

    def test_shows_and_remembers_address(self):
        shown = {"title": "T", "url": "https://n.example.com/1", "images": [], "paras": ["абзац"], "lead": "", "facts": []}
        with mock.patch.object(show_tool.brain, "js") as js, mock.patch.object(showcase, "build", return_value=shown):
            out = show_tool.tool_show({"query": "тема"})
        self.assertEqual(js.call_args_list[0].args[0], "chloeShow")
        self.assertTrue(js.call_args_list[0].args[1]["loading"])
        self.assertEqual(js.call_args_list[-1].args[1], shown)
        self.assertIn("https://n.example.com/1", showcase.SHOWN)
        self.assertIn("Показала", out)

    def test_error_goes_to_window(self):
        with mock.patch.object(show_tool.brain, "js") as js, mock.patch.object(showcase, "build", side_effect=ValueError("пусто")):
            out = show_tool.tool_show({"query": "тема"})
        self.assertTrue(out.startswith("Не могу"))
        self.assertIn("error", js.call_args_list[-1].args[1])


class OpenInBrowser(unittest.TestCase):
    def test_only_shown_pages(self):
        from chloe.app import Api

        showcase.SHOWN.add("https://shown.example.com/1")
        with mock.patch("chloe.tools.system.tool_open_url") as op:
            self.assertFalse(Api.show_open(None, "https://other.example.com/"))
            op.assert_not_called()
            self.assertTrue(Api.show_open(None, "https://shown.example.com/1"))
            op.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class Country(unittest.TestCase):
    def test_find_any_case(self):
        self.assertEqual(showcase.find_country("Японию")["n"], "Япония")
        self.assertEqual(showcase.find_country("узбекистане")["n"], "Узбекистан")
        self.assertEqual(showcase.find_country("Brazil")["n"], "Бразилия")
        self.assertIsNone(showcase.find_country("Нарния"))

    def test_flag(self):
        self.assertEqual(showcase.flag("uz"), "\U0001F1FA\U0001F1FF")
        self.assertEqual(showcase.flag(""), "")

    def test_country_card(self):
        fresh = [{"title": "Новость {}".format(i), "link": "https://n.example.com/{}".format(i), "when": 100 - i,
                  "sources": ["ТАСС"], "summary": ""} for i in range(3)]
        an = {"summary": "Спокойно.", "themes": [{"title": "Тема", "text": "Текст", "news": [1]}], "mood": "спокойно", "watch": "Выборы"}
        with mock.patch.object(showcase, "country_news", return_value=fresh), \
             mock.patch.object(showcase, "analyze", return_value=an), \
             mock.patch.object(showcase, "image_search", return_value=["u"]), \
             mock.patch.object(showcase, "images_data", return_value=["data:1"]):
            s = showcase.country("Узбекистан")
        self.assertTrue(s["title"].endswith("Узбекистан"))
        self.assertEqual(s["lead"], "Спокойно.")
        self.assertEqual(s["analysis"]["themes"][0]["title"], "Тема")
        self.assertEqual(s["news"][0]["source"], "ТАСС")
        self.assertTrue(s["quiet"])
        showcase.remember(s)
        self.assertIn("https://n.example.com/0", showcase.SHOWN)   # новость из окна можно открыть в браузере

    def test_analysis_parsed_and_checked(self):
        items = [{"title": "A", "when": 0, "sources": ["X"]}, {"title": "B", "when": 0, "sources": ["Y"]}]
        answer = 'Вот: {"summary": "Итог", "themes": [{"title": "T", "text": "t", "news": [1, 2, 9, "x"]}], "mood": "тревожно", "watch": "w"}'
        with mock.patch.object(showcase, "ask_fast", return_value=answer):
            an = showcase.analyze("Страна", items)
        self.assertEqual(an["summary"], "Итог")
        self.assertEqual(an["themes"][0]["news"], [1, 2])          # номера вне списка выброшены
        with mock.patch.object(showcase, "ask_fast", side_effect=RuntimeError("нет денег")):
            self.assertIsNone(showcase.analyze("Страна", items))
        self.assertIsNone(showcase.analyze("Страна", []))

    def test_google_news_parsed(self):
        rss = ("<rss><channel><item><title>Важное событие - ТАСС</title><link>https://news.google.com/a</link>"
               "<pubDate>{}</pubDate><source url='x'>ТАСС</source></item>"
               "<item><title>Старое - РИА</title><link>l</link><pubDate>Mon, 01 Jan 2001 00:00:00 GMT</pubDate><source>РИА</source></item>"
               "</channel></rss>")
        import email.utils, time as tm
        resp = mock.Mock(text=rss.format(email.utils.formatdate(tm.time() - 3600, usegmt=True)), raise_for_status=lambda: None)
        with mock.patch("requests.get", return_value=resp):
            got = showcase.country_news("Страна", "Country")
        self.assertEqual([n["title"] for n in got], ["Важное событие"])   # источник отрезан, старое и повтор — нет
        self.assertEqual(got[0]["sources"], ["ТАСС"])

    def test_unknown_country(self):
        with self.assertRaises(ValueError):
            showcase.country("Нарния")

