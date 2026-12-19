"""Внедрение проверенного исправления. При сбое отменяем только собственный коммит."""
import ast
import difflib
from pathlib import Path
import shlex
import tempfile
import threading
import time

from . import lab as L, sandbox

_lock = threading.Lock()
# Автономно меняются только численные вычисления внутри этих функций.
ALLOWED = {"chloe/shorts.py": {"default_count", "teaser_at", "candidates"},
           "chloe/clipper.py": {"_norm", "game_x", "facecam_rect", "caption_groups", "_ts"},
           "chloe/news.py": {"ago", "same_story"}}


def arithmetic_only(before, after, functions):
    a, b = ast.parse(before), ast.parse(after)
    # Сравниваем всё дерево после нормализации только чисел и арифметики.
    class Normalize(ast.NodeTransformer):
        def visit_Constant(self, node):
            if type(node.value) in (int, float) and abs(node.value) <= 100000:
                node.value = 0
            return node

        def visit_BinOp(self, node):
            if isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)):
                node.op = ast.Add()
            return self.generic_visit(node)

    def normalized(tree):
        for fn in tree.body:
            if isinstance(fn, ast.FunctionDef) and fn.name in functions:
                for stmt in fn.body:
                    Normalize().visit(stmt)
        return ast.dump(tree)

    return ast.dump(a) != ast.dump(b) and normalized(a) == normalized(b)


def automatic_item(item, module):
    """Тест модели остаётся в лаборатории. В проект идёт заново построенный патч исходника."""
    if module not in ALLOWED or not item.get("base_sha") or L.check_diff(item["diff"]):
        return None
    if [p for p in item["files"] if not p.startswith("tests/")] != [module]:
        return None
    original = L._git("show", item["base_sha"] + ":" + module)
    if original.returncode:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / module
        path.parent.mkdir()
        path.write_text(original.stdout, encoding="utf-8")
        if L._git("apply", "--include=" + module, "-", cwd=tmp, input_text=item["diff"]).returncode:
            return None
        changed = path.read_text(encoding="utf-8")
    if not arithmetic_only(original.stdout, changed, ALLOWED[module]):
        return None
    patch = "".join(difflib.unified_diff(original.stdout.splitlines(True), changed.splitlines(True),
                                         "a/" + module, "b/" + module))
    if sum(line.startswith(("+", "-")) for line in patch.splitlines()) > 10:
        return None
    return dict(item, diff=patch, files=[module])


def clean_head():
    head = L._git("rev-parse", "HEAD")
    state = L._git("status", "--porcelain")
    if head.returncode or state.returncode or state.stdout.strip():
        raise L.LabError("нужна чистая рабочая копия Git")
    return head.stdout.strip()


def healthy(sha, regression=None):
    L.LAB_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=L.LAB_DIR) as tmp:
        wt = str(Path(tmp) / "check")
        if L._git("worktree", "add", "--detach", wt, sha).returncode:
            return False
        try:
            if regression:
                result = L._git("apply", "--include=tests/*", "-", cwd=wt, input_text=regression)
                if result.returncode:
                    return False
            command = shlex.quote(L.PYTHON) + " -m unittest discover -s tests -t . < /dev/null > /dev/null"
            return L._passed(sandbox.try_command(command, cwd=wt, timeout=L.TEST_TIMEOUT))
        finally:
            L._git("worktree", "remove", "--force", wt)


def deploy(store, item, allowed=lambda: True):
    with _lock:
        iid = item["id"]
        if (not item.get("base_sha") or clean_head() != item["base_sha"] or not sandbox.available()
                or store.get(iid)["status"] != "ready" or not allowed()):
            raise L.LabError("нужно заново проверить версию, разрешения и песочницу")
        store.set(iid, status="verifying", checkout=str(Path(L.PROJECT).resolve()))
        try:
            sha = L.apply(item)
        except Exception:
            store.set(iid, status="failed", test_result="Внедрение не завершено. Проверьте Git.")
            raise
        full = None
        try:
            full = L._git("rev-parse", sha).stdout.strip()
            store.set(iid, commit_sha=full, applied_at=time.time())
            original = store.get(iid)
            regression = original["diff"] if original["diff"] != item["diff"] else None
            if not full or not healthy(full, regression) or not allowed() or clean_head() != full:
                raise L.LabError("повторная проверка не прошла или разрешение отозвано")
        except Exception as error:
            try:
                if not full or clean_head() != full or L._git("rev-parse", "HEAD^").stdout.strip() != item["base_sha"]:
                    raise L.LabError("рабочая копия изменилась")
                revert = L.undo(dict(item, commit_sha=full))
            except Exception as conflict:
                store.set(iid, status="conflict", test_result="Проверьте вручную коммит " + sha)
                raise L.LabError("откат остановлен, проверьте коммит " + sha) from conflict
            store.set(iid, status="undone", test_result="Проверка после внедрения не прошла. Откат " + revert)
            raise L.LabError("правка автоматически отменена, коммит отката " + revert) from error
        store.set(iid, status="applied")
        return sha


def recover(store):
    """После прерывания проверки отменяем только собственную правку в исходной копии."""
    with _lock, store.lock:
        pending = store.db.execute("SELECT id FROM lab_items WHERE status='verifying' AND checkout=?",
                                   (str(Path(L.PROJECT).resolve()),)).fetchall()
        for row in pending:
            item = store.get(row[0])
            try:
                head = clean_head()
                if head == item["base_sha"] and not item["commit_sha"]:
                    store.set(item["id"], status="failed", test_result="Внедрение прервано до коммита.")
                    continue
                if (not item["commit_sha"] or head != item["commit_sha"]
                        or L._git("rev-parse", "HEAD^").stdout.strip() != item["base_sha"]
                        or not L._git("log", "-1", "--format=%s").stdout.startswith(f"Self-Improvement Lab #{item['id']}:")):
                    raise L.LabError("не удалось подтвердить коммит")
                sha = L.undo(item)
                store.set(item["id"], status="undone", test_result="Прерывание проверки. Откат " + sha)
            except Exception:
                store.set(item["id"], status="conflict", test_result="Проверка прервана. Проверьте Git вручную.")
        return bool(pending)
