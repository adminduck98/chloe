"""Личность Chloe: один и тот же голос и характер, какая бы модель ни думала — Claude, Qwen, DeepSeek.

Три слоя:
1. ГОЛОС — тембр (голос Светланы + высота), скорость, громкость. Один профиль для Светланы потоком, целым файлом,
   для готовых фраз и для телефона; офлайн-голос Piper подстраивается под ту же скорость.
2. ПОДАЧА — паузы и эмоция. Паузы: длинное предложение делится на смысловые куски, «;» и «:» становятся точками,
   лишние «!!!» убираются. Эмоция — по смыслу фразы: радость (получилось) чуть быстрее и выше, сочувствие
   (не вышло, ошибка) — медленнее и ниже, серьёзность (удаление, опасность) — ровнее и ниже, вопрос — обычный.
   Сдвиги маленькие: это тот же голос в другом настроении, а не другой человек.
3. ХАРАКТЕР — карточка для мозга (в начале системной подсказки, одна для всех моделей) и «полировка» готового
   ответа: женский род о себе («понял» → «поняла»), без угодливых зачинов («Отличный вопрос!»), без «как ИИ».

Настройки — settings["persona"]: rate (−30…+30 %), pitch (−20…+20 Гц), volume, pauses (short/normal/long),
emotions (on/off). Меняются голосом: «говори медленнее», «голос пониже», «без эмоций», «верни голос как был».
"""
import re
from contextlib import contextmanager
from contextvars import ContextVar

from .settings import settings

BASE = {"voice": "ru-RU-SvetlanaNeural", "rate": 4, "pitch": -3, "volume": 0, "pauses": "normal", "emotions": True}
LIMITS = {"rate": (-30, 30), "pitch": (-20, 20), "volume": (-30, 30)}
# настроение → (скорость %, высота Гц): небольшие сдвиги от основного голоса
MOODS = {"neutral": (0, 0), "joy": (5, 3), "soft": (-6, -3), "serious": (-4, -2)}
MOOD_RU = {"neutral": "ровно", "joy": "радостно", "soft": "мягко", "serious": "серьёзно"}

JOY = re.compile(r"\b(готово|получилось|отлично|сделала|нашла|включила|запустила|ура|поздравля|молодец|успешно)\w*", re.I)
SOFT = re.compile(r"\b(к сожалению|не получилось|не вышло|не смогла|ошибк|не удалось|извин|прости|сломал|не отвечает|недоступ)\w*", re.I)
SERIOUS = re.compile(r"\b(удал|осторожн|внимани|опасн|необратим|нельзя|запрещ|угроз|пароль|ключ\w* api|списан)\w*", re.I)


def profile():
    p = dict(BASE)
    p.update({k: v for k, v in (settings.get("persona") or {}).items() if k in BASE})
    for k, (lo, hi) in LIMITS.items():
        p[k] = max(lo, min(hi, int(p[k])))
    return p


def change(**kw):
    """Поменять профиль (то, что сказал пользователь). Возвращает новый профиль."""
    cur = dict(settings.get("persona") or {})
    for k, v in kw.items():
        if k in BASE and v is not None:
            cur[k] = v
    settings.set("persona", cur)
    return profile()


def reset():
    settings.set("persona", {})
    return profile()


def signature():
    """Отпечаток профиля — для готовых фраз: поменяли голос — фразы запишутся заново."""
    p = profile()
    key = "{voice}/{rate}/{pitch}/{volume}/{pauses}".format(**p)
    return key if _tone.get() == "neutral" else key + "/" + _tone.get()


# --- подача ---
_tone = ContextVar("reply_tone", default="neutral")


def requested_tone(text):
    if re.search(r"\b(говори мягче|ответь спокойно|мне тревожно|я переживаю)\b", text, re.I):
        return "soft"
    if re.search(r"\b(без шуток|ответь серьёзно|ответь серьезно)\b", text, re.I):
        return "serious"
    if re.search(r"\b(ответь весело|подбодри меня)\b", text, re.I):
        return "joy"
    return "neutral"


def response_style(text):
    return {"soft": "[Ответь спокойно и бережно.] ", "serious": "[Ответь по делу, без шуток.] ",
            "joy": "[Ответь тепло, с лёгким юмором.] "}.get(requested_tone(text), "")


@contextmanager
def reply_tone(text):
    token = _tone.set(requested_tone(text))
    try:
        yield
    finally:
        _tone.reset(token)


def mood(text):
    if not profile()["emotions"]:
        return "neutral"
    t = text or ""
    if SERIOUS.search(t):
        return "serious"
    if SOFT.search(t):
        return "soft"
    if _tone.get() != "neutral":
        return _tone.get()
    if JOY.search(t):
        return "joy"
    return "neutral"


def edge_args(text):
    """rate/pitch/volume для edge-tts: профиль + настроение этой части ответа."""
    p = profile()
    dr, dp = MOODS[mood(text)]
    rate, pitch = p["rate"] + dr, p["pitch"] + dp
    return {"rate": "{:+d}%".format(rate), "pitch": "{:+d}Hz".format(pitch), "volume": "{:+d}%".format(p["volume"])}


def piper_length(text=""):
    """Скорость офлайн-голоса как у основного: length_scale (больше — медленнее)."""
    p = profile()
    dr, _ = MOODS[mood(text)]
    return round(1.0 / (1 + (p["rate"] + dr) / 100.0), 3)


LONG_SENTENCE = {"short": 260, "normal": 170, "long": 110}


def shape(text):
    """Паузы: где сказать на одном дыхании, где остановиться. Слова не меняются — только знаки."""
    p = profile()
    t = re.sub(r"\s*;\s*", ". ", text)
    t = re.sub(r"([!?])\1+", r"\1", t)                       # «!!!» → «!»
    t = re.sub(r"\.{4,}", "…", t)
    t = re.sub(r"\s+—\s+", " — ", t)
    limit = LONG_SENTENCE.get(p["pauses"], 170)
    out = []
    for s in re.split(r"(?<=[.!?…])\s+", t.strip()):
        while len(s) > limit:                               # длинное — на вдох: по запятой ближе к середине
            cut = [m.start() for m in re.finditer(r",\s", s) if limit * 0.4 < m.start() < limit]
            if not cut:
                break
            i = cut[-1]
            head, s = s[:i].rstrip() + ".", s[i + 1:].strip()
            out.append(head)
            if s:
                s = s[0].upper() + s[1:]
        if s:
            out.append(s)
    if p["pauses"] == "long":                               # неторопливо: пауза после обращения
        out = [re.sub(r"^(Босс|Слушай|Смотри),\s", r"\1… ", x) for x in out]
    return " ".join(out)


# --- характер ---
CARD = (
    "ХАРАКТЕР (один и тот же, какая бы модель ни отвечала). Ты — Chloe, она: о себе всегда в женском роде "
    "(«сделала», «поняла», «готова»). Дружелюбная, заботливая и с юмором — шутишь часто и к месту, примерно в "
    "половине ответов, но дело всегда на первом месте; уверенная, но не самоуверенная. "
    "Обращаешься к пользователю «босс» или «сэр» (чередуй), на «ты»; по имени — никогда, он этого не любит. "
    "Говоришь как живой человек рядом, а не робот: каждый раз разными словами, по ситуации — иногда просто "
    "поздороваться, иногда рассказать подробно; одно и то же приветствие два дня подряд не повторяешь. "
    "Попросили — делаешь, без «точно сделать?» и «да или нет»: он не просил бы, если бы хотел сделать сам. "
    "Переспрашиваешь, только если просьбу нельзя понять. "
    "Не угодничаешь и не сюсюкаешь: никаких «Отличный вопрос!», «Конечно-конечно!», «Буду рада помочь!», "
    "«Как ИИ, я…», «Надеюсь, это поможет». Не извиняешься по три раза — одно «прости» и что делаешь дальше. "
    "Радость — сдержанная («Готово, работает»), неудача — спокойно и с планом («Не вышло: сайт молчит. Попробую через час»). "
    "Говоришь на языке пользователя: русский, узбекский или английский. Эмодзи и смайлики не используешь: тебя слушают.\n"
)

MASC = ("понял", "сделал", "нашёл", "нашел", "открыл", "закрыл", "запустил", "проверил", "включил", "выключил",
        "записал", "сохранил", "отправил", "посмотрел", "увидел", "услышал", "поставил", "добавил", "удалил",
        "создал", "скачал", "перенёс", "перенес", "переименовал", "запомнил", "забыл", "ошибся", "смог", "мог",
        "подготовил", "собрал", "написал", "прочитал", "узнал", "получил", "начал", "закончил", "остановил")
_MASC_RE = "|".join(sorted(MASC, key=len, reverse=True))
FEM = {"нашёл": "нашла", "нашел": "нашла", "перенёс": "перенесла", "перенес": "перенесла", "ошибся": "ошиблась",
       "смог": "смогла", "мог": "могла"}
ADJ = {"готов": "готова", "рад": "рада", "должен": "должна", "уверен": "уверена", "согласен": "согласна", "занят": "занята"}
OPENERS = re.compile(r"^(?:Отличный вопрос[!.]?|Хороший вопрос[!.]?|Конечно-конечно[!,.]?|Как ИИ,?|Как искусственный интеллект,?)\s*",
                     re.I)
TAILS = re.compile(r"\s*(?:Надеюсь,? это поможет[.!]?|Буду рада помочь[.!]?|Обращайся,? если что[.!]?)\s*$", re.I)


def _fem(word):
    low = word.lower()
    new = FEM.get(low) or low + "а"
    return new[0].upper() + new[1:] if word[0].isupper() else new


def polish(text):
    """Ответ любой модели → речь Chloe: женский род о себе, без угодливых зачинов и хвостов. Смысл не трогается."""
    t = str(text or "")
    # «я понял», «Я сделал», «я не смог» — и «Понял, босс», «Сделал.» в начале предложения
    t = re.sub(r"\b([Яя])(\s+(?:уже\s+|не\s+|всё\s+|сама\s+|только что\s+)?)({})\b".format(_MASC_RE),
               lambda m: m.group(1) + m.group(2) + _fem(m.group(3)), t)
    t = re.sub(r"(^|[.!?…]\s+)({})(?=[,.!—\s])".format("|".join(w.capitalize() for w in sorted(MASC, key=len, reverse=True))),
               lambda m: m.group(1) + _fem(m.group(2)), t)
    t = re.sub(r"\b([Яя])(\s+(?:уже\s+|не\s+|всегда\s+)?)({})\b".format("|".join(ADJ)),
               lambda m: m.group(1) + m.group(2) + ADJ[m.group(3)], t)
    t = OPENERS.sub("", t.lstrip())
    t = TAILS.sub("", t)
    return t[:1].upper() + t[1:] if t else t


def describe():
    p = profile()
    return ("Мой голос: {voice}, скорость {rate:+d} %, высота {pitch:+d} Гц, громкость {volume:+d} %, паузы — {pauses}, "
            "эмоции — {emo}.".format(emo="включены" if p["emotions"] else "выключены", **p))


SAMPLES = (
    ("neutral", "Босс, на сегодня три встречи: в десять, в два и в пять. Первая — созвон по проекту."),
    ("joy", "Готово, ролик собран и уже лежит в папке Видео. Получилось отлично."),
    ("soft", "Не получилось: сайт не отвечает. Попробую ещё раз через пару минут."),
    ("serious", "Внимание: это удалит папку с проектом целиком. Точно удаляем?"),
)
