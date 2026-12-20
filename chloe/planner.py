"""Одобренные планы целей. На каждый срок запускаем одно задание с проверкой."""
import datetime as dt
import json

from .goals import GoalError
from .permissions import permissions


def schedule(goal, today=None):
    today = today or dt.date.today()
    if goal["status"] != "active":
        raise GoalError("цель не активна")
    steps = [(s["id"], stage["title"], s["title"]) for stage in goal["stages"]
             for s in stage["steps"] or [stage] if s["status"] != "done"]
    if not steps:
        raise GoalError("нет незавершённых шагов")
    deadline = dt.date.fromisoformat(goal["deadline"]) if goal["deadline"] else today + dt.timedelta(days=len(steps)-1)
    span = max(0, (deadline-today).days)
    return [dict(id=sid, stage=stage, title=title,
                 date=(today + dt.timedelta(days=i*span//max(1, len(steps)-1))).isoformat())
            for i, (sid, stage, title) in enumerate(steps)]


def describe(plan):
    return "\n".join(f"{s['date']} · {s['stage']} — {s['title']}" for s in plan)


def snapshot(g):
    return json.dumps([g["title"], g["deadline"], [(stage["id"], stage["title"], [
        (s["id"], s["title"]) for s in stage["steps"]]) for stage in g["stages"]]])


def save(goals, goal, plan):
    with goals.lock, goals.db:
        current = goals.get(goal["id"])
        if not current or snapshot(current) != snapshot(goal) or current["status"] != "active":
            raise GoalError("цель изменилась, нужен новый план")
        if goals.db.execute("SELECT 1 FROM goal_plans WHERE gid=?", (goal["id"],)).fetchone():
            raise GoalError("сначала остановите старый план")
        goals.db.execute("INSERT INTO goal_plans VALUES(?,?,?,NULL)",
                         (goal["id"], snapshot(goal), json.dumps(plan)))


def stop(goals, gid):
    with goals.lock, goals.db:
        row = goals.db.execute("SELECT mid FROM goal_plans WHERE gid=?", (gid,)).fetchone()
        goals.db.execute("DELETE FROM goal_plans WHERE gid=?", (gid,))
    return row[0] if row else None


def tick(goals, missions, today=None):
    if permissions.check("goals", {}) or permissions.check("mission", {}):
        return
    today = (today or dt.date.today()).isoformat()
    with goals.lock, missions.lock:
        plans = goals.db.execute("SELECT * FROM goal_plans ORDER BY gid").fetchall()
        due = []
        for row in plans:
            gid, signature, raw, mid = row
            goal = goals.get(gid)
            if not goal or goal["status"] in ("done", "dropped") or snapshot(goal) != signature:
                stop(goals, gid)
                continue
            if goal["status"] != "active":
                continue
            steps = json.loads(raw)
            if mid:
                m = missions.get(mid)
                if m and m["status"] in ("running", "paused", "waiting", "blocked", "planned"):
                    continue
                if not m or m["status"] != "done" or not m["steps"][-1]["checks"] or any(
                        s["status"] != "done" for s in m["steps"]):
                    stop(goals, gid)
                    continue
                goals.set_step(steps[0]["id"], "done")
                steps.pop(0)
            while steps and goals.step(steps[0]["id"])["status"] == "done":
                steps.pop(0)
            if not steps:
                stop(goals, gid)
                continue
            if mid or len(steps) != len(json.loads(raw)):
                with goals.db:
                    goals.db.execute("UPDATE goal_plans SET mid=NULL, steps=? WHERE gid=?", (json.dumps(steps), gid))
            if steps[0]["date"] <= today:
                due.append((steps[0]["date"], goal["deadline"] or "9999", gid, goal["title"], steps[0]))
        if not due or missions.active():
            return
        _, _, gid, title, step = min(due)
        task = step["title"]
        mission = missions.create(title, [task, "Отдельно проверь результат инструментом без повторения действия. "
                                         "Если нет подтверждения, запроси помощь."], "Этап " + step["stage"])
        missions._step(mission["steps"][-1]["id"], verify_only=1)
        with goals.db:
            goals.db.execute("UPDATE goal_plans SET mid=? WHERE gid=?", (mission["id"], gid))
        return missions.approve(mission["id"])
