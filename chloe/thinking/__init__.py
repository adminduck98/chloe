"""Мышление: какая модель думает (Gemini или DeepSeek) и общий вход для главного цикла.
С ключами обоих Gemini — основной, DeepSeek — запасной: Gemini не ответил — просьбу делает DeepSeek."""
from .. import config
from ..config import GEMINI_KEY
from .gemini import forget_old_gemini, think_gemini
from .openai_chat import ask_short_openai, forget_old_openai, make_clients, think_openai
from .router import Route
from ..brain import brain
from ..experience import recalled
from ..journal import journal
from ..memory import memory
from ..signals import state


def think(client, messages, user_text):
    route = Route(user_text)   # быстрый или сильный мозг — решается по ходу
    state["task_used"] = []    # что Chloe передавала инструментам в этой просьбе
    state["task_failed"] = {}  # какие шаги в этой просьбе не сработали (чтобы не повторять их по кругу)
    brain.task()
    if config.PROVIDER in config.OPENAI_STYLE:
        answer = think_openai(client, messages, user_text, route)
    else:
        try:
            answer = think_gemini(client, messages, user_text, route)
        except Exception as e:
            if not config.DEEPSEEK_KEY:
                raise
            print("[Gemini не ответил ({}) — эту просьбу делает DeepSeek]".format(str(e)[:80]))
            journal.add("brain", "Мышление", "Gemini не ответил — запасной мозг DeepSeek", {"error": str(e)[:300]}, ok=False)
            answer = think_backup(user_text, route)
    show_recall(user_text, " ".join(state["task_used"]) + " " + (answer or ""))
    return answer


_backup = {"clients": None, "messages": []}   # запасной мозг DeepSeek: свои клиенты и своя история


def think_backup(user_text, route):
    """Просьба, на которую Gemini не ответил, — DeepSeek-ом (тот же уровень: быстрый или сильный)."""
    if _backup["clients"] is None:
        _backup["clients"] = make_clients()
    strong = route.model != route.fast
    route.fast, route.strong, route.eyes = config.FAST_DEFAULT["deepseek"], config.STRONG_DEFAULT["deepseek"], None
    route.model = route.strong if strong else route.fast
    forget_old_openai(_backup["messages"])
    return think_openai(_backup["clients"], _backup["messages"], user_text, route)


def show_recall(user_text, used_text):
    """Воспоминания, которые реально пригодились, загораются в мозге зелёным и пишутся в журнал."""
    for text in recalled(user_text, used_text, memory.items):
        brain.recall(text)
        journal.add("memory", "Память", "Вспомнила: " + text, {"text": text, "recall": True})


def forget_old(messages):
    if config.PROVIDER in config.OPENAI_STYLE:
        forget_old_openai(messages)
    else:
        forget_old_gemini(messages)


def make_client():
    if config.PROVIDER in config.OPENAI_STYLE:
        return make_clients()
    from google import genai
    from google.genai import types

    # без долгих повторов: при перегрузке быстрее перейти на запасную модель
    return genai.Client(api_key=GEMINI_KEY, http_options=types.HttpOptions(
        timeout=25000,   # мс: зависшая модель не должна держать Chloe долго — лучше перейти на запасную
        retry_options=types.HttpRetryOptions(attempts=1)))   # повторы не нужны: есть запасные модели


def ask_short(client, prompt):
    """Короткий ответ быстрой модели без инструментов (например, название темы во сне)."""
    if config.PROVIDER in config.OPENAI_STYLE:
        return ask_short_openai(client, prompt)
    from google.genai import types

    from .gemini import gemini_generate

    cfg = types.GenerateContentConfig(max_output_tokens=40)
    resp = gemini_generate(client, [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])], cfg, config.MODEL_FAST)
    return "".join(p.text for p in (resp.candidates[0].content.parts or []) if p.text and not p.thought)
