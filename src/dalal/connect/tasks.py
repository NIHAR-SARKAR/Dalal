"""The scheduled tasks that a person in a chat app may see and change.

The owner sees all of them, also those made in the terminal. Others see only their own.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from dalal.connect.models import Address
from dalal.core.ports import Risk
from dalal.core.text import safe_text
from dalal.scheduler.store import MAX_NAME, ScheduleError, Task
from dalal.scheduler.when import Plan, describe, moment_text, read_when

if TYPE_CHECKING:
    from dalal.connect.conversations import Conversations

READING = ("read_file", "list_dir", "search", "web_search", "web_open")
"""What a task gets if nobody names tools, and all that somebody else than the owner may give it."""
MOST = 20
_CLIP = 300


class Tasks:
    """The tasks as one person sees them. Everything raises ScheduleError, fit to be shown."""

    def __init__(self, desk: Conversations, who: Address) -> None:
        self._desk, self._who = desk, who
        self._store = desk.backend.tasks
        self.is_owner = desk.access.is_owner(who)

    def all(self) -> list[Task]:
        tasks = self._store.list()
        if self.is_owner:
            return tasks
        links = self._desk.store.tasks()
        return [t for t in tasks if t.id in links and links[t.id][0] == self._who]

    def rows(self) -> list[str]:
        now, latest = time.time(), self._store.latest()
        rows = []
        for task in self.all():
            last = latest.get(task.id)
            if last is not None and last.is_running(now):
                state = "running now"
            elif task.active and task.next_run is not None:
                state = f"next {moment_text(task.next_run)}"
            else:
                state = "finished" if task.finished(now) else "off"
            if last is not None and last.status in ("failed", "missed"):
                state += f", last run {last.status}"
            rows.append(f"{task.name}: {describe(task.plan)}, {state}. {_clip(task.summary)}")
        return rows

    def find(self, name: str) -> Task:
        wanted, tasks = name.strip().lower(), self.all()
        for fitting in (
            [t for t in tasks if wanted in (t.name.lower(), t.id)],
            [t for t in tasks if wanted and wanted in t.name.lower()],
        ):
            if len(fitting) == 1:
                return fitting[0]
        names = ", ".join(t.name for t in tasks)
        there = f"Say which one: {names}." if names else "There are none."
        raise ScheduleError(f"I found no single task called {name!r}. {there}")

    def draft(self, request: str, when: str = "", name: str = "") -> Task:
        """A new task that only reads. It is not saved."""
        if len(self.all()) >= MOST and not self.is_owner:
            raise ScheduleError(f"You have {MOST} tasks already. Delete one first.")
        reading = read_when(when or request, time.time())
        if when:
            plan = self.plan(when)
        elif reading.problem:
            raise ScheduleError(f"That time does not work: {reading.problem}")
        elif reading.plan is None:
            raise ScheduleError(
                "Say when, such as: every day at 9, in 20 minutes, 2027-01-31 14:00."
            )
        else:
            plan, request = reading.plan, reading.rest
        if not request.strip():
            raise ScheduleError("Say what to do then.")
        off = self._desk.backend.settings.disabled_tools
        return Task(
            name=self._free_name(name or request),
            request=request.strip(),
            plan=plan,
            tools=tuple(t for t in READING if t not in off),
            folder=str(self._desk.backend.folder),
            created=time.time(),
        )

    @staticmethod
    def plan(words: str) -> Plan:
        reading = read_when(words, time.time())
        if reading.problem:
            raise ScheduleError(f"That time does not work: {reading.problem}")
        if reading.plan is None:
            raise ScheduleError(f"I do not understand the time {words!r}. Ask the user for it.")
        return reading.plan

    def tools(self, wanted: Sequence[str], known: Mapping[str, Risk]) -> tuple[str, ...]:
        """Tools for a task by name. A server stands for all of its tools."""
        servers = {name.partition("__")[0] for name in known if "__" in name}
        full = [f"{t}__*" if t in servers else t for t in dict.fromkeys(wanted)]
        unknown = [
            t for t in full if t not in known and not (t.endswith("__*") and t[:-3] in servers)
        ]
        if unknown:
            raise ScheduleError(f"There is no tool {', '.join(unknown)} that a task could use.")
        if not self.is_owner and (more := [t for t in full if t not in READING]):
            raise ScheduleError(f"Only the owner may give a task {', '.join(more)}.")
        return tuple(full)

    def add(self, task: Task) -> Task:
        saved = self._store.save(task, time.time())
        if saved.next_run is None:
            self._store.remove(saved.id)
            raise ScheduleError("That time has passed. Choose another one.")
        self._desk.store.link_task(saved.id, self._who)
        self._desk.audit.add("task planned", self._who, task=saved.name)
        return saved

    def change(self, id: str, **changes: object) -> Task:
        """Change a task as it is now, which may differ from what it was when it was shown."""
        task = next((t for t in self.all() if t.id == id), None)
        if task is None:
            raise ScheduleError("That task is gone.")
        saved = self._store.save(task.model_copy(update=changes), time.time())
        if changes.get("active") and not saved.active:
            raise ScheduleError(f"The time of {saved.name} has passed. Give it a new one.")
        self._desk.audit.add("task changed", self._who, task=saved.name)
        return saved

    def delete(self, task: Task) -> None:
        self._store.remove(task.id)
        self._desk.store.unlink_task(task.id)
        self._desk.audit.add("task deleted", self._who, task=task.name)

    def _free_name(self, text: str) -> str:
        words = re.sub(r"[^\w -]", " ", text).split()
        base = " ".join(words)[: MAX_NAME - 4].strip(" -_.") or "task"
        name, number = base, 2
        while self._store.name_problem(name) is not None:
            name, number = f"{base} {number}", number + 1
            if number > 99:
                raise ScheduleError("I found no name for this task. Use other words.")
        return name


def _clip(text: str) -> str:
    text = " ".join(safe_text(text).split())
    return text if len(text) <= _CLIP else f"{text[:_CLIP]}..."
