"""Инструмент show — «покажи мне», «покажи эту страницу»: фото, текст и данные из интернета в мини-окне «Показ»."""
from .. import showcase
from ..brain import brain


def tool_show(a):
    url, query = (a.get("url") or "").strip(), (a.get("query") or "").strip()
    text, title = (a.get("text") or "").strip(), (a.get("title") or "").strip()
    if not (url or query or text):
        return "Что показать? Нужна ссылка (url), тема (query) или свой текст (text)."
    if url:
        from . import url_allowed

        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if not url_allowed(url):
            return ("Отказано: адрес этой страницы не встречался ни в поиске, ни в словах пользователя — адреса не "
                    "составляй сама: найди страницу через web_search либо покажи тему (query).")
    brain.js("chloeShow", {"loading": True, "title": title or query or url})
    try:
        shown = showcase.build(url=url, query=query, title=title, text=text, facts=a.get("facts"), images=a.get("images"))
    except Exception as e:
        brain.js("chloeShow", {"error": "Не получилось показать: {}".format(e), "title": title or query or url})
        return "Не могу показать: {}. Скажи пользователю и предложи другую ссылку или тему.".format(e)
    showcase.remember(shown)
    brain.js("chloeShow", shown)
    return showcase.summary(shown)

