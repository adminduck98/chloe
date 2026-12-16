"""Отчёт владельцу за неделю (или месяц): деньги и работа (опрос владельца, 16.11.2026: «отчёт нужен полностью»).

Деньги — из учёта Chloe: мышление в долларах по прайсу. Работа — из журнала: сколько просьб, что делала чаще всего,
что не вышло. Точные суммы — в кабинетах DeepSeek, Anthropic и Alibaba Cloud.
"""
import collections
import time

from . import usage


def money(days=7, now=None):
    now = now or time.time()
    first = time.strftime("%Y-%m-%d", time.localtime(now - days * 86400))
    brain = collections.Counter()
    for day, models in usage.load().items():
        if day > first:
            for model, m in models.items():
                brain[model] += m.get("usd", 0.0)
    return {"brain": dict(brain), "brain_usd": sum(brain.values()), "total": sum(brain.values())}


def work(days=7, now=None):
    from .journal import journal

    now = now or time.time()
    rows = journal.db.execute("SELECT kind, skill, title, ok FROM events WHERE ts > ?", (now - days * 86400,)).fetchall()
    heard = sum(1 for k, *_ in rows if k == "heard")
    tools = collections.Counter(s for k, s, _, _ in rows if k == "tool")
    failed = collections.Counter(s for k, s, _, ok in rows if k == "tool" and not ok)
    return {"requests": heard, "top": tools.most_common(5), "failed": failed.most_common(3)}


def text(days=7, now=None):
    m, w = money(days, now), work(days, now)
    period = "неделю" if days == 7 else "{} дн.".format(days)
    brain = ", ".join("{} ${:.2f}".format(k.split("+")[0], v) for k, v in sorted(m["brain"].items(), key=lambda kv: -kv[1])
                      if v >= 0.005) or "почти ничего"
    lines = ["Отчёт за {}.".format(period),
             "Деньги: мышление около ${:.2f} ({}).".format(m["total"], brain),
             "Работа: просьб {}. Чаще всего: {}.".format(
                 w["requests"], ", ".join("{} ({})".format(s, n) for s, n in w["top"]) or "ничего")]
    if w["failed"]:
        lines.append("Не вышло: " + ", ".join("{} ({})".format(s, n) for s, n in w["failed"]) + ".")
    lines.append("Оценка по прайсу; точные суммы — в кабинетах DeepSeek, Anthropic и Alibaba Cloud. Бюджет — $100 в месяц.")
    return "\n".join(lines)


def tool_owner_report(a):
    days = 30 if a.get("period") == "month" else 7
    return text(days)
