"""Долгая память: что Chloe знает о пользователе. Каждое воспоминание можно посмотреть, исправить и удалить."""
import json
import math
import re
import threading
import time
from collections import Counter

from .brain import brain
from .config import MEMORY_FILE


def norm(text):
    """Текст без регистра, «ё» и знаков препинания — чтобы «Сестру зовут Мадина.» и «сестру зовут мадина» совпали."""
    return re.sub(r"[^\w]+", " ", str(text).lower().replace("ё", "е")).strip()


# Локальный словарь для частых запросов, без передачи памяти внешнему сервису.
GROUPS = (
    ("папк", "каталог", "folder", "directory"),
    ("файл", "file"), ("отчет", "report"), ("бюджет", "budget"),
    ("расход", "трат", "затрат", "expense"), ("доход", "income"),
    ("автомобил", "машин", "car"), ("телефон", "смартфон", "phone"),
    ("созда", "созд", "create"), ("провер", "check"), ("проект", "project"),
)
SHORT = {"ai", "ии", "api", "git", "pdf", "sql", "csv", "бот", "код", "дом", "имя", "car"}
IGNORE = {"какой", "какие", "когда", "меня", "моя", "моего", "тебя", "этого", "здесь",
          "есть", "надо", "чтобы", "можно", "этот", "было", "мне", "про", "для", "what", "with"}


def terms(text):
    from .experience import STOP

    result = set()
    for word in norm(text).split():
        if word in STOP or word in IGNORE or (len(word) < 4 and word not in SHORT):
            continue
        for group in GROUPS:
            if any(word.startswith(root) for root in group if len(root) >= 4) or word in group:
                result.add(group[0])
                break
        else:
            result.add(word[:5] if re.search("[а-я]", word) else word)
    return result


class Memory:
    """Что Chloe знает о пользователе. Каждое воспоминание можно посмотреть, исправить и удалить."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        try:
            self.items = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.items = []
        if any("id" not in m for m in self.items):   # старый файл без номеров
            for i, m in enumerate(self.items, 1):
                m["id"] = i
            self._save()

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def similar(self, text):
        """Уже записанное воспоминание о том же самом (или None).
        Почти те же значимые слова — значит, это тот же факт, может быть, в новой редакции."""
        from .experience import stems

        new, new_n = stems(text), norm(text)
        best, score = None, 0.0
        for m in self.items:
            if norm(m["text"]) == new_n:
                return m
            old = stems(m["text"])
            if len(new) >= 2 and len(old) >= 2:
                s = len(new & old) / len(new | old)
                if s > score:
                    best, score = m, s
        return best if score >= 0.75 else None

    def remember(self, text, zone):
        """Запомнить без дублей: тот же факт не пишется второй раз, новая редакция заменяет старую.
        Возвращает (запись, что произошло: "new" | "same" | "updated", старый текст)."""
        old = self.similar(text)
        if old is None:
            return self.add(text, zone), "new", None
        if norm(old["text"]) == norm(text):
            return old, "same", None
        before = self.edit(old["id"], text)
        return old, "updated", before

    def relevant(self, query, skip_ids=(), limit=5):
        """Давние воспоминания (не попавшие в подсказку), в которых есть слова просьбы: «как зовут мою сестру?»
        найдёт «сестру зовут Мадина», даже если это записано год назад и сотни фактов назад."""
        want = terms(query)
        if not query.strip() or limit <= 0:
            return []
        skip = set(skip_ids)
        with self.lock:
            docs = [(m.copy(), terms(m["text"])) for m in self.items if m["id"] not in skip]
        from .local_memory import scores

        semantic = scores(query, docs)
        counts = Counter(w for _, words in docs for w in words & want)
        weights = {w: 1 + math.log((len(docs) + 1) / (n + 1)) for w, n in counts.items()}
        scored = []
        for m, words in docs:
            hit = words & want
            similarity = semantic.get(m["id"], 0)
            if hit or similarity >= 0.62:
                score = sum(weights[w] for w in sorted(hit)) / (1 + 0.03 * len(words - want))
                score += 4 * max(0, similarity - 0.45)
                scored.append((score, m.get("important", False), m["id"], m))
        scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        return [m for *_, m in scored[:limit]]

    def in_prompt(self):
        """Какие воспоминания уже стоят в подсказке (последние 80 и важные)."""
        recent = self.items[-80:]
        older_important = [m for m in self.items[:-80] if m.get("important")]
        return older_important + recent

    def add(self, text, zone):
        with self.lock:
            item = {"id": max((m["id"] for m in self.items), default=0) + 1, "text": text, "zone": zone,
                    "time": time.strftime("%Y-%m-%d %H:%M")}
            self.items.append(item)
            self._save()
        return item

    def get(self, mid):
        return next((m for m in self.items if m["id"] == mid), None)

    def edit(self, mid, text):
        """Возвращает старый текст или None, если такого воспоминания нет."""
        with self.lock:
            m = self.get(mid)
            if m is None:
                return None
            old, m["text"], m["edited"] = m["text"], text, time.strftime("%Y-%m-%d %H:%M")
            self._save()
        return old

    def delete(self, mid):
        with self.lock:
            m = self.get(mid)
            if m is not None:
                self.items.remove(m)
                self._save()
        return m

    def set_zone(self, mid, zone):
        """Тема воспоминания (раскладывает сон, см. topics.py)."""
        with self.lock:
            m = self.get(mid)
            if m is not None:
                m["zone"] = zone
                self._save()

    def mark(self, mid, important):
        """Важное (часто пригождается) — всегда в подсказке; помечает сон."""
        with self.lock:
            m = self.get(mid)
            if m is not None:
                if important:
                    m["important"] = True
                else:
                    m.pop("important", None)
                self._save()

    def prompt(self):
        if not self.items:
            return "Пока ничего не запомнено."
        # важное не выпадает, даже если давно; остальное давнее вспоминается по словам просьбы (relevant)
        return "\n".join("- [{}] {}{}{}".format(m["id"], m["text"], " (важное)" if m.get("important") else "", when(m))
                         for m in self.in_prompt())


def when(m):
    """« (записано 09.11)» — память верна на дату записи; изменчивое старше суток мозг проверяет (см. prompt.py)."""
    t = str(m.get("time") or "")
    return " (записано {}.{})".format(t[8:10], t[5:7]) if len(t) >= 10 else ""


memory = Memory(MEMORY_FILE)


def forget_memory(mid):
    """Удаляет воспоминание из памяти и его нейрон из мозга."""
    m = memory.delete(mid)
    if m:
        brain.js("chloeForget", m["text"])
        brain.expect_reload()   # окно сохранит мозг без нейрона и перезагрузится — следующие события подождут
    return m


def rewrite_memory(mid, text):
    old = memory.edit(mid, text)
    if old is not None:
        brain.js("chloeRewrite", old, text)
    return old
