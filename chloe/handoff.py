"""Временная передача одобренного поста на авторизованный мобильный клиент."""
import mimetypes
from pathlib import Path
import secrets
import threading
import time

from .permissions import permissions
from .social import NETWORKS, SocialError, check_media, social

_lock = threading.Lock()
_ticket = None
MAX_BYTES = 64 * 1024 * 1024


def prepare(post, confirm):
    global _ticket
    if post["network"] not in ("instagram", "tiktok") or post["status"] in ("published", "cancelled"):
        raise SocialError("выберите открытый пост Instagram или TikTok")
    files = [Path(f).resolve() for f in check_media(post["media"])]
    if not files or len(files) > 10:
        raise SocialError("нужно от 1 до 10 файлов")
    if any(permissions.check("read_text_file", {"path": str(f)}) for f in files):
        raise SocialError("нет доступа к файлам")
    sizes = [f.stat().st_size for f in files]
    if min(sizes) <= 0 or sum(sizes) > MAX_BYTES:
        raise SocialError("нужны непустые файлы общим размером до 64 МиБ")
    # Снимок делается до подтверждения. По HTTP пути произвольных файлов не принимаются.
    payload = []
    remaining = MAX_BYTES
    for path in files:
        with path.open("rb") as stream:
            data = stream.read(remaining+1)
        if not data or len(data) > remaining:
            raise SocialError("изменился размер файла")
        remaining -= len(data)
        payload.append((path, data, mimetypes.guess_type(path.name)[0] or "application/octet-stream"))
    question = ("Открыть всем подключённым телефонам на 10 минут пост для " + NETWORKS[post["network"]] +
                "?\n" + post["text"] + "\n" + "\n".join(map(str, files)))
    if not confirm(question, force=True):
        return "Передача отменена."
    with _lock:
        _ticket = (time.monotonic()+600, secrets.token_urlsafe(16), post, payload)
    return "Пост доступен в мобильной Chloe 10 минут. Нажмите «Получить пост», затем «Поделиться»."


def fetch(token=None, index=None):
    global _ticket
    with _lock:
        if not _ticket:
            return None
        expires, key, post, payload = _ticket
        if (time.monotonic() >= expires or social.get(post["id"]) != post or
                permissions.check("social", {}) or any(permissions.check("read_text_file", {"path": str(f)})
                                                       for f, _, _ in payload)):
            _ticket = None
            return None
        if token is None:
            return dict(key=key, text=post["text"], network=NETWORKS[post["network"]],
                        files=[f.name for f, _, _ in payload])
        if secrets.compare_digest(token, key) and 0 <= index < len(payload):
            return payload[index][1:]
