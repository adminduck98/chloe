"""Отдельный OAuth для отправки ролика. Повторная отправка после обрыва не выполняется."""
import mimetypes
import os
import re
import threading
from urllib.parse import urlsplit

import requests

from . import google_calendar as gc
from .config import KEYS_DIR

TOKEN = KEYS_DIR / "youtube_upload_token.json"
SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
ENDPOINT = "https://www.googleapis.com/upload/youtube/v3/videos"
VISIBILITY = {"private": "закрытый", "unlisted": "по ссылке", "public": "общедоступный"}
_lock = threading.Lock()


def connected():
    return gc.connected(TOKEN)


def _identity(headers):
    response = requests.get("https://www.googleapis.com/youtube/v3/channels", params={"mine": "true", "part": "snippet"},
                            headers=headers, timeout=15, allow_redirects=False)
    channels = response.json().get("items", []) if response.status_code == 200 else []
    if len(channels) != 1:
        return None
    return channels[0]["snippet"]["title"]


def _send(file, size, metadata, auth, mime):
    start = requests.post(ENDPOINT, params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
                          json=metadata, headers={**auth, "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime},
                          timeout=30, allow_redirects=False)
    url = start.headers.get("Location", "")
    dest = urlsplit(url)
    if start.status_code != 200 or dest.scheme != "https" or dest.netloc not in ("www.googleapis.com", "youtube.googleapis.com"):
        return "Не могу начать загрузку. Проверьте доступ к каналу и квоту YouTube."
    response = requests.put(url, data=file, headers={**auth, "Content-Type": mime, "Content-Length": str(size)},
                            timeout=(15, 300), allow_redirects=False)
    if response.status_code not in (200, 201):
        return "Не могу подтвердить загрузку. Проверьте YouTube Studio перед повтором."
    video = response.json()
    vid = video.get("id", "")
    actual = video.get("status", {}).get("privacyStatus")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid) or actual not in VISIBILITY:
        return "Не могу подтвердить результат. Проверьте YouTube Studio перед повтором."
    link = "https://studio.youtube.com/video/" + vid + "/edit"
    if actual != metadata["status"]["privacyStatus"]:
        return f"Не могу подтвердить запрошенную видимость. Видео принято, доступ {VISIBILITY[actual]}. {link}"
    return f"YouTube принял ролик, доступ {VISIBILITY[actual]}. Проверьте обработку в Studio: {link}"


def upload(path, args):
    from .permissions import permissions
    from .voice import confirm

    if not connected():
        return "Не могу отправить видео. Сначала подключите загрузку YouTube отдельно."
    if not path:
        return "Не могу найти видео. Укажите путь к файлу."
    title = str(args.get("title") or path.stem).strip()
    desc = str(args.get("description") or "").strip()
    visibility = args.get("privacy", "private")
    if visibility not in VISIBILITY or not 1 <= len(title) <= 100 or len(desc.encode()) > 5000 or any(c in title + desc for c in "<>"):
        return "Не могу загрузить: проверьте название, описание и видимость."
    if not _lock.acquire(blocking=False):
        return "Не могу начать вторую загрузку одновременно."
    try:
        access = permissions.check("read_text_file", {"path": str(path)})
        if access and (access[0] != "ask" or not confirm(access[1], force=True)):
            return "Отказано в чтении файла."
        auth = {"Authorization": "Bearer " + gc.access_token(TOKEN, "загрузка YouTube")}
        channel = _identity(auth)
        if not channel:
            return "Не могу подтвердить канал назначения."
        before = path.stat()
        if not before.st_size:
            return "Не могу загрузить пустой файл."
        if not confirm(f"Отправить файл {path} на канал «{channel}»? Название «{title}». Доступ {VISIBILITY[visibility]}. "
                       f"Описание: {desc or 'без описания'}.", force=True):
            return "Пользователь отклонил загрузку."
        verdict = permissions.check("youtube", args)
        read = permissions.check("read_text_file", {"path": str(path)})
        if (verdict and verdict[0] == "block") or (read and (read[0] == "block" or not access)):
            return "Отказано: изменились права."
        with path.open("rb") as file:
            after = os.fstat(file.fileno())
            if not os.path.samestat(before, after) or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                return "Не могу отправить: файл изменился после подтверждения."
            metadata = {"snippet": {"title": title, "description": desc}, "status": {"privacyStatus": visibility}}
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            from .verification import current

            attempt = current.get()
            if attempt:
                attempt.sent_video = True
            return _send(file, before.st_size, metadata, auth, mime)
    except (gc.NotConnected, requests.RequestException, ValueError, OSError, TypeError, KeyError, AttributeError):
        return "Не могу подтвердить загрузку. Проверьте подключение и YouTube Studio перед повтором."
    finally:
        _lock.release()
