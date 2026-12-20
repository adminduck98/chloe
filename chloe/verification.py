"""Проверки привязаны к одной попытке шага. Аргументы и содержимое файлов не сохраняются."""
import hashlib
import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


READ_CHECKS = {"read_text_file", "list_folder", "search_files", "read_web_page", "web_search",
               "ask_knowledge", "project_overview", "news", "system_info", "conversation_log"}


@dataclass
class Attempt:
    mid: int
    sid: int
    started: float
    audit: bool = False
    closed: bool = False
    retried_read: bool = False
    checks: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)

    pending: tuple | None = None
    sent_video: bool = False
    verify_only: bool = False

    def wait_for(self, kind, *ids):
        self.pending = (kind, ids, time.time())

    def observe(self, name, args, failed):
        if name in ("mission", "delegate"):
            return
        checked = name in ("write_text_file", "create_folder", "run_command")
        if name in READ_CHECKS and self.verify_only:
            checked = True
        if name == "youtube" and args.get("action") == "send":
            checked = self.sent_video
        # Успех другой команды или запись другого файла не снимают прошлую ошибку.
        payload = json.dumps(args, sort_keys=True, default=str).encode()
        key = (name, hashlib.sha256(payload).digest())
        if failed:
            self.errors[key] = name
        else:
            self.errors.pop(key, None)
            self.checks[name] = checked

    def summary(self):
        return ", ".join(sorted(k for k, ok in self.checks.items() if ok))

    def guard(self, name, args):
        if self.sent_video and name == "youtube" and args.get("action") == "send":
            return "Попытка отправки уже была. Проверь YouTube Studio, не отправляй повторно."
        if self.pending:
            return "Работа уже начата. Заверши ответ без вызовов. Проверка и запрос отчёта придут автоматически."
        if self.closed:
            return "Шаг уже закрыт. Дальше ничего не выполняй."
        report = name == "mission" and args.get("action") == "report"
        if self.verify_only and not report and name not in READ_CHECKS:
            return "Проверка результата допускает только чтение и отчёт."
        if name == "mission" and not report and args.get("action") not in ("show", "list", "status"):
            return "Во время шага нельзя менять план или запускать другие задания."
        if self.audit and not report:
            return "Сейчас разрешён только отчёт по шагу."
        if report and args.get("id") != self.mid:
            return "Неверный номер задания."
        if report and args.get("outcome") == "done":
            if self.errors:
                return "Не подтверждено выполнение: " + ", ".join(sorted(set(self.errors.values()))) + ". Сообщи failed или need_user."
            if not self.checks:
                return "Нет успешных инструментов. Проверь результат или сообщи need_user."


current = ContextVar("mission_attempt", default=None)


@contextmanager
def scope(attempt):
    token = current.set(attempt)
    try:
        yield
    finally:
        current.reset(token)
