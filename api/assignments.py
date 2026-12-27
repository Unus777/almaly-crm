import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException

from api import push, responses
from api.access import LEADS, Session, connect, event, get, insert, patch
from api.models import Input
from api.operations import Comment, User, log, router


def inform(s, r, kind, message):
    recipients = {
        a["staff_id"]
        for a in s.db.execute(
            "SELECT staff_id FROM task_assignees WHERE task_id=%s", (r["id"],)
        )
    }
    if kind != "created" or r["requires_review"] or recipients:
        recipients.add(r["author_id"])
    for uid in recipients | {r["owner_id"]}:
        push.notify(s.db, "task." + kind, message, "tasks", r["id"], recipient=uid)


def create(s, data, assignees, steps):
    r = insert(s, "tasks", data)
    for uid in set(assignees):
        insert(s, "task_assignees", {"task_id": r["id"], "staff_id": uid})
    for index, title in enumerate(steps):
        insert(s, "task_steps", {"task_id": r["id"], "position": index, "title": title})
    event(s, "task_id", r["id"], "task.created")
    log(s, "task_id", r["id"], "created")
    inform(s, r, "created", "Назначена задача")
    return r


PERIOD_REVERSED = "«С какого» не может быть позже «По какой»"


def _aware(value):
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def check_period(starts_at, due_at):
    starts_at, due_at = _aware(starts_at), _aware(due_at)
    if starts_at is not None and due_at is not None and starts_at > due_at:
        raise HTTPException(422, PERIOD_REVERSED)


def assign(s, body):
    s.require(*LEADS)
    ids = set(body.assignees) | {body.owner_id}
    if s.db.execute(
        "SELECT count(*) n FROM staff WHERE active AND id=ANY(%s::uuid[])", (list(ids),)
    ).fetchone()["n"] != len(ids):
        raise HTTPException(422, "invalid_assignee")
    if body.client_id and get(s, "clients", body.client_id, True)["archived"]:
        raise HTTPException(409, "client_archived")
    data = body.model_dump(exclude={"assignees", "steps"})
    check_period(body.starts_at, body.due_at)
    if body.recurrence_rule:
        if not body.due_at or not body.due_at.tzinfo:
            raise HTTPException(422, "schedule_requires_due")
        data["next_run"] = body.due_at
    if body.department or body.recurrence_rule:
        data["requires_review"] = True
    return create(s, dict(data, author_id=s.id), body.assignees, body.steps)


def editable(s, key):
    r = get(s, "tasks", key, True)
    if r["state"] in ("done", "cancelled"):
        raise HTTPException(409, "task_closed")
    return r


def edit(s, key, body):
    values = body.model_dump(exclude_unset=True)
    if not values or any(
        values[k] is None
        for k in ("title", "priority", "assignees", "state")
        if k in values
    ):
        raise HTTPException(422, "invalid_task_edit")
    state = values.pop("state", None)
    if values:
        s.require(*LEADS)
        r = editable(s, key)
        fields = sorted(values)
        if "starts_at" in values or "due_at" in values:
            check_period(
                values.get("starts_at", r["starts_at"]),
                values.get("due_at", r["due_at"]),
            )
        if "due_at" in values and r["recurrence_rule"]:
            if not body.due_at or not body.due_at.tzinfo:
                raise HTTPException(422, "schedule_requires_due")
            if r["next_run"] is not None:
                values["next_run"] = body.due_at
        if body.department:
            values["requires_review"] = True
        if "assignees" in values:
            ids = set(values.pop("assignees"))
            if s.db.execute(
                "SELECT count(*) n FROM staff WHERE active AND id=ANY(%s::uuid[])",
                (list(ids),),
            ).fetchone()["n"] != len(ids):
                raise HTTPException(422, "invalid_assignee")
            s.db.execute("DELETE FROM task_assignees WHERE task_id=%s", (key,))
            for uid in ids:
                insert(s, "task_assignees", {"task_id": key, "staff_id": uid})
        if values:
            r = patch(s, "tasks", key, values)
        log(s, "task_id", key, "edited", ", ".join(fields))
        event(s, "task_id", key, "task.edited")
        inform(s, r, "edited", "Поручение изменено")
        if not state:
            return r
    return update(s, key, state)


def update(s, key, state):
    r = editable(s, key)
    data = {"state": state}
    if state == "cancelled" or (
        state == "done" and (r["requires_review"] or r["state"] == "review")
    ):
        s.require(*LEADS)
    if state == "done" and r["requires_review"] and r["state"] != "review":
        raise HTTPException(409, "review_required")
    if r["state"] == "review":
        s.require(*LEADS)
    if (
        state in ("review", "done")
        and s.db.execute(
            "SELECT FROM task_steps WHERE task_id=%s AND NOT done", (key,)
        ).fetchone()
        is not None
    ):
        raise HTTPException(409, "unfinished_steps")
    if state in ("cancelled", "done"):
        data["finished_at"] = datetime.now(UTC)
    if state == "cancelled":
        data["next_run"] = None
    if state == "review":
        inform(s, r, "review", "Задача на согласовании")
    log(s, "task_id", key, state)
    event(s, "task_id", key, "task." + state)
    return patch(s, "tasks", key, data)


@router.post("/tasks/{key}/delay", response_model=responses.TasksRow)
def delay(key: UUID, body: Comment, s: User) -> dict:
    r = editable(s, key)
    inform(s, r, "delay", "Задержка выполнения задачи")
    log(s, "task_id", key, "delay", body.comment)
    event(s, "task_id", key, "task.delay")
    return patch(s, "tasks", key, {"delay_reason": body.comment})


class Step(Input):
    done: bool


@router.patch("/tasks/{key}/steps/{step}", response_model=responses.TaskStep)
def check_step(key: UUID, step: UUID, body: Step, s: User) -> dict:
    if editable(s, key)["state"] == "review":
        raise HTTPException(409, "under_review")
    row = s.db.execute(
        "UPDATE task_steps SET done=%s WHERE task_id=%s AND id=%s RETURNING *",
        (body.done, key, step),
    ).fetchone()
    if not row:
        raise HTTPException(404, "step_not_found")
    log(s, "task_id", key, "checked" if body.done else "unchecked", str(step))
    return row


def tick():
    with connect() as db:
        due = db.execute("""SELECT * FROM tasks WHERE next_run<=now() AND recurrence_rule IN ('daily','weekly')
   ORDER BY next_run LIMIT 100 FOR UPDATE SKIP LOCKED""").fetchall()
        now = datetime.now(UTC)
        for r in due:
            s = Session(db, r["author_id"], set(), [])
            interval = timedelta(days=7 if r["recurrence_rule"] == "weekly" else 1)
            deadline = r["next_run"] + interval * (
                (now - r["next_run"]) // interval + 1
            )
            data = {
                k: r[k]
                for k in (
                    "author_id",
                    "owner_id",
                    "parent_id",
                    "client_id",
                    "order_id",
                    "department",
                    "title",
                    "priority",
                    "expected_result",
                    "recurrence_rule",
                    "requires_review",
                )
            }
            data.update(
                series_id=r["series_id"] or r["id"], due_at=deadline, next_run=deadline
            )
            assignees = [
                x["staff_id"]
                for x in db.execute(
                    "SELECT staff_id FROM task_assignees WHERE task_id=%s", (r["id"],)
                )
            ]
            steps = [
                x["title"]
                for x in db.execute(
                    "SELECT title FROM task_steps WHERE task_id=%s ORDER BY position",
                    (r["id"],),
                )
            ]
            patch(s, "tasks", r["id"], {"next_run": None})
            create(s, data, assignees, steps)
        return len(due)


async def scheduler():
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.to_thread(tick)
        except Exception:
            logging.getLogger(__name__).exception("Task scheduling failed")


@asynccontextmanager
async def lifespan(app):
    async with push.lifespan(app):
        worker = asyncio.create_task(scheduler())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
