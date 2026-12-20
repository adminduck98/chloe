"""Мышление через Qwen (QwenCloud) и DeepSeek (язык OpenAI Chat Completions), а с ключом Claude — и через Claude.

Те же инструменты, тот же мозг и те же два уровня (быстрый/сильный), что у Claude и Gemini.
Основной — тот, кого выбрал config.PROVIDER; второй (если есть его ключ) — запасной:
занятая, перегруженная или недоступная модель пропускается, шаг делает следующая.

Модель «X+thinking» — та же X, но с раздумьями (для сильного мозга Qwen).
Скриншоты видят Qwen и Claude; DeepSeek в API картинок не принимает — ему достаётся только текст.
С ключом Claude сильный мозг — Claude Sonnet (см. config.MIXED_STRONG), запросы к нему — claude_bridge.py.
"""
import base64
import os
import time

from .. import config, qwen_plan, usage
from ..brain import brain
from ..signals import STOPPED, interrupt
from ..tools import TOOLS, run_tool
from .claude_bridge import Refused, ask_claude
from .prompt import start_thinking, system_prompt
from ..vision import vision, wants_frame
from .router import NUDGE

QWEN_PAYG_URL = "https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1"
QWEN_TOKEN_PLAN_URL = "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"


def qwen_base_url(key=None):
    """Ключи QwenCloud привязаны к региону и к способу оплаты: обычный ключ (sk-…) — по факту, Сингапур;
    ключ подписки Token Plan (sk-sp-…) работает только через свой адрес. Другой регион — QWEN_BASE_URL."""
    if os.environ.get("QWEN_BASE_URL"):
        return os.environ["QWEN_BASE_URL"]
    key = config.QWEN_KEY if key is None else key
    return QWEN_TOKEN_PLAN_URL if (key or "").startswith("sk-sp-") else QWEN_PAYG_URL


PROVIDERS = {
    "ollama": {"images": False, "key": lambda: None},
    # Qwen обычно отвечает за 2–5 с, но бывает и 17–29 с на шаг: дольше QWEN_TIMEOUT не ждём — отвечает запасная модель
    "qwen": {"base_url": qwen_base_url(), "key": lambda: config.QWEN_KEY, "images": True,
             "timeout": float(os.environ.get("CHLOE_QWEN_TIMEOUT", "15"))},
    "deepseek": {"base_url": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                 "key": lambda: config.DEEPSEEK_KEY, "images": False},
    "anthropic": {"key": lambda: config.ANTHROPIC_KEY, "images": True},   # официальная библиотека Anthropic
    # Gemini через вход Google, совместимый с OpenAI: быстрый мозг для разговора (CHLOE_MODEL_FAST=gemini-3.5-flash).
    # Бесплатный тариф Google может использовать присланное для обучения — поэтому скриншоты ему не отправляются
    # (просьбы про экран берёт сильный мозг), а запасным он не становится: только если выбран явно.
    "gemini": {"base_url": os.environ.get("GEMINI_OPENAI_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"),
               "key": lambda: config.GEMINI_KEY, "images": False, "timeout": float(os.environ.get("CHLOE_GEMINI_TIMEOUT", "15"))},
}
THINKING = "+thinking"
# модели, которые видят картинки, хотя их провайдер в целом — нет: DeepSeek V4.1 Flash (с 2026, input_modalities
# text+image; замер 14.11.2026 — скриншот за 1,8 с против 4,4 с у Qwen). V4 Pro — только текст.
SEES_IMAGES = {m.strip() for m in os.environ.get("CHLOE_VISION_MODELS", "deepseek-flash").split(",") if m.strip()}
# провайдеры, которые не думают за Chloe (только картинки и видео): CHLOE_BRAIN_SKIP="qwen" — Qwen для мультиков
BRAIN_SKIP = {p.strip().lower() for p in os.environ.get("CHLOE_BRAIN_SKIP", "").split(",") if p.strip()}


def sees(model):
    """Видит ли эта модель картинки."""
    if config.PROVIDER == "ollama":
        return bool(model and model == config.MODEL_EYES)
    name = str(model or "").split("+")[0]
    if name in SEES_IMAGES:
        return True
    return bool(name) and PROVIDERS.get(provider_of(name), {}).get("images", False)


def _price(model):
    """Цена модели за миллион токенов (вход + выход) по usage.PRICES; неизвестна (Qwen по подписке) — 0."""
    p = usage.PRICES.get(str(model or "").split("+")[0])
    return (p[0] + p[3]) if p else 0.0
COOLDOWN = {429: 60, 500: 120, 502: 120, 503: 120, 504: 120, 529: 120}   # 529 — Claude перегружен
cooldown = {}   # модель → время, до которого её не трогаем
# кончились деньги на счёте (DeepSeek: 402 «Insufficient Balance», Claude: 400 «credit balance is too low») —
# весь этот провайдер отдыхает полчаса, отвечают другие (DeepSeek ↔ Claude); через полчаса пробуем снова сами
NO_MONEY_WAIT = float(os.environ.get("CHLOE_NO_MONEY_WAIT", "1800"))
NO_MONEY_WORDS = ("insufficient balance", "credit balance is too low", "insufficient_balance", "payment required",
                  "billing", "arrearage", "exceeded your current quota", "insufficient funds")


def is_no_money(e):
    """Ошибка «на счёте нет денег» (а не «слишком часто» или «перегружен»)."""
    if getattr(e, "status_code", None) == 402:
        return True
    text = str(getattr(e, "message", "") or e).lower()
    body = getattr(e, "body", None)
    if body:
        import json

        text += " " + json.dumps(body, ensure_ascii=False).lower()
    return any(w in text for w in NO_MONEY_WORDS)


def provider_of(model):
    if config.PROVIDER == "ollama":
        return "ollama"
    if model.startswith("claude"):
        return "anthropic"
    if model.startswith("gemini"):
        return "gemini"
    return "deepseek" if model.startswith("deepseek") else "qwen"


def make_clients():
    """{провайдер: клиент} — для всех, у кого есть ключ."""
    from openai import OpenAI

    if config.PROVIDER == "ollama":
        import httpx

        return {"ollama": OpenAI(api_key="ollama", base_url="http://127.0.0.1:11434/v1",
                                 http_client=httpx.Client(trust_env=False, follow_redirects=False),
                                 timeout=120, max_retries=0)}
    clients = {}
    for name, p in PROVIDERS.items():
        if not p["key"]():
            continue
        if name == "anthropic":
            from anthropic import Anthropic

            clients[name] = Anthropic(api_key=p["key"](), timeout=30, max_retries=0)
        else:
            # gzip, а не brotli: со старой библиотекой Brotli (<1.2) ответ сервера не распаковывается
            clients[name] = OpenAI(api_key=p["key"](), base_url=p["base_url"], timeout=p.get("timeout", 30), max_retries=0,
                                   default_headers={"Accept-Encoding": "gzip, deflate"})
    return clients


def request_args(model):
    """Имя модели для API и настройки раздумий. Для голосового помощника скорость важнее глубины."""
    if config.PROVIDER == "ollama":
        return model, {}
    name, thinking = (model[:-len(THINKING)], True) if model.endswith(THINKING) else (model, False)
    if provider_of(name) == "gemini":
        return name, {"reasoning_effort": "low" if thinking else "none"}   # голосу важнее скорость
    if provider_of(name) == "deepseek":
        # раздумья DeepSeek с инструментами требуют возвращать их текст в каждом запросе — без них проще и быстрее
        return name, {"extra_body": {"thinking": {"type": "disabled"}}}
    if thinking:
        return name, {"reasoning_effort": "low", "extra_body": {"enable_thinking": True}}
    return name, {"extra_body": {"enable_thinking": False}}


def backups(model):
    """Нужная модель, потом запасные (у кого есть ключ): для сильного мозга — сначала сильные, для быстрого — быстрые."""
    if config.PROVIDER == "ollama":
        return [model] if model in (config.MODEL_FAST, config.MODEL_STRONG, config.MODEL_EYES) and model else [config.MODEL_FAST]
    strong = model == config.MODEL_STRONG and model != config.MODEL_FAST
    if model == getattr(config, "MODEL_EYES", None):
        strong = True   # глаза заменяет тот, кто тоже видит экран, — сильный, а не быстрый DeepSeek
    providers = [config.PROVIDER] + [p for p in PROVIDERS if p not in (config.PROVIDER, "ollama")]
    same_tier = [(config.STRONG_DEFAULT if strong else config.FAST_DEFAULT)[p] for p in providers if config.has_key(p)]
    other_tier = [(config.FAST_DEFAULT if strong else config.STRONG_DEFAULT)[p] for p in providers if config.has_key(p)]
    order = [model, config.MODEL_STRONG if strong else config.MODEL_FAST] + same_tier + other_tier
    known = [_price(c) for c in (config.MODEL_FAST, config.MODEL_STRONG, getattr(config, "MODEL_EYES", None)) if c and _price(c)]
    cap = max(known) if known else None             # цены выбранных моделей неизвестны (Qwen по подписке) — без потолка
    seen, out = set(), []
    for m in order:
        chosen = (model, config.MODEL_FAST, config.MODEL_STRONG, getattr(config, "MODEL_EYES", None))
        chosen_gemini = m and m.startswith("gemini") and m in chosen
        if m and m not in chosen and cap is not None and _price(m) > cap * 1.5:
            continue                                    # запасная не дороже выбранных: выбран Haiku — Sonnet не позовём
        if m and provider_of(m) in BRAIN_SKIP and m not in chosen:
            continue                                    # этот провайдер — только для картинок и видео
        if m and m not in seen and (m.split("+")[0][:4] in ("qwen", "deep", "clau") or chosen_gemini) \
                and config.has_key(provider_of(m)):
            seen.add(m)
            out.append(m)
    now = time.time()
    if qwen_plan.exhausted(now) and any(provider_of(m) != "qwen" for m in out):
        out = [m for m in out if provider_of(m) != "qwen"]   # пакет Qwen исчерпан — сразу запасные
    ready = [m for m in out if cooldown.get(m, 0) <= now]
    return ready or sorted(out, key=lambda m: cooldown.get(m, 0))[:1]


def tool_specs(only=None):
    """only — имена инструментов (агенту даётся только его набор); None — все."""
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in TOOLS if only is None or t["name"] in only]


def for_provider(messages, provider, model=None):
    """История для конкретного провайдера: без служебных полей ("_anthropic"), а модели, которые не видят картинки
    (DeepSeek V4 Pro), получают вместо них пометку."""
    images = sees(model) if model else PROVIDERS[provider]["images"]
    out = []
    for m in messages:
        if any(k.startswith("_") for k in m):
            m = {k: v for k, v in m.items() if not k.startswith("_")}
        if isinstance(m.get("content"), list) and not images:
            text = " ".join(c["text"] for c in m["content"] if c.get("type") == "text")
            m = dict(m, content=text + " [скриншот: эта модель картинки не видит]")
        out.append(m)
    return out


KEEP_IMAGES = 2


def keep_last_images(messages, keep=KEEP_IMAGES):
    """Модели нужны только свежие скриншоты: старые в этой же задаче заменяются пометкой.
    Иначе на пятом шаге уходит пять картинок — медленно и дорого. История не меняется — меняется копия запроса."""
    seen, out = 0, []
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]):
            seen += 1
            if seen > keep:
                m = dict(m, content=[{"type": "text", "text": "[прошлый скриншот убран — смотри свежий ниже]"}])
        out.append(m)
    return list(reversed(out))


def chat(clients, messages, model, tools=True, max_tokens=1500):
    """Один запрос с запасными моделями. Возвращает (сообщение ответа, модель, которая ответила)."""
    import anthropic
    import openai

    messages = keep_last_images(messages)
    models = backups(model)
    if any(isinstance(x.get("content"), list) for x in messages if x.get("role") == "user"):
        models = sorted(models, key=lambda x: not sees(x))   # есть скриншот — сначала те, кто его увидит
    def limit_for(m):
        return None if config.PROVIDER == "ollama" else usage.over_limit(m)

    allowed = [m for m in models if not limit_for(m)]
    for m in models:
        hit = limit_for(m)
        if hit:
            tell_day_limit(*hit)
    if not allowed:
        from types import SimpleNamespace

        name, limit = usage.over_limit(models[0])
        return SimpleNamespace(content="Дневной лимит на мышление исчерпан ({} — ${:.2f}). Продолжу завтра; поднять лимит — "
                                       "CHLOE_DAY_LIMIT в ~/.bashrc.".format(name, limit), tool_calls=None), LIMIT
    models = allowed
    for i, m in enumerate(models):
        provider = provider_of(m)
        try:
            started = time.time()
            if provider == "anthropic":
                msg = ask_claude(clients[provider], messages, m, tools=tools, max_tokens=max_tokens)
                usage.from_anthropic(m, getattr(msg, "usage", None), time.time() - started)
            else:
                name, extra = request_args(m)
                resp = clients[provider].chat.completions.create(
                    model=name, messages=for_provider(messages, provider, m), max_tokens=max_tokens,
                    **({"tools": tool_specs(tools if isinstance(tools, (set, list, tuple, frozenset)) else None)} if tools else {}),
                    **extra)
                msg = resp.choices[0].message
                label = "ollama/" + m if provider == "ollama" else m
                usage.from_openai(label, getattr(resp, "usage", None), time.time() - started)
                if provider == "qwen" and qwen_plan.mark_ok():
                    print("[кредиты Qwen снова есть — Qwen отвечает]")
            print("[{} · {:.1f} с]".format(m, time.time() - started))
            return msg, m
        except (openai.APIStatusError, openai.APIConnectionError,
                anthropic.APIStatusError, anthropic.APIConnectionError, Refused) as e:
            code = getattr(e, "status_code", None)
            refused = isinstance(e, Refused)   # Claude отказался — пусть ответит другая модель
            broke = not refused and is_no_money(e)
            if broke:                          # нет денег у провайдера — пропускаем все его модели, отвечает другой
                later = [x for x in models[i + 1:] if provider_of(x) != provider]
                for x in set(models) | {config.MODEL_FAST, config.MODEL_STRONG, getattr(config, "MODEL_EYES", None)} - {None}:
                    if provider_of(x) == provider:
                        cooldown[x] = time.time() + NO_MONEY_WAIT
                tell_no_money(provider, later[0] if later else None)
                if not later:
                    raise
                models[i + 1:] = later
                print("[{}: на счёте нет денег — {} мин отвечает {}]".format(m, int(NO_MONEY_WAIT // 60), later[0]))
                continue
            if code is not None and code not in COOLDOWN or refused and i == len(models) - 1:
                raise
            wait = 0 if refused else COOLDOWN.get(code, 60)
            if provider == "qwen" and qwen_plan.is_quota_error(e):
                wait = qwen_plan.RETRY_AFTER
                if qwen_plan.mark_exhausted():
                    tell_quota_over(models[i + 1] if i + 1 < len(models) else None)
            cooldown[m] = time.time() + wait
            if i == len(models) - 1:
                raise
            print("[{} недоступна ({}), пропускаю её на {} с, пробую {}]".format(m, code or ("отказ" if refused else "нет связи"), wait, models[i + 1]))


LIMIT = "day-limit"
_limit_told = set()


def tell_day_limit(name, limit):
    """Один раз в день на провайдера: его дневной лимит в долларах исчерпан — дальше отвечают другие."""
    key = (name, time.strftime("%Y-%m-%d"))
    if key in _limit_told:
        return
    _limit_told.add(key)
    text = "Дневной лимит {} ${:.2f} исчерпан — сегодня он больше не отвечает.".format(
        {"deepseek": "DeepSeek", "anthropic": "Claude"}.get(name, name), limit)
    print("[{}]".format(text))
    try:
        from ..journal import journal
        journal.add("system", "Мышление", text, ok=False)
    except Exception:
        pass


_money_told = {}


def tell_no_money(provider, next_model):
    """Раз в час на провайдера: на его счёте кончились деньги — кто отвечает дальше (в журнал и в консоль)."""
    now = time.time()
    if now - _money_told.get(provider, 0) < 3600:
        return
    _money_told[provider] = now
    name = {"deepseek": "DeepSeek", "anthropic": "Claude", "qwen": "Qwen", "gemini": "Gemini"}.get(provider, provider)
    text = "На счёте {} кончились деньги. ".format(name) + (
        "Пока отвечаю через {}; {} попробую снова через {} мин.".format(next_model, name, int(NO_MONEY_WAIT // 60))
        if next_model else "Запасного мозга с деньгами нет — пополните счёт.")
    print("[{}]".format(text))
    try:
        from ..journal import journal
        journal.add("system", "Мышление", text, ok=False)
    except Exception:
        pass


def tell_quota_over(next_model):
    """Один раз: пакет Qwen закончился — кто отвечает дальше."""
    text = "Кредиты Qwen закончились. " + ("Пока отвечаю через {}.".format(
        "DeepSeek" if next_model.startswith("deepseek") else "Claude") if next_model else "Запасной модели нет.")
    print("[{}]".format(text))
    try:
        from ..journal import journal
        journal.add("system", "Мышление", text, ok=False)
        from ..voice import voice
        voice.say(text)
    except Exception:
        pass


def as_history(msg):
    """Ответ модели — в историю; текст раздумий сохраняем: Qwen и DeepSeek просят возвращать его вместе с инструментами."""
    entry = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        entry["tool_calls"] = [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}}
                               for c in msg.tool_calls]
    if getattr(msg, "anthropic_content", None):
        entry["_anthropic"] = msg.anthropic_content   # Claude получит свой ответ неизменным
    reasoning = getattr(msg, "reasoning_content", None) or (getattr(msg, "model_extra", None) or {}).get("reasoning_content")
    if reasoning:
        entry["reasoning_content"] = reasoning
    return entry


def tool_messages(call_id, out):
    """Результат инструмента. Картинку (скриншот) в ответ инструмента не положить — она идёт следом от пользователя."""
    if not isinstance(out, list):
        return [{"role": "tool", "tool_call_id": call_id, "content": str(out)}]
    text = " ".join(c["text"] for c in out if c["type"] == "text") or "Скриншот ниже."
    images = [{"type": "image_url", "image_url": {"url": "data:{};base64,{}".format(c["source"]["media_type"], c["source"]["data"])}}
              for c in out if c["type"] == "image"]
    msgs = [{"role": "tool", "tool_call_id": call_id, "content": text}]
    if images:
        msgs.append({"role": "user", "content": [{"type": "text", "text": "Скриншот к результату инструмента:"}] + images})
    return msgs


def parse_args(raw):
    import json

    try:
        args = json.loads(raw or "{}")
        return args if isinstance(args, dict) else {}
    except ValueError:
        return {}


def think_openai(clients, messages, user_text, route):
    if not messages or messages[0].get("role") != "system":
        messages.insert(0, {"role": "system", "content": ""})
    messages[0]["content"] = system_prompt()   # память и навыки могли измениться
    text = start_thinking(user_text)
    frame = vision.fresh_frame() if sees(route.model) and wants_frame(user_text) else None
    if config.PROVIDER == "ollama" and wants_frame(user_text) and not frame:
        text += " [Кадр не приложен. Не утверждай, что видишь экран.]"
    if frame:   # постоянное зрение: что пользователь видит прямо сейчас
        messages.append({"role": "user", "_vision": True, "content": [   # _vision: служебная пометка, в модель не уходит
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.standard_b64encode(frame).decode()}}]})
    else:
        messages.append({"role": "user", "content": text})
    had_error = False
    for _ in range(30):   # предохранитель от бесконечного цикла
        if interrupt.is_set():
            break
        msg, _model = chat(clients, messages, route.model)
        if interrupt.is_set():   # ответ пришёл после «стоп» — не выполняем его
            break
        if _model == LIMIT:
            return msg.content
        calls = msg.tool_calls or []
        if calls and route.redo_for([c.function.name for c in calls]):
            continue   # быстрый мозг взялся за сложное — этот шаг заново делает сильный
        text = (msg.content or "").strip()
        verdict = None if calls else route.check_answer(text)
        if verdict == "redo":
            continue
        messages.append(as_history(msg))
        if verdict == "nudge":
            messages.append({"role": "user", "content": NUDGE})
            continue
        if not calls:
            if not had_error:
                brain.success()
            return text or "Не получилось ответить, попробуйте сказать иначе."
        results, step_failed = [], False
        for call in calls:
            if interrupt.is_set():
                results += tool_messages(call.id, "Не выполнено: пользователь сказал «стоп».")
                continue
            out, is_error, failed = run_tool(call.function.name, parse_args(call.function.arguments))
            had_error, step_failed = had_error or failed, step_failed or failed
            results += tool_messages(call.id, ("Ошибка: " + str(out)) if is_error and not isinstance(out, list) else out)
        # сначала все ответы инструментов, потом картинки — так требует формат OpenAI
        messages += [m for m in results if m["role"] == "tool"] + [m for m in results if m["role"] != "tool"]
        route.after_step(step_failed)
        brain.state("thinking")
    else:
        return "Я остановилась: слишком много шагов подряд."
    messages.append({"role": "assistant", "content": STOPPED})
    return None


def forget_old_openai(messages, limit=40):
    """Старые скриншоты — убрать, длинную историю — укоротить (начиная с просьбы пользователя)."""
    for m in messages:
        if m["role"] == "user" and isinstance(m.get("content"), list):
            if m.pop("_vision", False):   # просьба с кадром постоянного зрения: слова остаются, картинка уходит
                m["content"] = " ".join(c["text"] for c in m["content"] if c.get("type") == "text") + " [кадр экрана удалён]"
            else:
                m["content"] = "[старый скриншот удалён]"
    system = messages[:1] if messages and messages[0]["role"] == "system" else []
    rest = messages[len(system):]
    while len(rest) > limit:
        rest.pop(0)
        while rest and not (rest[0]["role"] == "user" and isinstance(rest[0].get("content"), str)
                            and not rest[0]["content"].startswith("[старый скриншот")):
            rest.pop(0)
    messages[:] = system + rest


def ask_short_openai(clients, prompt):
    msg, _ = chat(clients, [{"role": "user", "content": prompt}], config.MODEL_FAST, tools=False, max_tokens=40)
    return msg.content or ""
