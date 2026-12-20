"""Установка в .venv и запуск Chloe без глобальной установки пакетов."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent


def interpreter(folder):
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def install(folder, full=False, refresh=False):
    python = interpreter(folder)
    if not python.exists():
        if folder.exists() and any(folder.iterdir()) and not (folder / "pyvenv.cfg").exists():
            raise RuntimeError(f"Папка {folder} занята. Укажите другой путь через --venv.")
        venv.create(folder, with_pip=True)
    if not (folder / "pyvenv.cfg").is_file():
        raise RuntimeError("Указанная папка не является виртуальным окружением.")
    deps = ROOT / ("requirements.txt" if full else "requirements-text.txt")
    stamp = folder / (".chloe-" + deps.stem)
    signature = hashlib.sha256(deps.read_bytes()).hexdigest()
    if refresh or not stamp.is_file() or stamp.read_text() != signature:
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(deps)], cwd=ROOT, check=True)
        subprocess.run([str(python), "run.py", "--help"], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
        stamp.write_text(signature)
    return python


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv", type=Path, default=ROOT / ".venv", help="папка виртуального окружения")
    parser.add_argument("--full", action="store_true", help="установить все зависимости и запустить окно с голосом")
    parser.add_argument("--refresh", action="store_true", help="повторно проверить зависимости")
    parser.add_argument("--install-only", action="store_true", help="установить и проверить без запуска")
    parser.add_argument("--ollama", metavar="MODEL", help="модель установленного локального сервера Ollama")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error("Нужен Python 3.10 или новее.")
    try:
        python = install(args.venv.resolve(), args.full, args.refresh)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print("Не удалось завершить установку:", error, file=sys.stderr)
        return 1
    if args.install_only:
        print("Chloe установлена. Импорт приложения проверен.")
        return 0
    env = os.environ.copy()
    env.setdefault("CHLOE_PHONE", "off")
    if args.ollama:
        env.update(CHLOE_PROVIDER="ollama", CHLOE_OLLAMA_MODEL=args.ollama)
    flags = [] if args.full else ["--text", "--no-window"]
    return subprocess.call([str(python), "run.py", *flags], cwd=ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
