"""Инструмент show — «покажи мне», «открой эту новость»: фото, текст и данные из интернета в мини-окне «Показ»."""
from .. import showcase
from ..brain import brain


def tool_show(a):
    if (a.get("country") or "").strip():
        return _country(a["country"].strip())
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
                    "составляй сама: найди страницу через news или web_search либо покажи тему (query).")
    brain.js("chloeShow", {"loading": True, "title": title or query or url})
    try:
        shown = showcase.build(url=url, query=query, title=title, text=text, facts=a.get("facts"), images=a.get("images"))
    except Exception as e:
        brain.js("chloeShow", {"error": "Не получилось показать: {}".format(e), "title": title or query or url})
        return "Не могу показать: {}. Скажи пользователю и предложи другую ссылку или тему.".format(e)
    showcase.remember(shown)
    brain.js("chloeShow", shown)
    return showcase.summary(shown)


def _country(name):
    brain.js("chloeShow", {"loading": True, "title": name})
    try:
        shown = showcase.country(name)
    except Exception as e:
        brain.js("chloeShow", {"error": "Не получилось показать: {}".format(e), "title": name})
        return "Не могу показать страну: {}.".format(e)
    showcase.remember(shown)
    brain.js("chloeShow", shown)
    brain.js("chloeCountry", shown["country"])           # глобус: выделить страну и повернуться к ней
    an = shown.get("analysis") or {}
    lines = [showcase.DATA_NOTE, "Показала в окне «Показ»: что происходит в стране {} — разбор {} свежих новостей.".format(
        shown["country"], len(shown.get("news") or []))]
    if an:
        lines.append("Коротко: " + an["summary"] + (" Настроение: " + an["mood"] + "." if an.get("mood") else ""))
        lines += ["— {}: {}".format(t["title"], t["text"]) for t in an.get("themes", [])]
        if an.get("watch"):
            lines.append("Дальше смотреть: " + an["watch"])
    else:
        lines += ["— " + n["title"] for n in (shown.get("news") or [])[:6]]
    lines.append("Окно уже на экране — скажи голосом 2–3 фразы о главном, не читай всё.")
    return "\n".join(lines)
