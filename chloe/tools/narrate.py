"""Инструмент narrate: текст или документ → mp3 (аудиокнига). Работает в фоне и говорит, когда готово.
Раньше жил в tools/media.py вместе с видеостудией; видеостудия убрана, озвучка осталась."""
import itertools
import pathlib
import threading
import time

from .. import audiobook
from ..config import HOME
from .. import ffmpeg as ff
from ..voice import confirm

LONG = 30        # минут звука: дольше — сначала спросить
jobs = {}        # номер → {"kind", "title", "prompt", "state", "step", "result", "started"}
NAMES = {"audio": ("Озвучка", "готова", "не получилась")}   # как у прежних фоновых работ: «Действия» и «Входящие»
_ids = itertools.count(1)


def _short(path):
    try:
        return "~/" + str(pathlib.Path(path).relative_to(HOME))
    except ValueError:
        return str(path)


def _say(text):
    from ..mediapause import announce
    from ..voice import voice

    print("[озвучка] " + text)
    announce(voice.say, text)


def _open(path):
    import os

    try:
        os.startfile(str(path))   # Windows
    except (AttributeError, OSError):
        import subprocess

        try:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            pass


def _start(title, work, show):
    job = next(_ids)
    jobs[job] = {"kind": "audio", "title": title, "prompt": title, "state": "работаю", "step": "", "result": None,
                 "started": time.time()}

    def run():
        try:
            files = work()
            jobs[job].update(state="готово", result=[str(f) for f in files])
            files = [pathlib.Path(f) for f in files]
            first = files[0] if files else None
            _say("Озвучка готова: «{}» — {}.".format(title, _short(first.parent if len(files) > 1 else first) if first else "файлов нет"))
            if show and first:
                _open(first.parent if len(files) > 1 else first)
        except Exception as e:
            jobs[job].update(state="ошибка", result=str(e)[:200])
            _say("Озвучка не получилась: «{}» — {}.".format(title, str(e)[:120]))

    threading.Thread(target=run, daemon=True, name="narrate-{}".format(job)).start()
    return job


def _status():
    if not jobs:
        return "Озвучек в работе нет."
    lines = []
    for i, j in sorted(jobs.items()):
        extra = j["step"] if j["state"] == "работаю" else (
            ", ".join(_short(p) for p in j["result"][:3]) if j["state"] == "готово" and j["result"] else j["result"] or "")
        lines.append("#{} «{}» — {}{}".format(i, j["title"], j["state"], (": " + extra) if extra else ""))
    return "\n".join(lines)


def tool_narrate(a):
    if a.get("status") or (a.get("action") == "status"):
        return _status()
    text = (a.get("text") or "").strip()
    path = (a.get("path") or "").strip()
    if not text and not path:
        return "Нужен text (что озвучить) или path (документ или книга: PDF, Word, EPUB, FB2, TXT, Markdown, HTML)."
    try:
        if path:
            text = audiobook.read_text(path)
        ff.ffmpeg()
    except (audiobook.AudioError, ff.FfmpegError) as e:
        return "Не могу: {}.".format(e)
    title = (a.get("title") or "").strip() or (pathlib.Path(path).stem if path else text[:40])
    voice = audiobook.VOICES.get((a.get("voice") or "svetlana").lower().strip(), "ru-RU-SvetlanaNeural")
    cleaned = audiobook.clean(text)
    if not cleaned:
        return "В тексте нечего озвучивать."
    split = a.get("chapters", True) is not False
    parts = len(audiobook.chapters(cleaned)) if split else 1
    mins = audiobook.minutes(len(cleaned) / (float(a.get("speed") or 1) or 1))
    work = max(1, round(mins / 6))   # 4 куска параллельно — примерно в 6 раз быстрее звучания
    if voice == "qwen":
        work = max(1, round(mins / 1.5))
    what = "{} мин звука{}, запись займёт около {} мин".format(mins, ", {} глав".format(parts) if parts > 1 else "", work)
    if voice == "qwen" or mins > LONG:
        extra = " Голос Qwen тратит кредиты Token Plan." if voice == "qwen" else ""
        if not confirm("Озвучить «{}»: {}.{} Начать?".format(title, what, extra)):
            return "Не озвучиваю."
    holder = {}

    def progress(done, total):
        job = jobs.get(holder.get("id"))
        if job:
            job["step"] = "озвучено {} %".format(done * 100 // total)

    job = _start(title, lambda: audiobook.record(cleaned, title, voice, a.get("speed") or 1.0, progress,
                                                 split_chapters=split),
                 a.get("open", False) is True)
    holder["id"] = job
    return ("Начала озвучку (#{}): «{}», {}. Когда будет готово — скажу. Файлы — в {}. "
            "Как идёт — narrate со status=true.".format(job, title, what, _short(audiobook.AUDIO_DIR)))
