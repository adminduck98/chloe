"""Поиск по смыслу через локальный Ollama. Векторы живут только в памяти процесса."""
import hashlib
import math
import os
import threading
from collections import OrderedDict

_cache = OrderedDict()
_lock = threading.Lock()


def _embed(model, texts):
    import httpx

    with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as client:
        response = client.post("http://127.0.0.1:11434/api/embed", json={"model": model, "input": texts})
        response.raise_for_status()
        vectors = response.json()["embeddings"]
    if len(vectors) != len(texts):
        raise ValueError("Неполный ответ")
    result = []
    for v in vectors:
        length = math.hypot(*v)
        if not length or not math.isfinite(length):
            raise ValueError("Некорректный вектор")
        result.append(tuple(x / length for x in v))
    return result


def scores(query, docs):
    model = os.getenv("CHLOE_EMBED_MODEL", "").strip()
    if not model or not docs or not query.strip():
        return {}
    from .permissions import permissions
    if permissions.level("memory") != "allow":
        return {}
    try:
        import httpx
    except ImportError:
        return {}
    try:
        texts = {m["id"]: m["text"] for m, _ in docs}
        keys = {i: (model, hashlib.sha256(t.encode()).digest()) for i, t in texts.items()}
        with _lock:
            known = {i: _cache[k] for i, k in keys.items() if k in _cache}
        # Ограничиваем работу на один запрос. Остальные записи доступны лексическому поиску.
        missing = [i for i in reversed(texts) if i not in known][:64]
        q, *fresh = _embed(model, [query[:2000]] + [texts[i][:2000] for i in missing])
        with _lock:
            for i, vector in zip(missing, fresh):
                known[i] = _cache[keys[i]] = vector
            while len(_cache) > 2048:
                _cache.popitem(last=False)
        return {i: sum(a*b for a, b in zip(q, v)) for i, v in known.items() if len(q) == len(v)}
    except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError, OverflowError):
        return {}
