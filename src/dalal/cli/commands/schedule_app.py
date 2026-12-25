"""`dalal scheduler`: scheduled tasks without a chat."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.text import Text

from dalal.cli.animations import busy, no_echo
from dalal.cli.commands.scheduler import Planner, ToolList
from dalal.cli.prompts import Cancelled, TerminalPrompts, show_heading
from dalal.cli.render import safe_text
from dalal.cli.schedule_view import SECONDS, board, result_panel, state_text
from dalal.cli.startup import (
    browser_tools,
    can_animate,
    config_path,
    fail,
    installed_plugins,
    make_console,
    task_store,
)
from dalal.cli.theme import Glyphs, Palette, pick_glyphs, pick_palette
from dalal.mcp.manager import McpManager
from dalal.plugins.loader import Plugins
from dalal.plugins.tools import PluginTools
from dalal.research.tool import research_spec
from dalal.scheduler.runner import TICK, Runner
from dalal.scheduler.store import Run, ScheduleError, Task
from dalal.scheduler.when import describe, moment_text
from dalal.storage import config as cfg
from dalal.tools import builtin_tools

scheduler_app = typer.Typer(help="Plan tasks for later, and run them.")
_FRAMES = 8

NoAnim = Annotated[bool, typer.Option("--no-anim", help="Turn animation off.")]


@scheduler_app.callback(invoke_without_command=True)
def scheduler(context: typer.Context, no_anim: NoAnim = False) -> None:
    """Without a command: a menu to add, see and change tasks."""
    if context.invoked_subcommand is None:
        _with_planner(lambda planner: planner.menu(), animate=not no_anim)


@scheduler_app.command("list")
def list_tasks() -> None:
    """List the tasks, for scripts too."""
    console = make_console()
    try:
        tasks, latest, now = task_store().list(), task_store().latest(), time.time()
    except ScheduleError as exc:
        raise fail(str(exc)) from exc
    if not tasks:
        console.print("Nothing is scheduled.", style="muted")
    for task in tasks:
        state = state_text(task, latest.get(task.id), now)
        due = f" ({moment_text(task.next_run)})" if task.next_run else ""
        line = f"{task.name}: {describe(task.plan)}, {state}{due}"
        console.print(safe_text(line), markup=False, soft_wrap=True)


@scheduler_app.command("add")
def add(
    text: Annotated[
        list[str] | None, typer.Argument(help="Such as: every day at 9 summarise the news")
    ] = None,
    no_anim: NoAnim = False,
) -> None:
    """Plan a task. Asks for what is missing."""
    _with_planner(lambda planner: planner.add(" ".join(text or [])), animate=not no_anim)


@scheduler_app.command("run")
def run(no_anim: NoAnim = False) -> None:
    """Keep running tasks when they are due, without a chat, until Ctrl+C."""
    console, palette, glyphs = _look()
    animate = can_animate(console, not no_anim)
    station = _Station(console, palette, glyphs, animate=animate)
    try:
        asyncio.run(station.run())
    except ScheduleError as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.print("Stopped. Tasks that are running go on to their end.", style="muted")


@scheduler_app.command("exec", hidden=True)
def execute(run_id: str) -> None:
    """Do one run that a chat or `run` has started."""
    from dalal.cli.scheduled import run_task

    try:
        status = asyncio.run(run_task(task_store(), run_id))
    except ScheduleError as exc:
        raise fail(str(exc)) from exc
    raise typer.Exit(0 if status == "done" else 1)


def _look() -> tuple[Console, Palette, Glyphs]:
    try:
        theme = cfg.read_config(config_path()).get("theme") or "auto"
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    console = make_console(theme)
    palette = pick_palette(theme, os.environ)
    console.push_theme(palette.rich())
    return console, palette, pick_glyphs(console.encoding)


def _with_planner(work: Callable[[Planner], Awaitable[None]], *, animate: bool) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise fail("This asks questions, so it needs a terminal. See also `dalal scheduler list`.")
    console, palette, glyphs = _look()
    animate = can_animate(console, animate)
    plugins = installed_plugins(console)

    async def start() -> None:
        listener = _Station(console, palette, glyphs, animate=False)
        mcp = McpManager(Path.cwd().resolve(), os.environ)
        look = (console, palette, glyphs)
        try:
            await work(_planner(*look, listener.runner, plugins, mcp, animate=animate))
        finally:
            await mcp.close()

    try:
        asyncio.run(start())
    except (ScheduleError, cfg.ConfigError) as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


def _planner(
    console: Console,
    palette: Palette,
    glyphs: Glyphs,
    runner: Runner,
    plugins: Plugins,
    mcp: McpManager,
    *,
    animate: bool,
) -> Planner:
    """Starts the user's servers in `mcp` when their tools are needed. The caller closes it."""
    folder = Path.cwd().resolve()

    async def tools() -> ToolList:
        web = browser_tools()
        single = [
            *await builtin_tools(folder).list_tools(),
            *await web.list_tools(),
            *([research_spec()] if web.on else []),
            *await PluginTools(plugins.tools).list_tools(),
        ]
        saved = cfg.merge(cfg.read_config(config_path()))
        single = [spec for spec in single if spec.name not in saved.disabled_tools]
        servers = saved.extensions
        on = {name: server for name, server in servers.items() if server.enabled}
        if on and not mcp.known:
            with busy(console, palette, glyphs, "Starting MCP servers", animate=animate):
                await mcp.start(on)
        return ToolList(single, {name: await mcp.tools_of(name) for name in on})

    return Planner(
        console,
        TerminalPrompts(console, lambda: palette, glyphs, animate=animate),
        runner,
        folder,
        look=lambda: (palette, glyphs),
        tools=tools,
        animate=animate,
    )


class _Station:
    """The screen of `dalal scheduler run`. Implements Listener."""

    def __init__(
        self, console: Console, palette: Palette, glyphs: Glyphs, *, animate: bool
    ) -> None:
        self._console, self._palette, self._glyphs = console, palette, glyphs
        self._animate = animate
        self._latest: dict[str, Run] = {}
        self._began = time.monotonic()
        self.runner = Runner(task_store(), self)

    async def run(self) -> None:
        look = (self._console, self._palette, self._glyphs)
        show_heading(*look, "SCHEDULER", animate=self._animate)
        if sys.stdin.isatty() and self._console.is_terminal:
            plugins, mcp = Plugins(), McpManager(Path.cwd(), os.environ)
            await _planner(*look, self.runner, plugins, mcp, animate=self._animate).offer_missed()
        if not self._animate:
            self._console.print("Running tasks when they are due. Ctrl+C stops.", style="muted")
            await self.runner.run()
            return
        self._began = time.monotonic()
        live = Live(
            console=self._console,
            get_renderable=self._view,
            refresh_per_second=_FRAMES,
            transient=True,
        )
        with no_echo(), live:
            await asyncio.gather(self.runner.run(), self._refresh())

    async def _refresh(self) -> None:
        while True:
            with contextlib.suppress(ScheduleError):  # the runner tells about it
                self._latest = await asyncio.to_thread(self.runner.store.latest)
            await asyncio.sleep(TICK)

    def _view(self) -> RenderableType:
        elapsed = time.monotonic() - self._began
        tasks = self.runner.tasks
        hint = Text(f"\n  Tasks run while this is open {self._glyphs.dot} Ctrl+C stops", "muted")
        if not tasks:
            hint = Text("  Nothing is scheduled yet. Add a task with dalal scheduler add", "muted")
        room = max(1, (self._console.height - 8) // 2)
        return Group(
            board(
                *(self._palette, self._glyphs, tasks[:room], self._latest, self.runner.clock()),
                width=self._console.width,
                done=min(1.0, elapsed / SECONDS),
                elapsed=elapsed,
            ),
            hint,
        )

    # --- implements Listener ---

    def started(self, task: Task) -> None:
        self._line(f"{self._glyphs.on} {task.name} started", "primary")

    def finished(self, task: Task, run: Run) -> None:
        self._console.print(result_panel(self._palette, self._glyphs, task, run))

    def missed(self, task: Task) -> None:
        self._line(f"{self._glyphs.off} {task.name} was missed", "warning")

    def failed(self, problem: str) -> None:
        self._line(f"{self._glyphs.cross} {problem}", "error")

    def _line(self, text: str, style: str) -> None:
        now = moment_text(self.runner.clock())
        self._console.print(Text.assemble((f"  {now}  ", "muted"), (safe_text(text), style)))
