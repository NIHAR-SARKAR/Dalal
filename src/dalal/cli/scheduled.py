"""Runs one scheduled task to its end and stores what it said. `dalal scheduler exec`."""

from __future__ import annotations

import asyncio
import io
import time
from collections.abc import Callable
from datetime import datetime

from rich.console import Console

from dalal.cli.headless import run_once
from dalal.cli.mentions import NOTE
from dalal.cli.render import safe_text
from dalal.cli.startup import Runtime, installed_plugins, prepare
from dalal.cli.theme import DARK
from dalal.core.context import Session
from dalal.core.permissions import Mode, PermissionPolicy
from dalal.scheduler.permission import Chosen
from dalal.scheduler.store import TIME_LIMIT, Status, Task, TaskStore

_PROBLEM_CHARS = 2_000


async def run_task(
    store: TaskStore,
    run_id: str,
    *,
    clock: Callable[[], float] = time.time,
    seconds: float = TIME_LIMIT,
) -> Status:
    """Never raises for a problem with the task: the result says what went wrong."""
    _, task = store.run(run_id)
    progress = Console(file=io.StringIO(), width=200, theme=DARK.rich())
    session, chosen = Session(), Chosen(task.tools)
    redact: Callable[[str], str] = str
    status: Status = "failed"
    problem = ""
    try:
        async with asyncio.timeout(seconds):
            plugins = installed_plugins(progress)
            runtime = await prepare(
                progress, {}, ask=None, plugins=plugins, wants_server=chosen.uses_server
            )
            redact = runtime.redact
            try:
                if await _ask(runtime, task, session, chosen, progress, clock()):
                    status = "done"
            finally:
                await runtime.mcp.close()
    except TimeoutError:
        problem = f"It was stopped after {seconds / 60:.0f} minutes."
    except Exception as exc:  # whatever happens, the user has to be told
        problem = str(exc) or type(exc).__name__
    answer = next(
        (m.text for m in reversed(session.messages) if m.role == "assistant" and m.text.strip()), ""
    )
    if status == "failed":
        said = progress.file.getvalue() if isinstance(progress.file, io.StringIO) else ""
        problem = problem or said.strip()[-_PROBLEM_CHARS:] or "It did not finish."
        answer = "\n\n".join(filter(None, [safe_text(problem), answer]))
    if chosen.refused:
        answer += f"\n\nRefused, because you did not allow it: {', '.join(chosen.refused)}"
    chat = session.id if session.messages else ""
    store.finish(run_id, status, redact(answer), chat, clock())
    return status


async def _ask(
    runtime: Runtime, task: Task, session: Session, chosen: Chosen, progress: Console, now: float
) -> bool:
    here = datetime.fromtimestamp(now)
    note = (
        f'{NOTE}this is the scheduled task "{task.name}". It is {here:%A, %Y-%m-%d %H:%M}. '
        "Do it now. Nobody is there to answer, so do not ask questions. "
        "End with a short result for the user.)"
    )
    return await run_once(
        runtime,
        f"{task.request}\n\n{note}",
        as_json=False,
        write=lambda text: None,
        console=progress,
        session=session,
        tools=chosen.only(runtime.tools),
        approver=chosen,
        policy=PermissionPolicy(Mode.APPROVE),  # so that every call is checked against the choice
    )
