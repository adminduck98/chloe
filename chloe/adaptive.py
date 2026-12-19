"""Локальная обратная связь. Храним только тип задачи, имена инструментов и исходы."""
import contextlib
import contextvars
import re
import sqlite3
import threading
import time

from .config import JOURNAL_FILE
from .settings import settings

# Категории и названия заданы программой. Содержимое ответа и пользовательский текст
# не могут стать инструкцией для будущего запроса.
GROUPS = {
    "файлы": (r"файл|папк|каталог|документ|file|folder", ("read_text_file", "list_folder", "search_files")),
    "новости": (r"новост|сводк|событи", ("news", "world", "web_search", "read_web_page")),
    "память": (r"что мы решили|вспомни|помнишь", ("conversation_log", "ask_knowledge", "project_overview")),
    "сведения": (r"найди|сведени|источник|поищи|интернет|сайт|стать|новост", ("web_search", "read_web_page", "ask_knowledge")),
    "проекты": (r"проект|репозитор|задач", ("project_overview", "projects", "list_folder")),
}
ALIASES = {
    "read_text_file": ("path", ("file", "filename", "file_path")),
    "list_folder": ("path", ("folder", "directory")),
    "read_web_page": ("url", ("link", "address")),
    "web_search": ("query", ("q", "search_query")),
    "search_files": ("query", ("filename", "name")),
}
_session = contextvars.ContextVar("chloe_outcomes", default=None)
DAY = 86400


def enabled():
    from .permissions import permissions

    return not settings.get("safe_mode") and settings.get("adaptive", True) and permissions.level("memory") == "allow"


def normalize_args(tool, args):
    """Только однозначное переименование полей чтения, до проверки прав."""
    if tool not in ALIASES or not isinstance(args, dict):
        return args
    key, aliases = ALIASES[tool]
    found = [k for k in aliases if k in args]
    if key in args or len(found) != 1 or not isinstance(args[found[0]], str) or not args[found[0]].strip():
        return args
    result = args.copy()
    result[key] = result.pop(found[0])
    return result


class Outcomes:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.last = None
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=2)
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS tool_outcomes (
                ts REAL, topic TEXT, tool TEXT, ok INTEGER, recovered_from TEXT)""")
            if "rating" not in {row[1] for row in self.db.execute("PRAGMA table_info(tool_outcomes)")}:
                self.db.execute("ALTER TABLE tool_outcomes ADD COLUMN rating INTEGER")
            self.db.execute("""CREATE TABLE IF NOT EXISTS routing (
                id INTEGER PRIMARY KEY, last_id INTEGER, trained REAL, schema_id TEXT,
                weights TEXT, n INTEGER, score REAL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS repair_events (
                ts REAL, tool TEXT, error TEXT, launched INTEGER)""")

    def record(self, topic, events, now=None):
        now = time.time() if now is None else now
        if topic not in GROUPS:
            return
        last = {}
        for tool, ok in events:
            if tool in GROUPS[topic][1]:
                last.pop(tool, None)  # порядок последних вызовов, в том числе A → B → A
                last[tool] = ok
        with self.lock, self.db:
            self.db.execute("DELETE FROM tool_outcomes WHERE ts < ?", (now - 30*DAY,))
            failed = None
            for tool, ok in last.items():
                cur = self.db.execute("INSERT INTO tool_outcomes (ts,topic,tool,ok,recovered_from) VALUES (?,?,?,?,?)",
                                (now, topic, tool, int(ok), failed if ok else None))
                failed = None if ok else tool
                self.last = (cur.lastrowid, now)

    def train(self, force=False, now=None):
        from .routing import fit

        with self.lock, self.db:
            return fit(self.db, GROUPS, force, now)

    def recommend(self, topic):
        from .routing import read, predict, features

        rows = self.ranking(topic)
        with self.lock:
            w = read(self.db, GROUPS, time.time())
        if w is None:
            return rows
        f = features(GROUPS)
        return sorted(((tool, (score+float(predict(f[topic, tool], w)))/2, count)
                       for tool, score, count in rows), key=lambda r: -r[1])

    def rate(self, positive, now=None):
        now = time.time() if now is None else now
        with self.lock, self.db:
            if not self.last or not 0 <= now - self.last[1] <= 300:
                return False
            row, ts = self.last
            self.last = None
            return bool(self.db.execute("UPDATE tool_outcomes SET rating=? WHERE rowid=? AND ts=? AND rating IS NULL",
                                        (int(positive), row, ts)).rowcount)

    def ranking(self, topic, now=None):
        now = time.time() if now is None else now
        with self.lock:
            rows = self.db.execute("""SELECT ts,tool,ok,recovered_from,rating FROM tool_outcomes
                WHERE topic=? AND ts>=? ORDER BY rowid DESC LIMIT 200""", (topic, now - 30*DAY)).fetchall()
        scores = {}
        for ts, tool, ok, previous, rating in rows:
            if tool not in GROUPS[topic][1]:
                continue
            weight = 0.5 ** (max(0, now-ts) / (7*DAY))
            if rating is not None:
                ok, weight = rating, weight * 3
            row = scores.setdefault(tool, [0., 0., 0])
            row[0] += weight * ok
            row[1] += weight
            row[2] += int(bool(previous) and ok)
        return sorted(((tool, (1+wins)/(2+total), recovered) for tool, (wins, total, recovered) in scores.items()
                       if total >= 1.9), key=lambda x: -x[1])

    def claim(self, tool, error, now=None):
        """Три одинаковых сбоя за сутки. До одного разбора в сутки, тот же дефект — через неделю."""
        now = time.time() if now is None else now
        with self.lock, self.db:
            self.db.execute("DELETE FROM repair_events WHERE ts < ?", (now - 7*DAY,))
            self.db.execute("INSERT INTO repair_events VALUES (?,?,?,0)", (now, tool, error))
            n = self.db.execute("SELECT count(*) FROM repair_events WHERE tool=? AND error=? AND ts>=?",
                                (tool, error, now-DAY)).fetchone()[0]
            recent = self.db.execute("""SELECT 1 FROM repair_events WHERE launched=1 AND
                (ts>? OR (tool=? AND error=?)) LIMIT 1""", (now-DAY, tool, error)).fetchone()
            if n < 3 or recent:
                return 0
            self.db.execute("UPDATE repair_events SET launched=1 WHERE rowid=last_insert_rowid()")
            return n

    def reset(self):
        with self.lock, self.db:
            self.last = None
            self.db.execute("DELETE FROM tool_outcomes")
            self.db.execute("DELETE FROM repair_events")
            self.db.execute("DELETE FROM routing")


store = Outcomes(JOURNAL_FILE)


def observe(name, ok):
    session = _session.get()
    if session and name in GROUPS[session[0]][1]:
        session[1].append((name, ok))


@contextlib.contextmanager
def session(text):
    topic = next((k for k, (pattern, _) in GROUPS.items() if re.search(pattern, text, re.I)), None)
    with store.lock:
        store.last = None
    events = []
    token = _session.set((topic, events) if topic and enabled() else None)
    try:
        yield
        from .signals import interrupt

        if events and not interrupt.is_set() and enabled():
            try:
                store.record(topic, events)
                store.train()
            except sqlite3.Error:
                pass  # сбой статистики не должен повторно запускать задачу
    finally:
        _session.reset(token)


def hint():
    active = _session.get()
    if not active or not enabled():
        return ""
    from .permissions import permissions

    try:
        rows = store.recommend(active[0])
    except sqlite3.Error:
        return ""
    for tool, score, _ in rows:
        if score >= 0.68 and permissions.check(tool, {}) is None:
            return f"[В похожих запросах часто срабатывал {tool}. Используй только если уместно и разрешено. Проверь итог.] "
    return ""


def feedback(command):
    ratings = {"это помогло": True, "это не помогло": False}
    if command not in ratings or not enabled():
        return None
    try:
        if store.rate(ratings[command]):
            return "Учла оценку последнего инструмента."
    except sqlite3.Error:
        return "Не удалось сохранить оценку."
    return None


def stats():
    lines = []
    with store.lock:
        model = store.db.execute("SELECT n,score FROM routing WHERE trained>=?", (time.time()-30*DAY,)).fetchone()
    if model:
        lines.append(f"Модель выбора инструментов обучена на {model[0]} наблюдениях. Ошибка {model[1]:.4f}.")
    for topic in GROUPS:
        for tool, score, recovered in store.ranking(topic):
            lines.append(f"{topic} · {tool}: оценка успешности {score:.0%}, успехов после ошибки другого инструмента {recovered}")
    return "\n".join(lines) or "Пока мало наблюдений для оценки."
