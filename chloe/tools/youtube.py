"""Инструмент youtube: статистика канала (только чтение) и открыть загрузку в Studio."""
import threading
import webbrowser

from .. import youtube_api as yt

_signing = threading.Event()


def _connect():
    from ..voice import voice

    try:
        yt.sign_in()
        voice.say("YouTube подключён: вижу статистику канала, менять ничего не могу.")
    except Exception as e:
        voice.say("YouTube не подключён: {}.".format(str(e).rstrip(".")))
    finally:
        _signing.clear()


def _status():
    if yt.connected():
        return "YouTube подключён (только чтение: статистика и список роликов)."
    if not yt.client():
        return ("YouTube не подключён: нет файла ~/.config/chloe/google_client.json. Пользователю нужно создать OAuth client "
                "(тип Desktop app) в Google Cloud Console, сохранить файл туда и включить YouTube Data API v3 и "
                "YouTube Analytics API.")
    return ("YouTube не подключён. Клиент Google есть (тот же, что у календаря). Перед входом в Google Cloud Console у этого "
            "проекта нужно включить «YouTube Data API v3» и «YouTube Analytics API» (APIs & Services → Library); "
            "дальше — action=connect.")


def _upload(a):
    webbrowser.open(yt.STUDIO_UPLOAD)
    return ("Открыла загрузку в YouTube Studio. Видео перетаскивает и публикует пользователь сам — ролики, загруженные "
            "через непроверенное приложение, YouTube навсегда оставляет закрытыми.")


def tool_youtube(a):
    action = a.get("action") or "stats"
    if action == "status":
        return _status()
    if action == "connect":
        if yt.connected():
            return "YouTube уже подключён."
        if not yt.client():
            return _status()
        if _signing.is_set():
            return "Страница входа Google уже открыта — жду, пока пользователь войдёт."
        _signing.set()
        threading.Thread(target=_connect, daemon=True).start()
        return ("Открыла страницу входа Google. Пользователь сам выбирает аккаунт с каналом и нажимает «Разрешить» "
                "(доступ только на чтение); пароль я не вижу. Если Google пишет «приложение не проверено» — это наше "
                "собственное приложение: «Дополнительно» → «Перейти». Когда закончит, скажу «YouTube подключён».")
    if action == "disconnect":
        return "Доступ к YouTube отозван у Google, токен удалён." if yt.sign_out() else "YouTube и так не был подключён."
    if action == "upload":
        return _upload(a)
    if action in ("stats", "videos"):
        if not yt.connected():
            return _status()
        try:
            if action == "videos":
                return yt.describe_videos(yt.recent(int(a.get("limit") or 10)))
            return yt.describe_stats(yt.stats(max(7, min(365, int(a.get("days") or 28)))))
        except (yt.YouTubeError, yt.NotConnected) as e:
            return "Не получилось: {}.".format(str(e).rstrip("."))
    return "Действия: stats, videos, upload, status, connect, disconnect."
