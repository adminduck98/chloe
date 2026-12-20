"""Прямая отправка одного MP4 после согласия на конкретный пост."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import requests

from .permissions import permissions
from .social import SocialError

GRAPH = "https://graph.facebook.com/v27.0/"
TT = "https://open.tiktokapis.com/v2/post/publish/"
NETWORKS = ("instagram", "tiktok")
LIMIT = 64_000_000


def request(method, url, token=None, **kwargs):
    headers = kwargs.pop("headers", {})
    if token:
        headers["Authorization"] = "Bearer " + token
    r = requests.request(method, url, headers=headers, allow_redirects=False, timeout=(10, 100), **kwargs)
    if r.status_code not in ((201,) if method == "PUT" else (200, 201)):
        raise SocialError(f"Сервис вернул HTTP {r.status_code}. Проверьте доступ и состояние публикации.")
    if method == "PUT":
        return
    obj = r.json()
    if url.startswith(TT):
        if obj.get("error", {}).get("code") != "ok":
            raise SocialError("TikTok отклонил запрос. Проверьте права и параметры ролика.")
        return obj["data"]
    return obj


def identity(net, privacy):
    if net == "instagram":
        uid = os.getenv("CHLOE_IG_USER_ID", "")
        token = os.getenv("CHLOE_IG_TOKEN")
        if not token or not re.fullmatch("[0-9]+", uid):
            raise SocialError("Настройте CHLOE_IG_USER_ID и CHLOE_IG_TOKEN.")
        info = request("GET", GRAPH+uid, token, params={"fields":"id,username"})
        if info["id"] != uid or not info["username"]:
            raise SocialError("Аккаунт Instagram не подтверждён.")
        return token, uid, info["username"]
    token = os.getenv("CHLOE_TIKTOK_TOKEN")
    if not token:
        raise SocialError("Настройте CHLOE_TIKTOK_TOKEN.")
    info = request("POST", TT+"creator_info/query/", token, json={})
    opts = info["privacy_level_options"]
    if not privacy or privacy not in opts:
        raise SocialError("Явно выберите видимость TikTok из списка " + ", ".join(opts))
    if not info["creator_username"]:
        raise SocialError("Аккаунт TikTok не подтверждён.")
    return token, info["creator_username"], info["creator_username"]


def video(post):
    if post["network"] not in NETWORKS or len(post["media"]) != 1:
        raise SocialError("Нужен один MP4 для Instagram или TikTok.")
    path = Path(post["media"][0]).expanduser().resolve()
    if (path.suffix.lower() != ".mp4" or not path.is_file() or permissions.check("social", {}) or
            permissions.check("read_text_file", {"path": str(path)})):
        raise SocialError("Нужен MP4 и разрешения на соцсети и чтение файла.")
    with path.open("rb") as f:
        data = f.read(LIMIT+1)
    if not data or len(data)>LIMIT or data[4:8] != b"ftyp":
        raise SocialError("Ожидается MP4 до 64 МБ.")
    return path, data, hashlib.sha256(data).hexdigest()


def instagram(token, uid, caption, data):
    cid = request("POST", GRAPH+uid+"/media", token,
                  data=dict(media_type="REELS", upload_type="resumable", caption=caption))["id"]
    if not re.fullmatch("[0-9]+", cid):
        raise SocialError("Некорректный номер контейнера.")
    request("POST", "https://rupload.facebook.com/ig-api-upload/v27.0/"+cid, data=data,
            headers={"Authorization":"OAuth "+token, "offset":"0", "file_size":str(len(data)),
                     "Content-Type":"application/octet-stream"})
    for i in range(5):
        if i:
            time.sleep(60)
        status = request("GET", GRAPH+cid, token, params={"fields":"status_code"})["status_code"]
        if status == "FINISHED":
            if permissions.check("social", {}):
                raise SocialError("Публикация остановлена из-за изменения прав.")
            result = request("POST", GRAPH+uid+"/media_publish", token, data={"creation_id":cid})
            if result.get("id"):
                return result["id"]
            break
        if status != "IN_PROGRESS":
            break
    raise SocialError("Нет подтверждения публикации Instagram. Проверьте аккаунт.")


def tiktok(token, options, caption, data):
    size = len(data)
    post_info = dict(title=caption, privacy_level=options["privacy"], disable_duet=True,
                     disable_stitch=True, disable_comment=True, brand_content_toggle=False,
                     brand_organic_toggle=False, is_aigc=options["ai"])
    init = request("POST", TT+"video/init/", token, json=dict(post_info=post_info,
                   source_info=dict(source="FILE_UPLOAD", video_size=size, chunk_size=size, total_chunk_count=1)))
    url = init["upload_url"]
    parts = urlsplit(url)
    if parts.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9.-]+\.(tiktokapis|tiktok)\.com", parts.netloc):
        raise SocialError("Неизвестный адрес загрузки TikTok.")
    request("PUT", url, data=data, headers={"Content-Type":"video/mp4", "Content-Range":f"bytes 0-{size-1}/{size}"})
    for i in range(8):
        if i:
            time.sleep(10)
        result = request("POST", TT+"status/fetch/", token, json={"publish_id":init["publish_id"]})
        if result["status"] == "PUBLISH_COMPLETE":
            return init["publish_id"]
        if result["status"] == "FAILED":
            break
    raise SocialError("Нет подтверждения TikTok. Проверьте статус " + str(init["publish_id"])[:100])


def approve(store, post, args, confirm):
    if post["status"] not in ("draft", "exported"):
        raise SocialError("Для отправки выберите новый черновик.")
    net, pid = post["network"], post["id"]
    try:
        path, data, digest = video(post)
        privacy = args.get("privacy") if net == "tiktok" else "Instagram Reels"
        _, account, username = identity(net, privacy)
        ai = args.get("ai_generated")
        if net == "tiktok" and type(ai) is not bool:
            raise SocialError("Укажите, создано ли видео искусственным интеллектом.")
        extra = (" Только нерекламный контент. Комментарии, дуэты и сшивание отключены. "
                 "Маркировка ИИ " + ("включена" if ai else "выключена") +
                 ". Подтвердите согласие с правилами использования музыки TikTok.") if net == "tiktok" else ""
        due = post["due"] or time.time()
        when = datetime.datetime.fromtimestamp(due).astimezone().isoformat(timespec="minutes")
        if not confirm(f"Опубликовать {path} в {net} @{username}, {privacy}, {when}? Подпись «{post['text']}».{extra}", force=True):
            return "Публикация отменена."
        options = json.dumps(dict(account=account, username=username, digest=digest, privacy=privacy, ai=ai))
        with store.lock, store.db:
            cur = store.db.execute("""UPDATE soc_posts SET status='approved', due=?, result=?, updated=?
                WHERE id=? AND updated=? AND status=?""", (due, options, time.time(), pid, post["updated"], post["status"]))
            if not cur.rowcount:
                raise SocialError("Пост изменился. Подтвердите его заново.")
        return "Пост одобрен для автоматической отправки. Статус проверяйте через social show."
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SocialError("Не удалось проверить файл или аккаунт. Проверьте настройки.") from None


def dispatch(store, post):
    pid, net = post["id"], post["network"]
    with store.lock, store.db:
        cur = store.db.execute("""UPDATE soc_posts SET status='sending', updated=?
              WHERE id=? AND status='approved' AND updated=? AND due<=?""",
                               (time.time(), pid, post["updated"], time.time()))
        if not cur.rowcount:
            return "Отправка уже начата или пост изменился."
    try:
        options = json.loads(post["result"])
        _, data, digest = video(post)
        if digest != options["digest"]:
            raise SocialError("После одобрения файл изменился.")
        token, uid, name = identity(net, options["privacy"])
        if (uid, name) != (options["account"], options["username"]) or permissions.check("social", {}):
            raise SocialError("Сменился аккаунт или права.")
        if net == "instagram":
            result = instagram(token, uid, post["text"], data)
        else:
            result = tiktok(token, options, post["text"], data)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, SocialError) else "Проверьте статус вручную перед повтором."
        store.set_status(pid, "failed", reason)
        return f"Пост №{pid}. Нет подтверждения. {reason}"
    store.set_status(pid, "published", str(result))
    return f"Публикация №{pid} подтверждена сервисом {net}."


def main():
    """Очередь публикаций из консоли, без вызова языковой модели."""
    import argparse
    from .social import social

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["instagram", "tiktok", "worker", "list", "cancel"])
    parser.add_argument("file", nargs="?")
    parser.add_argument("--caption", default="")
    parser.add_argument("--when", help="локальное время в формате ГГГГ-ММ-ДДTчч:мм")
    parser.add_argument("--privacy")
    parser.add_argument("--ai", choices=["yes", "no"])
    args = parser.parse_args()
    if permissions.check("social", {}):
        parser.error("Нет разрешения на соцсети.")
    if args.action == "worker":
        while True:
            for item in social.due_now():
                if item["network"] in NETWORKS and item["status"] == "approved":
                    print(dispatch(social, item), flush=True)
            time.sleep(20)
    if args.action == "list":
        for item in social.posts(True):
            if item["network"] in NETWORKS:
                print(item["id"], item["network"], item["status"], item["result"] if item["status"] == "failed" else "")
        return
    if args.action == "cancel":
        with social.lock, social.db:
            count = social.db.execute("""UPDATE soc_posts SET status='cancelled', updated=? WHERE id=?
                 AND network IN ('instagram','tiktok') AND status IN ('draft','approved')""", (time.time(), args.file)).rowcount
        print("Снято с отправки." if count else "Пост не найден или уже отправляется.")
        return
    if not args.file:
        parser.error("Укажите путь к ролику.")
    try:
        due = datetime.datetime.fromisoformat(args.when).timestamp() if args.when else None
        post = social.add(args.action, args.caption, media=[str(Path(args.file).resolve())])
        options = dict(privacy=args.privacy, ai_generated=None if not args.ai else args.ai == "yes")
        def consent(text, force):
            return input(text + "\nДля подтверждения введите ОПУБЛИКОВАТЬ: ").strip() == "ОПУБЛИКОВАТЬ"
        print("Пост №", post["id"])
        print(approve(social, dict(post, due=due), options, consent))
        post = social.get(post["id"])
        if post["status"] == "approved":
            if post["due"] <= time.time():
                print(dispatch(social, post))
            else:
                print("Оставьте запущенным python -m chloe.posting worker")
    except (SocialError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
