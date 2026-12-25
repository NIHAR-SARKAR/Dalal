"""Starts tasks when they are due, each in a process of its own.

A task goes on when the chat that started it is closed, works in its own folder, and cannot
disturb the chat. It writes its result to the store itself.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dalal.scheduler.store import GRACE, TIME_LIMIT, Run, ScheduleError, Task, TaskStore
from dalal.tools.shell import clean_env

TICK = 1.0
AT_ONCE = 3
"""Tasks that may run at the same time. Others wait for their turn."""


class Listener(Protocol):
    """What a front end shows."""

    def started(self, task: Task) -> None: ...
    def finished(self, task: Task, run: Run) -> None: ...
    def missed(self, task: Task) -> None: ...
    def failed(self, problem: str) -> None:
        """The scheduler itself has a problem."""
        ...


class Process(Protocol):
    def poll(self) -> int | None: ...


@dataclass
class Working:
    task: Task
    run: Run
    process: Process


def own_command(*args: str) -> list[str]:
    """How to start this same Dalal, installed or as the packaged program."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    # -P: a file called dalal.py in the working folder must not be taken for this program.
    return [sys.executable, "-P", "-m", "dalal", *args]


def command(run_id: str) -> list[str]:
    """How to start one run."""
    return own_command("scheduler", "exec", run_id)


def launch(argv: Sequence[str], folder: Path) -> Process:
    flags = 0
    if sys.platform == "win32":
        # Its own hidden console, so that closing this window does not stop it.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        argv,
        cwd=folder,
        env=clean_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        creationflags=flags,
    )


class Runner:
    def __init__(
        self,
        store: TaskStore,
        listener: Listener,
        *,
        launch: Callable[[Sequence[str], Path], Process] = launch,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.listener = listener
        self.clock = clock
        self.tasks: list[Task] = []
        """As they were at the last look."""
        self.working: list[Working] = []
        self._launch = launch
        self._problem = ""

    async def run(self) -> None:
        """Look for due tasks until cancelled. Tasks that were started go on after that."""
        while True:
            await self.tick()
            await asyncio.sleep(TICK)

    async def tick(self) -> None:
        try:
            await self._collect()
            self.tasks = await asyncio.to_thread(self.store.list)
            now = self.clock()
            for task in self.tasks:
                if task.next_run is None or task.next_run > now:
                    continue
                if now - task.next_run > GRACE:
                    if await asyncio.to_thread(self.store.claim, task, now, "missed"):
                        self.listener.missed(task)
                elif len(self.working) < AT_ONCE:
                    run = await asyncio.to_thread(self.store.claim, task, now)
                    if run is not None:
                        self._begin(task, run)
            self._problem = ""
        except ScheduleError as exc:
            if str(exc) != self._problem:  # say it once, not every second
                self._problem = str(exc)
                self.listener.failed(self._problem)

    def due_long_ago(self) -> list[Task]:
        """Tasks whose time passed while no Dalal was open."""
        now = self.clock()
        return [t for t in self.store.list() if t.next_run is not None and now - t.next_run > GRACE]

    def skip(self, task: Task) -> None:
        self.store.claim(task, self.clock(), "missed")

    def start(self, task: Task) -> bool:
        """Run it now. False if it is running already."""
        run = self.store.start(task, self.clock())
        if run is not None:
            self._begin(task, run)
        return run is not None

    def _begin(self, task: Task, run: Run) -> None:
        try:
            process = self._launch(command(run.id), Path(task.folder))
        except OSError as exc:
            problem = f"It could not start in {task.folder}: {exc}"
            self.store.finish(run.id, "failed", problem, "", self.clock())
            self.listener.finished(task, self.store.run(run.id)[0])
            return
        self.working.append(Working(task, run, process))
        self.listener.started(task)

    async def _collect(self) -> None:
        """Tell about tasks that ended."""
        for work in list(self.working):
            code = work.process.poll()
            if code is None and self.clock() - work.run.started < TIME_LIMIT + GRACE:
                continue
            self.working.remove(work)
            # Changes nothing if the process has written its result, as it should have.
            await asyncio.to_thread(
                self.store.finish,
                *(work.run.id, "failed", f"It stopped unexpectedly (code {code}).", ""),
                self.clock(),
            )
            try:
                run, _ = await asyncio.to_thread(self.store.run, work.run.id)
            except ScheduleError:
                continue  # deleted meanwhile
            self.listener.finished(work.task, run)
