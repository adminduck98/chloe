"""Настройки Chloe: пути, ключи, модели, голос, слова. Всё, что меняется переменными окружения CHLOE_*."""
import os
import pathlib
import platform
import subprocess
import sys


HOME = pathlib.Path.home()
# тесты без временной домашней папки испортили бы настоящие память, мозг и напоминания — отказываемся сразу
if "unittest" in sys.modules and os.environ.get("CHLOE_TEST_HOME") != str(HOME):
    raise RuntimeError("Тесты Chloe запускаются только так: .venv/bin/python -m unittest discover -s tests -t . "
                       "(иначе они работали бы с настоящей ~/.chloe)")
DATA = HOME / ".chloe"
DATA.mkdir(exist_ok=True)
try:
    os.chmod(DATA, 0o700)   # журнал, память и база — личные: другим пользователям компьютера не видны
except OSError:
    pass
for _stale in DATA.glob("tmp*.mp3"):   # озвучка, оставшаяся после прерванного запуска
    _stale.unlink(missing_ok=True)
BRAIN_FILE = DATA / "brain.json"
MEMORY_FILE = DATA / "memory.json"
JOURNAL_FILE = DATA / "chloe.db"
SETTINGS_FILE = DATA / "settings.json"   # что Chloe знает о месте пользователя: город и т.п.
BACKUPS_DIR = DATA / "backups"   # файлы, которые Chloe заменила: отмена возвращает их на место
UI_DIR = pathlib.Path(__file__).resolve().parent / "ui"   # страница мозга
OS_NAME = platform.system()  # Windows / Darwin / Linux
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

# Ключи — в отдельном файле только для владельца (права 600), а не в ~/.bashrc, который читают все программы.
# Строки вида NAME=значение (можно с export и кавычками). Ключ из файла главнее старой переменной окружения:
# терминал, открытый до смены ключа, не подсунет устаревший. Chloe этот файл не читает и не показывает.
KEYS_DIR = HOME / ".config" / "chloe"
KEYS_FILE = KEYS_DIR / "keys.env"
KEY_NAMES = ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")


def parse_keys(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if value[:1] in ("\"", "'"):             # "ключ"   # комментарий — берём только то, что в кавычках
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else ""
        else:
            value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
        if sep and name in KEY_NAMES and value:
            out[name] = value
    return out


def load_keys(path=KEYS_FILE):
    """Ключи из защищённого файла — в окружение (клиенты API берут их оттуда). Возвращает имена загруженных."""
    try:
        if os.name == "posix" and path.stat().st_mode & 0o077:
            path.chmod(0o600)   # файл с ключами видит только владелец
        keys = parse_keys(path.read_text(encoding="utf-8"))
    except OSError:
        return []
    os.environ.update(keys)
    return sorted(keys)


load_keys()
# выключить сервисы, не удаляя их ключей: CHLOE_OFF="anthropic,gemini" — Chloe считает, что ключей нет, и не зовёт их
# ни мозгом, ни запасными, ни напрямую (сценарии, нарезка, проверки). Бюджет на время тестов, выбор пользователя.
OFF_KEYS = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "deepseek": ("DEEPSEEK_API_KEY",)}
OFF = {x.strip().lower() for x in os.environ.get("CHLOE_OFF", "").split(",") if x.strip().lower() in OFF_KEYS}
for _svc in OFF:
    for _name in OFF_KEYS[_svc]:
        os.environ.pop(_name, None)


def user_dir(xdg_name, default):
    """Папка пользователя. На Linux берётся из xdg-user-dir: там она может называться «Загрузки»."""
    if OS_NAME == "Linux":
        try:
            out = subprocess.run(["xdg-user-dir", xdg_name], capture_output=True, text=True, timeout=3).stdout.strip()
            if out and pathlib.Path(out) != HOME:
                return pathlib.Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    return HOME / default


DOWNLOADS = user_dir("DOWNLOAD", "Downloads")
DESKTOP = user_dir("DESKTOP", "Desktop")
DOCUMENTS = user_dir("DOCUMENTS", "Documents")

GEMINI_KEY = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
GEMINI_THINKING = os.environ.get("CHLOE_THINKING", "low")   # minimal / low / medium / high — чем меньше, тем быстрее
# DeepSeek — через его OpenAI-совместимый API, см. thinking/openai_chat.py
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY")
# кто думает: Gemini (видит экран), а если его ключа нет — DeepSeek. С обоими ключами DeepSeek — запасной:
# Gemini занят или недоступен — эту просьбу делает DeepSeek (см. thinking/__init__.py). CHLOE_PROVIDER=deepseek — наоборот.
PROVIDER = os.environ.get("CHLOE_PROVIDER") or ("gemini" if GEMINI_KEY or not DEEPSEEK_KEY else "deepseek")
# два мозга: быстрый для простых просьб, сильный для сложных (экран, файлы, много шагов) — см. thinking/router.py
# CHLOE_MODEL задаёт одну модель на всё (без переключения). «+thinking» — та же модель, но с раздумьями.
FAST_DEFAULT = {"deepseek": "deepseek-flash", "gemini": "gemini-3.5-flash-lite"}
STRONG_DEFAULT = {"deepseek": "deepseek-v4-pro", "gemini": "gemini-3.5-flash"}
OPENAI_STYLE = {"deepseek"}   # провайдеры, которые думают через thinking/openai_chat.py
MODEL_FAST = os.environ.get("CHLOE_MODEL_FAST") or os.environ.get("CHLOE_MODEL") or FAST_DEFAULT.get(PROVIDER)
MODEL_STRONG = os.environ.get("CHLOE_MODEL_STRONG") or os.environ.get("CHLOE_MODEL") or STRONG_DEFAULT.get(PROVIDER)
MODEL_EYES = os.environ.get("CHLOE_MODEL_EYES") or None   # отдельная модель для экрана (обычно не нужна)
if MODEL_EYES == MODEL_STRONG:
    MODEL_EYES = None


def has_key(provider=None):
    provider = provider or PROVIDER
    return bool({"deepseek": DEEPSEEK_KEY, "gemini": GEMINI_KEY}.get(provider))


LANG = os.environ.get("CHLOE_LANG", "ru-RU")                     # для узбекского: uz-UZ
VOICE = os.environ.get("CHLOE_VOICE", "ru-RU-SvetlanaNeural")    # голос edge-tts: Светлана (русский, Microsoft)
VOICES = [VOICE]   # если Светлана не отвечает, Chloe говорит офлайн-голосом Piper (тоже женским), а не мужским Дмитрием
TTS = os.environ.get("CHLOE_TTS", "edge")                         # edge — Светлана (Microsoft, онлайн); piper — офлайн и быстрее; svetlana — только Светлана, без запасных; qwen — голос Qwen (запасной — Светлана)
# слух: распознавание речи через Google (бесплатно, нужен интернет)
ASR = os.environ.get("CHLOE_ASR", "google")   # распознавание речи — Google
PIPER_VOICE = os.environ.get("CHLOE_PIPER_VOICE", "ru_RU-irina-medium")   # русские: irina (жен.), denis, dmitri, ruslan
VOICES_DIR = DATA / "voices"                                       # модели Piper
EARS_DIR = DATA / "ears"                                           # офлайн-слух Vosk: слово «Хлоя» без интернета
EARS_MODEL = os.environ.get("CHLOE_EARS_MODEL", "vosk-model-small-ru-0.22")
WAKE_OFFLINE = os.environ.get("CHLOE_WAKE", "offline") != "cloud"   # cloud — как раньше: вся речь в Google
# delete (по умолчанию, правило владельца 16.11.2026: «попросил — значит, делай») — спрашивать только перед удалением
# и ослаблением защиты; safe — спрашивать перед всем необратимым (как было); off — не спрашивать совсем
CONFIRM = os.environ.get("CHLOE_CONFIRM", "delete")
KEEP_SCREENS = int(os.environ.get("CHLOE_KEEP_SCREENS", "7"))    # сколько дней хранить скриншоты в журнале; 0 — не хранить
WAKE_WORDS = ("хлоя", "хлои", "хлое", "хлою", "хлоей", "хлоэ", "хлоё", "клоя", "клои", "клое", "клою", "клоэ", "флоэ", "флоя",
              "chloe", "chloé")   # только целые слова; похожие (одна буква не та) — см. ears.is_wake_word
STOP_WORDS = ("стоп", "хватит", "отмена", "замолчи", "stop")
EXIT_WORDS = ("выключись", "до свидания", "выход")
OVERHEAR = os.environ.get("CHLOE_OVERHEAR", "on") != "off"      # записывать речь в комнате (офлайн, только на этом компьютере)
OVERHEAR_DAYS = int(os.environ.get("CHLOE_OVERHEAR_DAYS", "7"))  # сколько дней её хранить
ACTIVE_WINDOW = int(os.environ.get("CHLOE_ACTIVE", "45"))   # сколько секунд после ответа можно говорить без слова «Хлоя»
PAUSE = float(os.environ.get("CHLOE_PAUSE", "1.5"))          # пауза в секундах, после которой фраза считается законченной
PHRASE_LIMIT = int(os.environ.get("CHLOE_PHRASE", "40"))     # самая длинная фраза в секундах
YES_WORDS = {"да", "ага", "давай", "подтверждаю", "конечно", "yes", "ок", "окей", "ok", "okay"}
NO_WORDS = {"нет", "не", "отмена", "отменить", "стоп", "no"}
EXECUTABLE_EXT = (".exe", ".msi", ".bat", ".cmd", ".ps1", ".sh", ".dmg", ".pkg", ".app", ".deb", ".rpm", ".appimage", ".jar", ".scr",
                  ".com", ".cpl", ".msc", ".hta", ".lnk", ".reg", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".py", ".pyw",
                  ".desktop", ".command", ".run", ".bin")
