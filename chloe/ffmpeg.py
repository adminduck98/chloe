"""ffmpeg для аудиокниг и расшифровки: системный или из пакета imageio-ffmpeg."""
import shutil
import subprocess


class FfmpegError(Exception):
    pass


def ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        raise FfmpegError("нет программы ffmpeg — поставьте: pip install imageio-ffmpeg") from None


def run_ffmpeg(args, timeout=300):
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-y"] + [str(a) for a in args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise FfmpegError("ffmpeg не закончил за {} с".format(timeout)) from None
    err = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0:
        raise FfmpegError("ffmpeg: " + (err.strip().splitlines() or ["ошибка"])[-1][:200])
    return err


def duration(path):
    """Длина звука или видео в секундах (ffmpeg печатает её в «Duration: 00:00:04.32»)."""
    import re

    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise FfmpegError("ffmpeg не прочитал файл") from None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr.decode("utf-8", "replace"))
    if not m:
        raise FfmpegError("не удалось узнать длину {}".format(path))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
