"""Локальная логистическая регрессия для выбора инструмента по теме запроса."""
import json
import math
import time

import numpy as np

DAY = 86400


def features(groups):
    pairs = [(topic, tool) for topic, (_, tools) in groups.items() for tool in tools]
    tools = sorted({tool for _, tool in pairs})
    return {pair: np.array([1.] + [float(pair[0] == topic) for topic in groups] +
                           [float(pair[1] == tool) for tool in tools] +
                           [float(pair == p) for p in pairs]) for pair in pairs}


def predict(x, weights):
    return 1 / (1 + np.exp(-np.clip(x @ weights, -30, 30)))


def fit(db, groups, force=False, now=None):
    now = time.time() if now is None else now
    last = db.execute("SELECT last_id FROM routing WHERE id=1").fetchone()
    rows = db.execute("""SELECT rowid,topic,tool,coalesce(rating, ok),rating,ts FROM tool_outcomes
                         WHERE ts BETWEEN ? AND ? ORDER BY ts DESC, rowid DESC LIMIT 2000""", (now-30*DAY, now)).fetchall()
    if len(rows) < 40:
        return "Для обучения нужно 40 наблюдений за месяц."
    if last and not force and rows[0][0]-last[0] < 20:
        return "Ещё мало новых наблюдений."
    f = features(groups)
    data = [(f[t, k], y, (3 if rating is not None else 1)*.5**((now-ts)/(7*DAY)), ts)
            for _, t, k, y, rating, ts in reversed(rows) if (t, k) in f]
    if len(data) < 40:
        return "Недостаточно подходящих наблюдений."
    x, y, importance, dates = map(np.array, zip(*data))
    # Одна сессия целиком попадает в одну часть выборки.
    split = int(np.searchsorted(dates, dates[len(data)*4//5]))
    if split < 25 or len(set(y[:split])) < 2:
        return "Нужны примеры разных исходов из нескольких запросов."
    train, val = x[:split], x[split:]
    w = np.zeros(x.shape[1])
    for _ in range(150):
        delta = (predict(train, w)-y[:split])*importance[:split]
        w -= .5*(train.T @ delta / importance[:split].sum() + .01*w)

    def error(scores):
        return float(np.average((scores-y[split:])**2, weights=importance[split:]))

    baseline = error(np.average(y[:split], weights=importance[:split]))
    old = read(db, groups, now)
    if old is not None:
        baseline = min(baseline, error(predict(val, old)))
    score = error(predict(val, w))
    if not math.isfinite(score) or score >= baseline:
        return "Новая версия не улучшила прогноз на контрольной выборке."
    db.execute("INSERT OR REPLACE INTO routing VALUES(1,?,?,?,?,?,?)",
               (rows[0][0], now, json.dumps(list(f)), json.dumps(w.tolist()), len(data), score))
    return f"Обновила модель выбора инструментов. Наблюдений {len(data)}, ошибка {score:.4f}."


def read(db, groups, now):
    row = db.execute("SELECT schema_id, weights FROM routing WHERE id=1 AND trained>=?", (now-30*DAY,)).fetchone()
    if row:
        f = features(groups)
        if row[0] == json.dumps(list(f)):
            try:
                w = np.asarray(json.loads(row[1]), dtype=float)
                if w.shape == next(iter(f.values())).shape and np.isfinite(w).all():
                    return w
            except (TypeError, ValueError):
                pass
    return None
