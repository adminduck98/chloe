"""Конвейер серии одной командой (роадмап 2.1): сценарий → черновик → ролик → название, описание, теги, обложка.

    python -m chloe.cartoon сценарий.txt              черновик, потом чистовой ролик и пакет «к публикации»
    python -m chloe.cartoon сценарий.txt --draft      только черновик (быстро: проверить темп и слова)
    python -m chloe.cartoon сценарий.txt --no-draft   сразу чистовой

Героиня — Мия в воксельной деревне с сакурой (chloe/voxel_level.py, Blender). Сценарий — обычный текст:

    # Мия и золотой блок
    Мия просыпается рано: сегодня большой забег!
    По дороге блестят монетки — собираем! [монеты]
    Ой, шипы! Прыгай, Мия! [шипы]
    Вот и портал домой. [портал]

Первая строка с «#» — название. Каждая следующая строка — фраза голоса за кадром; в квадратных скобках — что
в этот момент делает героиня: монеты, блок, шипы, яма, столбик, портал (или без скобок — просто бежит).
Без скобок действие угадывается по словам фразы («прыг», «монет», «яма»…). Подходит и JSON от сценариста
(chloe/screenplay.py): {"title", "scenes": [{"narration", "action"}]}.

Уровень строится из сценария: препятствие стоит там, где героиня окажется, пока голос о нём говорит.
Голос — Светлана (edge-tts), как у остальных роликов Chloe. Музыка — из «Музыка/Chloe/Фон», если она там есть.
Всё бесплатно: Blender на своём компьютере, нейросеть нужна только для названия, описания и тегов (без неё — из
сценария).
"""
import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import level_plan as LP

ACTIONS = {                               # слово в скобках → препятствие уровня
    "монеты": "coins", "монетки": "coins", "монета": "coins", "блок": "block", "шипы": "spikes", "прыжок": "spikes",
    "яма": "gap", "пропасть": "gap", "обрыв": "gap", "столбик": "pillar", "столб": "pillar", "стена": "pillar",
    "портал": "portal", "финиш": "portal", "бег": None, "бежит": None, "-": None,
}
GUESS = [                                 # ДОГАДКА: действие по словам фразы, когда скобок нет
    (r"монет|золот|блест", "coins"), (r"блок|сундук|ударь|головой", "block"), (r"шип|колюч", "spikes"),
    (r"\bям|пропаст|обрыв|перепрыг", "gap"), (r"столб|стен|забор|выше", "pillar"), (r"портал|финиш|домой", "portal"),
    (r"прыг", "spikes"),
]
CHARS_PER_SEC = 14        # темп Светланы — только чтобы прикинуть длину, когда голос не записался
PAUSE = 0.35              # пауза между фразами, секунды
START_AT = 0.6            # первая фраза — сразу, пока героиня стоит
SIZE = (1080, 1920)
QUALITY = {               # (ширина, высота, кадров в секунду, сэмплы Cycles) рендера Blender; кадр потом растягивается до 1080×1920
    "draft": (270, 480, 8, 4),
    "final": (540, 960, 15, 12),
}


class CartoonError(Exception):
    pass


# --- сценарий ---
def parse(text):
    """Текст или JSON сценария → {"title", "beats": [{"text", "action"}]}."""
    text = (text or "").strip()
    if text.startswith("{"):
        data = json.loads(text)
        beats = [{"text": (sc.get("narration") or "").strip(), "action": _action(sc.get("action") or "", sc.get("narration") or "")}
                 for sc in data.get("scenes", [])]
        return {"title": (data.get("title") or "").strip(), "beats": [b for b in beats if b["text"]]}
    title, beats = "", []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("#"):
            title = title or line.lstrip("#").strip()
            continue
        m = re.search(r"\[([^\]]*)\]\s*$", line)
        tag = m.group(1) if m else ""
        say = line[:m.start()].strip() if m else line
        if say:
            beats.append({"text": say, "action": _action(tag, say, bool(m))})
    if not beats:
        raise CartoonError("в сценарии нет ни одной фразы")
    return {"title": title or beats[0]["text"][:50], "beats": beats}


def _action(tag, say, tagged=None):
    tag = tag.strip().lower().replace("ё", "е")
    if tag:
        if tag not in ACTIONS:
            raise CartoonError("не знаю действия «{}»: можно {}".format(tag, ", ".join(k for k in ACTIONS if k != "-")))
        return ACTIONS[tag]
    if tagged:                              # пустые скобки [] — просто бежит
        return None
    low = say.lower()
    for pat, kind in GUESS:
        if re.search(pat, low):
            return kind
    return None


def timeline(beats, durations):
    """Когда звучит каждая фраза и когда случается её действие: [(начало, конец, секунда действия)], конец голоса."""
    out, t = [], START_AT
    for d in durations:
        out.append((t, t + d, t + d * 0.55))   # действие — чуть позже середины фразы: сначала слово, потом прыжок
        t += d + PAUSE
    return out, (out[-1][1] if out else START_AT)


def plan_for(beats, times, end):
    acts = [(when, b["action"]) for b, (_, _, when) in zip(beats, times) if b["action"] != "portal"]
    return LP.from_beats(acts, end)


# --- голос ---
def voice(beats, work, progress=print):
    """Каждая фраза → mp3 и время слов. [(путь или None, длина, [(начало, конец, слово)])]."""
    from . import studio

    out, failed = [], 0
    for i, b in enumerate(beats):
        path = pathlib.Path(work) / "voice{:02d}.mp3".format(i)
        try:
            got, words, _ = studio.narrate_words(b["text"], path)
            secs = studio.duration(got)
            out.append((got, secs, words))
            continue
        except Exception as e:                                     # noqa: BLE001 — без голоса черновик всё равно нужен
            failed += 1
            progress("голос фразы {} не записался: {}".format(i + 1, str(e)[:80]))
        secs = max(1.5, len(b["text"]) / CHARS_PER_SEC)
        out.append((None, secs, studio.even_words(b["text"], secs)))
    return out, failed


def voice_track(voices, times, total, out):
    """Все фразы в одну дорожку, каждая — в свою секунду. Нет голоса — тишина нужной длины."""
    from . import studio

    ins, chains = [], []
    for (path, _, _), (start, _, _) in zip(voices, times):
        if path:
            ins += ["-i", str(path)]
            n = len(ins) // 2 - 1
            chains.append("[{}:a]aformat=sample_rates=44100:channel_layouts=stereo,adelay={d}|{d}[a{}]".format(n, n, d=int(start * 1000)))
    if not chains:
        studio.run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "{:.2f}".format(total), "-c:a", "pcm_s16le", out])
        return out
    mix = "".join("[a{}]".format(i) for i in range(len(chains)))
    graph = ";".join(chains) + ";{}amix=inputs={}:duration=longest:normalize=0,apad=whole_dur={:.2f}[out]".format(mix, len(chains), total)
    studio.run_ffmpeg(ins + ["-filter_complex", graph, "-map", "[out]", "-t", "{:.2f}".format(total), "-c:a", "pcm_s16le", out])
    return out


def all_words(voices, times):
    return [(a + start, b + start, w) for (_, _, words), (start, _, _) in zip(voices, times) for a, b, w in words]


# --- ролик ---
def render(plan_file, plan, quality, out, work, progress=print):
    """Blender → кадры → HUD → немой mp4 1080×1920."""
    from . import voxel_level as VL

    w, h, fps, samples = QUALITY[quality]
    frames_dir = pathlib.Path(work) / ("frames-" + quality)
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True)
    t0 = time.time()
    progress("Blender: {} ({}×{}, {} к/с)…".format("черновик" if quality == "draft" else "чистовой", w, h, fps))
    frames = VL.render_frames(frames_dir, w, h, fps, samples, plan=plan_file)
    progress("кадров: {} за {:.0f} с. Собираю…".format(len(frames), time.time() - t0))
    VL.assemble(frames, out, fps, plan)
    shutil.rmtree(frames_dir, ignore_errors=True)
    return out


def finish(silent, voice_wav, words, title, out, work, music=True):
    """Немой ролик + голос + субтитры + музыка → громкость к норме."""
    from . import studio

    work = pathlib.Path(work)
    ass = studio.captions_ass(words, SIZE, work / "captions.ass") if words else None
    voiced = work / "voiced.mp4"
    vf = ["-vf", studio._caption_filter(ass).lstrip(",")] if ass else []
    studio.run_ffmpeg(["-i", silent, "-i", voice_wav, "-map", "0:v", "-map", "1:a"] + vf +
                      ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"] + studio.AUDIO_OUT +
                      ["-shortest", "-movflags", "+faststart", voiced])
    track = studio.music_track(title) if music else None
    mixed = work / "mixed.mp4"
    if track:
        studio.add_music(voiced, track, mixed)
    else:
        shutil.copyfile(voiced, mixed)
    try:
        studio.master(mixed, out)
    except (studio.StudioError, OSError, ValueError):             # громкость не выровнялась — ролик всё равно отдаём
        shutil.copyfile(mixed, out)
    voiced.unlink(missing_ok=True)
    mixed.unlink(missing_ok=True)
    return out


# --- пакет «к публикации» ---
TAGS = ["Мия", "мультик", "мультфильм", "воксели", "3D мультик", "платформер", "сакура", "для детей", "shorts",
        "мультики на русском"]          # ДОГАДКА: запасные теги, если нейросеть недоступна


def vertical_cover(img, text):
    """Обложка Shorts 1080×1920: кадр с героиней, сверху крупная надпись (2–4 слова) с обводкой."""
    from PIL import ImageDraw

    from . import publish

    im = img.convert("RGB").resize(SIZE)
    d = ImageDraw.Draw(im)
    words = publish.wrap(text)
    if not words:
        return im
    lines = publish.layouts(words)[-1] if len(words) > 2 else [" ".join(words)]
    size = 150
    while size > 60:
        f = publish.font(size)
        if max(d.textlength(ln, font=f) for ln in lines) <= SIZE[0] * 0.88:
            break
        size -= 6
    f = publish.font(size)
    y = int(SIZE[1] * 0.2)
    for ln in lines:
        d.text((SIZE[0] // 2, y), ln, font=f, fill=publish.ACCENT if ln == lines[-1] else (255, 255, 255),
               stroke_width=max(6, size // 9), stroke_fill=(40, 22, 60), anchor="ma")
        y += int(size * 1.1)
    return im


def package(video, script, words, out_dir, ask=None, progress=print, frames_from=None, until=None):
    """Название, описание, теги, субтитры, обложка и кадры для неё → папка. Возвращает отчёт.
    frames_from — ролик без субтитров (кадры для обложки чище); until — секунда, после которой кадры не берём
    (там надпись «Уровень пройден!», она спорит с надписью обложки)."""
    from . import publish, studio

    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    shutil.copyfile(video, out_dir / pathlib.Path(video).name)
    ph = studio.phrases(words)
    if ph:
        publish.write_srt(ph, out_dir / "субтитры-ru.srt")
    progress("Пишу название, описание и теги…")
    meta = publish.metadata({"title": script["title"], "logline": "",
                             "scenes": [{"narration": b["text"]} for b in script["beats"]]}, ph, ask)
    tags = meta["tags"] or TAGS
    if not meta["tags"]:
        report.append("нейросеть не ответила — название и теги из сценария, проверь")
    desc = meta["description"] or " ".join(b["text"] for b in script["beats"][:2])
    tags_line = " ".join(h if h.startswith("#") else "#" + h for h in (meta["hashtags"] or ["#мультик", "#Мия"])[:3])
    text = "НАЗВАНИЕ:\n{}\n\nОПИСАНИЕ:\n{}\n\n{}\n\nТЕГИ (через запятую):\n{}\n\n".format(meta["title"] or script["title"], desc,
                                                                                         tags_line, ", ".join(tags))
    text += publish.SHORTS_CHECKLIST.format(video=pathlib.Path(video).name, subs="")
    (out_dir / "описание.txt").write_text(text, encoding="utf-8")
    src = frames_from or video
    secs = min(studio.duration(src), until or 1e9)
    frames = publish.pick(publish.video_frames(src, secs, 18), 3, gap=max(1.5, secs / 8))
    for i, f in enumerate(frames):
        f[3].save(out_dir / "кадр-{}.jpg".format(i + 1), "JPEG", quality=90)
    if frames:
        vertical_cover(frames[0][3], meta["title"] or script["title"]).save(out_dir / "обложка.jpg", "JPEG", quality=90)
        report.append("обложка и кадров для неё: {}".format(len(frames)))
    if meta["en"]:
        publish.write_srt([(a, b, t) for (a, b, _), t in zip(ph, meta["en"])], out_dir / "subtitles-en.srt")
        report.append("субтитры: ru + en")
    return report


# --- одна команда ---
def make_episode(text, draft=True, final=True, folder=None, music=True, ask=None, progress=print):
    """Сценарий → (черновик) → ролик → пакет «к публикации». Возвращает словарь: папка, черновик, ролик, отчёт."""
    from . import qwen_media as qm
    from . import studio

    script = parse(text)
    folder = pathlib.Path(folder) if folder else studio.PROJECTS / "{}-{}".format(time.strftime("%Y%m%d-%H%M%S"), qm._slug(script["title"]))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "сценарий.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    res = {"folder": folder, "draft": None, "video": None, "report": []}
    with tempfile.TemporaryDirectory(prefix="chloe-cartoon-") as tmp:
        work = pathlib.Path(tmp)
        progress("Озвучиваю {} фраз…".format(len(script["beats"])))
        voices, failed = voice(script["beats"], work, progress)
        if failed:
            res["report"].append("без голоса фраз: {} из {} (нет связи с edge-tts?)".format(failed, len(voices)))
        times, end = timeline(script["beats"], [v[1] for v in voices])
        plan = plan_for(script["beats"], times, end)
        plan_file = plan.save(folder / "план-уровня.json")
        wav = voice_track(voices, times, plan.seconds, work / "voice.wav")
        words = all_words(voices, times)
        res["report"].append("уровень: {}, {:.0f} с".format(", ".join(k for _, k, _ in plan.features), plan.seconds))
        stages = (["draft"] if draft else []) + (["final"] if final else [])
        for q in stages:
            silent = work / "silent-{}.mp4".format(q)
            render(plan_file, plan, q, silent, work, progress)
            name = "черновик.mp4" if q == "draft" else "{}.mp4".format(qm._slug(script["title"]))
            out = finish(silent, wav, words, script["title"], folder / name, work, music)
            res["draft" if q == "draft" else "video"] = out
            progress("{}: {}".format("Черновик" if q == "draft" else "Ролик", out))
        if res["video"]:
            res["report"] += package(res["video"], script, words, folder / "к публикации", ask, progress,
                                     frames_from=work / "silent-final.mp4", until=plan.portal_t)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m chloe.cartoon", description="Серия с Мией из сценария одной командой")
    ap.add_argument("script", help="файл сценария (.txt или .json)")
    ap.add_argument("--draft", action="store_true", help="только черновик")
    ap.add_argument("--no-draft", action="store_true", help="без черновика, сразу чистовой")
    ap.add_argument("--no-music", action="store_true")
    ap.add_argument("--out", help="папка проекта (по умолчанию «Видео/Chloe/проекты/…»)")
    a = ap.parse_args(argv)
    text = pathlib.Path(a.script).read_text(encoding="utf-8")
    try:
        res = make_episode(text, draft=not a.no_draft, final=not a.draft, folder=a.out, music=not a.no_music)
    except (CartoonError, subprocess.SubprocessError) as e:
        print("Не вышло:", e)
        return 1
    except Exception as e:                                          # noqa: BLE001
        print("Не вышло:", e)
        return 1
    print("\nГотово. Папка:", res["folder"])
    for line in res["report"]:
        print(" •", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
