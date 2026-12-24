"""Scheduled tasks and their results, in one SQLite file.

Several chats and `dalal scheduler run` can be open at once. `claim` makes sure that only one of
them starts a task that is due.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from dalal.core.inputs import show_value
from dalal.scheduler.when import Once, Plan, next_after

TIME_LIMIT = 1800.0
"""Seconds a task may take."""
GRACE = 90.0
"""A task that is later than this was missed: nothing was there to run it."""
KEPT_RUNS = 20
MAX_NAME = 32

_VERSION = 1
_RESULT_CHARS = 20_000
_NAME = re.compile(r"\w(?:[\w .-]*\w)?")
Status = Literal["running", "done", "failed", "missed"]


class ScheduleError(Exception):
    """A problem with a task that is fit to show the user."""


class Call(BaseModel):
    """A tool with the inputs that the user gave it."""

    tool: str
    inputs: dict[str, Any] = Field(default_factory=dict)

    def __str__(self) -> str:
        inputs = ", ".join(f"{name}: {show_value(value)}" for name, value in self.inputs.items())
        return f"{self.tool} {inputs}".strip()


class Task(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str
    request: str
    """What the model is to do. Empty if only `calls` run."""
    plan: Plan
    calls: tuple[Call, ...] = ()
    """Run first, exactly like this. The model then gets their results with the request."""
    tools: tuple[str, ...] = ()
    """Tools it may use without asking. `server__*` stands for all tools of an MCP server."""
    folder: str
    active: bool = True
    created: float
    next_run: float | None = None

    @property
    def summary(self) -> str:
        """What it does, in one line."""
        return ", then ".join([*map(str, self.calls), *filter(None, [self.request])])

    def finished(self, now: float) -> bool:
        """It was to run once, and that time has passed."""
        return not self.active and isinstance(self.plan, Once) and self.plan.at <= now


class Run(BaseModel):
    id: str
    task_id: str
    started: float
    ended: float | None = None
    status: Status = "running"
    result: str = ""
    chat: str = ""
    """The saved chat, to go on with it."""

    def is_running(self, now: float) -> bool:
        """False too if whatever ran it was stopped before it could say so."""
        return self.status == "running" and now - self.started < TIME_LIMIT + GRACE


class TaskStore:
    def __init__(self, path: Path, *, redact: Callable[[str], str] = lambda text: text) -> None:
        self._path = path
        self._redact = redact

    # --- tasks ---

    def list(self) -> list[Task]:
        """The next to run first, then those that are off."""
        if not self._path.exists():
            return []
        with self._open() as db:
            rows = db.execute("SELECT data, active, next_run FROM tasks").fetchall()
        tasks = [_task(*row) for row in rows]
        return sorted(tasks, key=lambda t: (t.next_run is None, t.next_run or 0, t.name.lower()))

    def find(self, text: str) -> Task:
        """By name, by part of a name, or by id."""
        wanted = text.strip().lower()
        tasks = self.list()
        for matches in (
            [t for t in tasks if wanted in (t.name.lower(), t.id)],
            [t for t in tasks if wanted and t.name.lower().startswith(wanted)],
            [t for t in tasks if wanted and wanted in t.name.lower()],
        ):
            if len(matches) == 1:
                return matches[0]
            if matches:
                names = ", ".join(t.name for t in matches)
                raise ScheduleError(f"Several tasks are called something like {text}: {names}.")
        known = f" There are: {', '.join(t.name for t in tasks)}." if tasks else ""
        raise ScheduleError(f"There is no task called {text}.{known}")

    def save(self, task: Task, now: float) -> Task:
        """Add a task or replace one, and work out when it runs next."""
        following = next_after(task.plan, now) if task.active else None
        task = task.model_copy(
            update={
                "request": self._redact(task.request),
                "calls": tuple(self._without_keys(call) for call in task.calls),
                "next_run": following,
                "active": following is not None,
            }
        )
        if problem := self.name_problem(task.name, task.id):
            raise ScheduleError(problem)
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO tasks (id, data, active, next_run) VALUES (?, ?, ?, ?)",
                (task.id, task.model_dump_json(), task.active, task.next_run),
            )
        return task

    def _without_keys(self, call: Call) -> Call:
        def clean(value: Any) -> Any:
            if isinstance(value, str):
                return self._redact(value)
            if isinstance(value, dict):
                return {key: clean(inner) for key, inner in value.items()}
            return [clean(inner) for inner in value] if isinstance(value, list) else value

        return Call(tool=call.tool, inputs=clean(call.inputs))

    def name_problem(self, name: str, task_id: str = "") -> str | None:
        if not _NAME.fullmatch(name) or len(name) > MAX_NAME:
            return f"Use up to {MAX_NAME} letters, digits, spaces, dots and dashes."
        if any(t.name.lower() == name.lower() and t.id != task_id for t in self.list()):
            return f"There is a task called {name} already."
        return None

    def remove(self, task_id: str) -> None:
        with self._open() as db:
            db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            db.execute("DELETE FROM runs WHERE task_id = ?", (task_id,))

    # --- runs ---

    def claim(self, task: Task, now: float, status: Status = "running") -> Run | None:
        """Take the run that is due, and set the next one. None if it is not ours to run.

        That is so if another Dalal took it, if the task was changed, or if the last run of it
        still goes on.
        """
        following = next_after(task.plan, now)
        with self._open() as db:
            taken = db.execute(
                "UPDATE tasks SET next_run = ?, active = ? "
                "WHERE id = ? AND active = 1 AND next_run = ?",
                (following, following is not None, task.id, task.next_run),
            )
            if taken.rowcount != 1 or (status == "running" and _busy(db, task.id, now)):
                return None
            return _begin(db, task.id, now, status)

    def start(self, task: Task, now: float) -> Run | None:
        """Run it now, whatever the plan says. None if it is running."""
        with self._open() as db:
            return None if _busy(db, task.id, now) else _begin(db, task.id, now, "running")

    def finish(self, run_id: str, status: Status, result: str, chat: str, now: float) -> None:
        result = self._redact(result).strip()
        if len(result) > _RESULT_CHARS:
            result = result[:_RESULT_CHARS] + "\n[cut here]"
        with self._open() as db:
            db.execute(
                "UPDATE runs SET ended = ?, status = ?, result = ?, chat = ? "
                "WHERE id = ? AND status = 'running'",
                (now, status, result, chat, run_id),
            )

    def run(self, run_id: str) -> tuple[Run, Task]:
        with self._open() as db:
            row = db.execute(f"SELECT {_RUN} FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise ScheduleError("There is no such run.")
            run = _run(row)
            data = db.execute(
                "SELECT data, active, next_run FROM tasks WHERE id = ?", (run.task_id,)
            ).fetchone()
        if data is None:
            raise ScheduleError("The task was deleted.")
        return run, _task(*data)

    def runs(self, task_id: str) -> Sequence[Run]:
        """Newest first."""
        with self._open() as db:
            rows = db.execute(
                f"SELECT {_RUN} FROM runs WHERE task_id = ? ORDER BY started DESC, rowid DESC",
                (task_id,),
            ).fetchall()
        return [_run(row) for row in rows]

    def latest(self) -> dict[str, Run]:
        """The last run of each task."""
        if not self._path.exists():
            return {}
        with self._open() as db:
            rows = db.execute(f"SELECT {_RUN} FROM runs ORDER BY started, rowid").fetchall()
        return {run.task_id: run for run in map(_run, rows)}

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """One transaction that nobody else can come between."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                os.close(os.open(self._path, os.O_CREAT | os.O_WRONLY, 0o600))
            with contextlib.closing(
                sqlite3.connect(self._path, timeout=10, isolation_level=None)
            ) as db:
                db.execute("BEGIN IMMEDIATE")
                (version,) = db.execute("PRAGMA user_version").fetchone()
                if version > _VERSION:
                    raise ScheduleError(f"{self._path} was made by a newer version of dalal.")
                if version == 0:
                    db.execute(
                        "CREATE TABLE tasks (id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                        "active INTEGER NOT NULL, next_run REAL)"
                    )
                    db.execute(
                        "CREATE TABLE runs (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, "
                        "started REAL NOT NULL, ended REAL, status TEXT NOT NULL, "
                        "result TEXT NOT NULL, chat TEXT NOT NULL)"
                    )
                    db.execute(f"PRAGMA user_version = {_VERSION}")
                yield db
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise ScheduleError(f"Cannot use {self._path}: {exc}") from exc


_RUN = "id, task_id, started, ended, status, result, chat"


def _task(data: str, active: int, next_run: float | None) -> Task:
    try:
        values = json.loads(data) | {"active": bool(active), "next_run": next_run}
        return Task.model_validate(values)
    except (ValueError, ValidationError) as exc:
        raise ScheduleError("A scheduled task is damaged and cannot be read.") from exc


def _run(row: tuple[object, ...]) -> Run:
    return Run.model_validate(dict(zip(_RUN.split(", "), row, strict=True)))


def _busy(db: sqlite3.Connection, task_id: str, now: float) -> bool:
    rows = db.execute(
        f"SELECT {_RUN} FROM runs WHERE task_id = ? AND status = 'running'", (task_id,)
    ).fetchall()
    return any(_run(row).is_running(now) for row in rows)


def _begin(db: sqlite3.Connection, task_id: str, now: float, status: Status) -> Run:
    ended = None if status == "running" else now
    run = Run(id=uuid.uuid4().hex, task_id=task_id, started=now, ended=ended, status=status)
    db.execute(
        f"INSERT INTO runs ({_RUN}) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run.id, run.task_id, run.started, run.ended, run.status, run.result, run.chat),
    )
    db.execute(
        "DELETE FROM runs WHERE task_id = ? AND id NOT IN "
        "(SELECT id FROM runs WHERE task_id = ? ORDER BY started DESC, rowid DESC LIMIT ?)",
        (task_id, task_id, KEPT_RUNS),
    )
    return run
