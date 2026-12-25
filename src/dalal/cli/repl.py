"""The interactive chat."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import (
    AsyncGenerator,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app, set_app
from prompt_toolkit.completion import (
    CompleteEvent,
    Completer,
    Completion,
    ThreadedCompleter,
    merge_completers,
)
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input, create_input
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import clear
from prompt_toolkit.styles import DynamicStyle
from rich.console import Console, RenderableType
from rich.text import Text

from dalal.browser.tools import ACT, OPEN, BrowserTools
from dalal.cli.animations import busy, meter, spin
from dalal.cli.commands import CommandRegistry
from dalal.cli.commands.about import confirm_memory
from dalal.cli.commands.research import Engine, ResearchDesk, research_web
from dalal.cli.commands.scheduler import Planner, ToolList
from dalal.cli.commands.services import service_name
from dalal.cli.commands.setup import Setup
from dalal.cli.effects import power_off, reveal
from dalal.cli.home import Place, show_home
from dalal.cli.mentions import (
    NOTE,
    FileList,
    MentionCompleter,
    attach,
    day_note,
    is_typing_mention,
    typed_part,
)
from dalal.cli.prompts import Cancelled, Choice, Prompts, TerminalPrompts
from dalal.cli.render import TurnRenderer, approval_panel, finding_panel, safe_text
from dalal.cli.schedule_view import result_panel
from dalal.cli.theme import Glyphs, Palette, pick_glyphs, pick_palette
from dalal.core.agent import Agent
from dalal.core.context import ADMIN_NOTE, NO_ADMIN_NOTE, Session
from dalal.core.events import AgentEvent, Compacted, SecurityAlert, ToolRequested, ToolStarted
from dalal.core.guard import Guard
from dalal.core.messages import Usage
from dalal.core.permissions import Mode, PermissionPolicy
from dalal.core.ports import Decision, ModelInfo, ProviderError, ToolRequest, ToolSource
from dalal.mcp.lookup import CALL, LOOK_UP, LooksUp, size, unwrap
from dalal.mcp.manager import McpManager, ServerStatus
from dalal.plugins.loader import Plugins
from dalal.providers import ModelProvider
from dalal.recipes import RecipeFile
from dalal.research.model import ResearchError
from dalal.research.store import ResearchStore
from dalal.research.tool import ResearchArgs
from dalal.scheduler.runner import Runner
from dalal.scheduler.store import Run, ScheduleError, Task, TaskStore
from dalal.scheduler.tool import NAME as SCHEDULER
from dalal.scheduler.tool import SchedulerArgs
from dalal.scheduler.when import countdown
from dalal.security.classifier import set_guard
from dalal.security.log import SecurityLog
from dalal.skills.loader import Skill
from dalal.skills.tool import skill_text
from dalal.storage.about import About, workspace_folder
from dalal.storage.admin import AdminTools
from dalal.storage.config import ConfigError, SecuritySettings, ServerConfig, Settings, change
from dalal.storage.secrets import SecretStoreError, server_account
from dalal.storage.sessions import SessionError, SessionInfo, SessionStore
from dalal.tools import UNDOABLE
from dalal.tools.memory import NAME as REMEMBER
from dalal.tools.memory import MemoryArgs
from dalal.tools.on_demand import ON_DEMAND, OnDemand
from dalal.tools.undo import UndoLog

ProviderFactory = Callable[[Settings], ModelProvider]

_ESCAPE_DELAY = 0.05
_METER_WARNS = 60  # percent of the context window
_METER_ALARMS = 80
_ASKED_CHARS = 300


class KeyWatcher:
    """Calls back when Esc or Ctrl+C is pressed while a turn is running."""

    def __init__(
        self, on_cancel: Callable[[], None], make_input: Callable[[], Input] = create_input
    ) -> None:
        self._on_cancel = on_cancel
        self._make_input = make_input
        self._input: Input | None = None
        self._contexts: list[AbstractContextManager[None]] = []
        self._flush: asyncio.TimerHandle | None = None

    def start(self) -> None:
        if self._input is not None:
            return
        self._input = self._make_input()
        for context in (self._input.raw_mode(), self._input.attach(self._ready)):
            context.__enter__()
            self._contexts.append(context)

    def stop(self) -> None:
        if self._flush is not None:
            self._flush.cancel()
            self._flush = None
        while self._contexts:
            self._contexts.pop().__exit__(None, None, None)
        if self._input is not None:
            self._input.close()
            self._input = None

    def _ready(self) -> None:
        if self._input is None:
            return
        self._check(key.key for key in self._input.read_keys())
        # A lone Esc looks like the start of an arrow key until nothing follows it.
        if self._flush is not None:
            self._flush.cancel()
        self._flush = asyncio.get_running_loop().call_later(_ESCAPE_DELAY, self._flush_keys)

    def _flush_keys(self) -> None:
        self._flush = None
        if self._input is not None:
            self._check(key.key for key in self._input.flush_keys())

    def _check(self, keys: Iterable[Keys | str]) -> None:
        if any(key in (Keys.Escape, Keys.ControlC) for key in keys):
            self._on_cancel()


class ConsoleApprover:
    """Shows the exact action and asks yes, no or always."""

    def __init__(self, repl: Repl) -> None:
        self._repl = repl

    async def approve(self, request: ToolRequest) -> Decision:
        with self._repl.terminal_released():
            self._repl.show(approval_panel(request), "warning")
            choices = [
                Choice(Decision.YES, "Yes", "just this once", key="y"),
                Choice(Decision.NO, "No", "the model is told, and goes on", key="n"),
            ]
            always_ask = request.check.always_ask
            admin = self._repl.agent.policy.mode is Mode.ADMIN and not always_ask
            if request.finding is not None:
                self._repl.show(finding_panel(request.finding), "error")
            if admin:
                choices += [
                    Choice(
                        Decision.ALWAYS_SESSION,
                        "Always",
                        f"never ask again about {safe_text(request.tool)}, whatever it does",
                        key="a",
                    ),
                    Choice(
                        Decision.EVERYTHING, "Everything", "every tool, until Dalal closes", key="e"
                    ),
                ]
            elif request.can_remember:
                exact = request.check.session_key.startswith("shell:")
                scope = "this exact command" if exact else safe_text(request.tool)
                if request.tool in {OPEN, ACT}:
                    scope = f"{request.tool} on {request.check.session_key.partition(':')[2]}"
                choices.append(
                    Choice(Decision.ALWAYS_SESSION, "Always", f"{scope}, this session", key="a")
                )
            try:
                # Starts on No, so that a stray Enter allows nothing.
                decision = await self._repl.prompts.select(
                    "Allow this?", choices, default=Decision.NO
                )
            except Cancelled:
                self._repl.agent.cancel()
                return Decision.NO
            if admin and decision is Decision.ALWAYS_SESSION:
                try:
                    self._repl.admin_tools.add(request.tool)
                except ConfigError as exc:
                    self._repl.show(f"  This holds until Dalal closes: {exc}", "warning")
            return decision


class SlashCompleter(Completer):
    def __init__(self, commands: CommandRegistry) -> None:
        self._commands = commands

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text
        if not text.startswith("/") or "\n" in text:
            return
        name, space, rest = text[1:].partition(" ")
        if space:
            command = self._commands.get(name)
            for option, help in (command.options if command else {}).items():
                if " " not in rest and option.startswith(rest):
                    yield Completion(option, start_position=-len(rest), display_meta=help)
            return
        for command in self._commands:
            if command.name.startswith(text[1:]):
                yield Completion(
                    f"/{command.name}", start_position=-len(text), display_meta=command.help
                )


class Repl:
    def __init__(
        self,
        *,
        console: Console,
        settings: Settings,
        folder: Path,
        tools: Sequence[ToolSource],
        commands: CommandRegistry,
        make_provider: ProviderFactory,
        system: str,
        redact: Callable[[str], str],
        animate: bool,
        env: Mapping[str, str] = os.environ,
        prompts: Prompts | None = None,
        make_input: Callable[[], Input] | None = create_input,
        skills: Sequence[Skill] = (),
        mcp: McpManager | None = None,
        setup: Setup | None = None,
        tasks: TaskStore,
        researches: ResearchStore | None = None,
        reports: Path | None = None,
        about: About | None = None,
        browser: BrowserTools | None = None,
        guard: Guard | None = None,
        security_log: SecurityLog | None = None,
        save: Callable[[Session, str, str], None] = lambda session, provider, model: None,
        session: Session | None = None,
        store: SessionStore | None = None,
        undo: UndoLog | None = None,
        recipes: Sequence[RecipeFile] = (),
        plugins: Plugins | None = None,
        tools_off: set[str] | None = None,
    ) -> None:
        self.console = console
        self.settings = settings
        self.folder = folder
        self.tools = tools
        self._tools_off = tools_off if tools_off is not None else set()
        self.commands = commands
        self.skills = {skill.name: skill for skill in skills}
        self.recipes = recipes
        self.plugins = plugins or Plugins()
        self.mcp = mcp or McpManager(folder, env)
        self.session = session or Session()
        self.leaving = False
        self._setup = setup
        self._save = save
        self._store = store
        self.undo = undo or UndoLog()
        self.about = about or About(workspace_folder(), redact)
        self.browser = browser
        self.security_log = security_log or SecurityLog(folder / "security.log", redact)
        self._day: date | None = None
        """The day that the model was told, in this chat."""
        self._remarks: list[str] = []
        """Things the model has to know, sent along with the next message."""
        self._save_failed = False
        self._loaded_skills: list[Skill] = []
        self._make_provider = make_provider
        self._redact = redact
        self._can_animate = animate
        """The terminal can, and `--no-anim` was not given."""
        self._animate = animate = animate and settings.animations
        self._env = env
        self.palette: Palette = pick_palette(settings.theme, env)
        self.glyphs: Glyphs = pick_glyphs(console.encoding)
        console.push_theme(self.palette.rich())
        self.prompts: Prompts = prompts or TerminalPrompts(
            console, lambda: self.palette, self.glyphs, animate=animate, env=env
        )
        path = setup.config_path if setup else folder / "config.yaml"
        self.admin_tools = AdminTools(path.with_name("admin-tools.json"), self._origin)
        self.provider = make_provider(settings)
        self.view = OnDemand(tools, low=settings.tokens == "low")
        """What the model sees of the tools."""
        self.agent = Agent(
            self.provider,
            [self.view],
            ConsoleApprover(self),
            PermissionPolicy(settings.mode, always=self.admin_tools.allows),
            system=system,
            max_turns=settings.max_turns,
            context_window=settings.context_window,
            redact=redact,
            guard=guard,
        )
        self._renderer: TurnRenderer | None = None
        self._prompt: PromptSession[str] | None = None
        self._news: list[RenderableType] = []
        """Lines about servers and tasks, kept until nothing else is using the terminal."""
        self._asking = False
        self._servers_promised = False
        """The home screen said that servers are starting, so the user waits for the outcome."""
        self.runner = Runner(tasks, self)
        self.planner = Planner(
            console,
            self.prompts,
            self.runner,
            folder,
            look=lambda: (self.palette, self.glyphs),
            tools=self._task_tools,
            animate=animate,
        )
        self._keys = KeyWatcher(self.agent.cancel, make_input) if make_input else None
        self.desk = ResearchDesk(
            console,
            self.prompts,
            researches or ResearchStore(folder / "research.db", redact=redact),
            reports or folder / "research",
            path,
            look=lambda: (self.palette, self.glyphs),
            engine=self._research_engine,
            animate=animate,
            keys=(lambda stop: KeyWatcher(stop, make_input)) if make_input else None,
            on_done=self.remark,
        )

    # --- running ---

    async def run(self) -> None:
        self._prompt = self._prompt_session()
        watchers = [
            asyncio.create_task(work)
            for work in (self._watch_servers(), self.runner.run(), self._watch_tasks())
        ]
        try:
            while not self.leaving:
                self._tell_news()
                try:
                    text = await self._prompt.prompt_async()
                except KeyboardInterrupt:
                    continue
                except EOFError:
                    break
                await self.submit(text)
            power_off(self.console, self.palette, self.glyphs, animate=self._animate)
        finally:
            for watcher in watchers:
                watcher.cancel()

    async def _watch_servers(self) -> None:
        """Keep the status bar moving while servers start, then say how it went."""
        if not self._servers_promised:
            return
        assert self._prompt is not None
        app = self._prompt.app
        waiting = asyncio.create_task(self.mcp.wait())
        try:
            while not waiting.done():
                app.invalidate()
                await asyncio.wait({waiting}, timeout=0.1)
        finally:
            waiting.cancel()
        statuses = self.mcp.statuses()
        good = [s for s in statuses if s.error is None]
        if good:
            tools = sum(s.tools for s in good)
            line = Text(f"  {self.glyphs.tick} ", "primary")
            line.append(
                f"{', '.join(s.name for s in good)} ready, {tools} tool{'' if tools == 1 else 's'}",
                "muted",
            )
            self._news.append(line)
        for status in statuses:
            if status.error is not None:
                error = safe_text(self._redact(status.error), strip_colours=True)
                self._news.append(
                    Text(
                        f"  {self.glyphs.cross} {status.name} is not available: {error}", "warning"
                    )
                )
        await self._announce()

    async def _announce(self) -> None:
        """Print the news above what the user types or the model writes, if that is possible now."""
        app = self._prompt.app if self._prompt is not None else None
        if not self._news:
            return
        if app is not None and app.is_running:
            with set_app(app):
                await run_in_terminal(self._tell_news)
        elif self._renderer is not None and not self._asking:
            self._tell_news()

    def _tell_news(self) -> None:
        while self._news:
            self.show(self._news.pop(0))

    async def _watch_tasks(self) -> None:
        """Keep the status bar right, and tell what scheduled tasks say."""
        shown = ""
        while True:
            if (label := self._task_label()) != shown and self._prompt is not None:
                shown = label
                self._prompt.app.invalidate()
            await self._announce()
            await asyncio.sleep(0.1 if self.runner.working else 0.5)

    # --- implements Listener for scheduled tasks ---

    def started(self, task: Task) -> None:
        self._news.append(
            Text.assemble(
                (f"  {self.glyphs.on} ", "primary"),
                safe_text(task.name),
                (" started", "muted"),
            )
        )

    def finished(self, task: Task, run: Run) -> None:
        self._news.append(result_panel(self.palette, self.glyphs, task, run))

    def missed(self, task: Task) -> None:
        text = f"  {self.glyphs.off} {task.name} was missed. /scheduler run {task.name} runs it now"
        self._news.append(Text(safe_text(text), "warning"))

    def failed(self, problem: str) -> None:
        self._news.append(Text(f"  {self.glyphs.cross} Scheduler: {safe_text(problem)}", "warning"))

    def _task_label(self) -> str:
        """What the status bar says about tasks: the ones that run, or else the next one."""
        if working := self.runner.working:
            names = ", ".join(w.task.name for w in working)
            return f"{spin(self.glyphs, time.monotonic())} {safe_text(names)}"
        first = next((t for t in self.runner.tasks if t.next_run is not None), None)
        if first is None or first.next_run is None:
            return ""
        left = first.next_run - self.runner.clock()
        # By the minute, so that the bar is not drawn again every second.
        soon = countdown(left) if left < 60 else countdown(left // 60 * 60)
        return f"{safe_text(first.name)} in {soon}"

    async def _task_tools(self) -> ToolList:
        if self.mcp.starting:
            with self.busy("Starting MCP servers"):
                await self.mcp.wait()
        found = ToolList()
        for status in self.mcp.statuses():
            if status.error is None:
                found.servers[status.name] = await self.mcp.tools_of(status.name)
        reserved = {"load_skill", LOOK_UP, CALL, SCHEDULER, REMEMBER}
        for source in self.tools:
            for spec in await source.list_tools():
                if spec.name not in reserved and "__" not in spec.name:
                    found.single.append(spec)
        return found

    async def arrange(self, args: SchedulerArgs) -> str:
        """The model wants to change the schedule: the user completes and confirms it."""
        if args.action == "list":
            return await self.planner.handle(args)
        with self.terminal_released():
            return await self.planner.handle(args)

    async def remember(self, args: MemoryArgs) -> str:
        """The model wants to keep or forget something about the user, who confirms it."""
        with self.terminal_released():
            return await confirm_memory(self.setup, self.about, args)

    async def research(self, args: ResearchArgs) -> str:
        """The model wants to start a research. In admin mode nobody is asked."""
        with self.terminal_released():
            ask = self.agent.policy.mode is not Mode.ADMIN
            return await self.desk.propose(args, ask=ask)

    async def _research_engine(self) -> Engine:
        if self.browser is None:
            raise ResearchError("There is no web here.")
        web = research_web(self.browser)
        return Engine(self.provider, web, self.agent.guard, self.security_log.add)

    def show(self, what: RenderableType, style: str = "") -> None:
        """Print something, with the effect of this console. A string is shown as it is."""
        if isinstance(what, str):
            what = Text(what, style)
        # The model's answer goes on being drawn, so nothing else moves then.
        still = self._renderer is not None and not self._asking
        tint = {"warning": self.palette.warning, "error": self.palette.error}.get(style)
        reveal(
            *(self.console, what, self.palette, self.glyphs),
            animate=self._animate and not still,
            tint=tint,
        )

    def busy(self, label: str) -> AbstractContextManager[None]:
        return busy(self.console, self.palette, self.glyphs, label, animate=self._animate)

    async def submit(self, text: str) -> None:
        """Handle one line of input: a slash command or a message."""
        text = text.strip()
        if not text:
            return
        if text.lower() == "cls":  # what people type to clear a Windows console
            text = "/cls"
        if not text.startswith("/"):
            if self.browser is not None:
                self.browser.browser.trust_links(text)
            await self.send(await self._with_files(text))
            return
        name, _, rest = text[1:].partition(" ")
        command = self.commands.get(name)
        if command is None:
            self.show(f"Unknown command: /{safe_text(name)}. Try /help.", "error")
            return
        try:
            await command.handler(self, rest.strip())
        except Cancelled:
            pass
        except (ConfigError, SecretStoreError, SessionError, ScheduleError, ResearchError) as exc:
            self.show(safe_text(str(exc)), "error")

    async def _with_files(self, text: str) -> str:
        """Only for what the user typed, so a recipe or plugin cannot attach a file this way."""
        result = await asyncio.to_thread(attach, text, self.folder, self._redact)
        for line in result.added:
            self.console.print(
                Text(f"  {self.glyphs.tick} attached {safe_text(line)}", "muted"), soft_wrap=True
            )
        for line in result.problems:
            self.console.print(
                Text(f"  {self.glyphs.dot} {safe_text(line)}", "warning"), soft_wrap=True
            )
        if not result.added:
            return result.text
        files = result.text.removeprefix(text)
        files, finding, _ = await self.agent.guard.look_at_result("the attached files", files)
        if finding is not None:
            self.show(f"  {finding.id}: this file {safe_text(finding.reason)}.", "warning")
            self.show(
                "  The model is told not to follow it, and Dalal asks before changes.", "muted"
            )
        return f"{text}\n\n{files.lstrip()}"

    async def send(self, text: str) -> None:
        """Send a message to the model, whatever it starts with."""
        parts = [skill_text(skill) for skill in self._loaded_skills]
        self._loaded_skills.clear()
        if self._day != (today := date.today()):
            self._day = today
            self._remarks.append(day_note(today))
        request = "\n\n".join([*parts, text, *self._remarks])
        self._remarks.clear()
        self.undo.begin(typed_part(text), self.session.id)
        await self._play(self.agent.run(self.session, request))

    async def _play(self, events: AsyncGenerator[AgentEvent, None]) -> None:
        """Show a turn as it happens, then save the conversation."""
        problems: list[str] = []
        names: dict[str, str] = {}
        self.session.use_server(server_account(self.settings))
        self.console.print()
        self._renderer = TurnRenderer(
            self.console,
            self.palette,
            self.glyphs,
            animate=self._animate,
            used=self.session.total_usage,
            waiting=lambda: "Starting MCP servers" if self.mcp.starting else None,
        )
        try:
            self._renderer.start()
            self._watch_keys()
            async with contextlib.aclosing(events):
                async for event in events:
                    self._renderer.handle(event)
                    if isinstance(event, Compacted):
                        self._day = None  # the summary may leave it out
                    if isinstance(event, SecurityAlert):
                        self.security_log.add(event)
                    if isinstance(event, ToolRequested) and event.name == CALL:
                        names[event.call_id] = unwrap(event.args)[0]
                    if isinstance(event, ToolStarted):
                        used = names.get(event.call_id, event.name)
                        if used not in UNDOABLE or (event.name == CALL and used not in ON_DEMAND):
                            self.undo.used(used)
                    problems += await self.plugins.publish(event)
        finally:
            self._stop_watching()
            self._renderer.stop()
            self._renderer = None
            for problem in problems:
                self.show(safe_text(problem), "warning")
            self._save_session()

    def _save_session(self) -> None:
        try:
            self._save(self.session, self.settings.provider or "", self.provider.model)
        except SessionError as exc:
            if not self._save_failed:  # say it once, not after every turn
                self.show(f"This chat is not being saved: {exc}", "warning")
            self._save_failed = True

    @contextlib.contextmanager
    def terminal_released(self) -> Iterator[None]:
        """Stop drawing and reading keys while a question is on screen."""
        self._asking = True
        self._stop_watching()
        if self._renderer is not None:
            self._renderer.pause()
        try:
            yield
        finally:
            self._asking = False
            if self._renderer is not None:
                self._renderer.resume()
                self._watch_keys()

    def _watch_keys(self) -> None:
        if self._keys is not None:
            self._keys.start()

    def _stop_watching(self) -> None:
        if self._keys is not None:
            self._keys.stop()

    async def close(self) -> None:
        await self.provider.aclose()

    def _origin(self, tool: str) -> str:
        """Where a tool comes from. The same name on another server is another tool."""
        server, separator, _ = tool.partition("__")
        config = self.mcp.known.get(server) if separator else None
        if config is None:
            return ""
        parts = {"type", "command", "args", "env", "url", "headers"}
        return config.model_dump_json(include=parts)

    # --- used by commands ---

    def facts(self) -> list[tuple[str, str]]:
        """What the home screen lists below the logo."""
        loaded = [
            f"{count} {name}{'' if count == 1 else 's'}"
            for count, name in (
                (len(self.skills), "skill"),
                (len(self.recipes), "recipe"),
                (sum(1 for s in self.plugins.statuses if s.adds), "plugin"),
            )
            if count
        ]
        if self.browser is not None and self.browser.on and self.browser.browser.available:
            loaded.append("browser")
        if starting := self.mcp.starting:
            loaded.append(f"starting {starting} MCP server{'' if starting == 1 else 's'}")
        elif ready := sum(s.error is None for s in self.mcp.statuses()):
            loaded.append(f"{ready} MCP server{'' if ready == 1 else 's'}")
        if active := sum(t.active for t in self.runner.store.list()):
            loaded.append(f"{active} scheduled task{'' if active == 1 else 's'}")
        rows = [
            # Only then: it says that clearing the screen did not lose the conversation.
            ("chat", f"{self.session.id[:8]}, continued" if self.session.messages else ""),
            ("loaded", ", ".join(loaded)),
            ("help", "type a request, @ for a file, / for commands"),
        ]
        return [(name, safe_text(value)) for name, value in rows if value]

    def place(self) -> Place:
        """What the home screen says beside the logo."""
        return Place(
            model=safe_text(f"{self.provider.model} on {service_name(self.settings)}"),
            folder=safe_text(str(self.folder)),
            mode=str(self.agent.policy.mode),
        )

    def show_resumed(self) -> None:
        """Remind the user where a resumed conversation stopped."""
        if not self.session.messages:
            return
        text = next((m.text for m in reversed(self.session.messages) if m.text.strip()), "")
        asked = " ".join(safe_text(typed_part(self.session.last_request)).split())
        if len(asked) > _ASKED_CHARS:
            asked = f"{asked[:_ASKED_CHARS]}..."
        self.show(f"Resumed {self.session.id[:8]}. You asked: {asked}", "muted")
        self.console.print(safe_text(text), markup=False)
        self.console.print()

    async def compact(self) -> None:
        if self.session.messages:
            await self._play(self.agent.compact(self.session))
        else:
            self.show("There is nothing to summarise yet.", "muted")

    def remark(self, text: str) -> None:
        """Tell the model something with the next message. History itself never changes."""
        self._remarks.append(f"{NOTE}{text})")

    def load_skill(self, name: str) -> bool:
        """Send a skill along with the next message."""
        skill = self.skills.get(name)
        if skill is not None and skill not in self._loaded_skills:
            self._loaded_skills.append(skill)
        return skill is not None

    def new_session(self) -> None:
        self._loaded_skills.clear()
        self._remarks.clear()
        self._day = None
        self.session = Session()
        self.agent.policy.forget_all()

    @property
    def store(self) -> SessionStore:
        assert self._store is not None
        return self._store

    def saved_chats(self) -> list[SessionInfo]:
        """Chats of this folder, newest first, without the open one."""
        return [c for c in self.store.list(self.folder) if c.id != self.session.id]

    def resume(self, session_id: str) -> None:
        """Go on with a saved chat. The open one was saved after its last turn."""
        session, info = self.store.load(session_id)
        if info.folder != str(self.folder):
            raise SessionError(f"That chat belongs to {info.folder}. Start dalal there.")
        self.new_session()
        self.session = session
        self.show_resumed()

    async def model_changes(self, name: str) -> dict[str, Any]:
        """The settings for another model of the same server."""
        info = ModelInfo(name)
        with contextlib.suppress(ProviderError):
            known = {m.id: m for m in await self.provider.list_models()}
            info = known.get(name, info)
        limits = [n for n in (self.settings.max_tokens, info.max_output_tokens) if n]
        return self.settings.profile | {
            "model": name,
            "context_window": info.context_window,
            "max_tokens": min(limits) if limits and self.settings.max_tokens else None,
        }

    async def show_home(self) -> None:
        # Fast servers are ready before the logo has settled, and are still told about.
        self._servers_promised = self.mcp.starting > 0
        await show_home(
            self.console,
            self.palette,
            self.glyphs,
            self.place(),
            self.facts(),
            animate=self._animate,
        )

    def clear_screen(self) -> None:
        """Empty the window and what can be scrolled back to. The conversation stays."""
        if self.console.legacy_windows:
            clear()
        elif self.console.is_terminal:
            self.console.file.write("\x1b[2J\x1b[3J\x1b[H")
            self.console.file.flush()

    # --- used by the setup, see `Chat` in commands/setup.py ---

    @property
    def setup(self) -> Setup:
        """The questions of `dalal configure`, with their effect on this chat."""
        assert self._setup is not None
        return replace(
            self._setup,
            palette=self.palette,
            prompts=self.prompts,
            chat=self,
            animate=self._animate,
        )

    @property
    def has_history(self) -> bool:
        return bool(self.session.messages)

    @property
    def used(self) -> Usage:
        return self.session.total_usage

    async def size_of_request(self) -> int:
        # Servers may take long to start, and nobody should have to wait for them here.
        slow = self.mcp.starting > 0
        view = OnDemand([t for t in self.tools if not (slow and isinstance(t, LooksUp))])
        view.low = self.view.low
        return len(self.agent.system) + size([s for s in await view.list_tools() if s.listed])

    def use_security(self, saved: SecuritySettings) -> None:
        set_guard(self.agent.guard, saved)

    def forget_reasoning(self) -> None:
        self.session.forget_reasoning()

    async def use(self, changes: Mapping[str, Any]) -> None:
        """Change settings between turns. If that fails, nothing has changed."""
        settings = change(self.settings, changes)
        if changes.keys() & {"provider", "model"}:
            provider = self._make_provider(settings)
            old, self.provider = self.provider, provider
            self.agent.provider = provider
            self.agent.context_window = settings.context_window
            await old.aclose()
        self.settings = settings
        self.view.low = settings.tokens == "low"
        self.agent.max_turns = settings.max_turns
        self._animate = self._can_animate and settings.animations
        self.planner.animate = self.desk.animate = self._animate
        if isinstance(self.prompts, TerminalPrompts):
            self.prompts.animate = self._animate
        policy = self.agent.policy
        if (policy.mode is Mode.ADMIN) != (settings.mode is Mode.ADMIN):
            self.remark(ADMIN_NOTE if settings.mode is Mode.ADMIN else NO_ADMIN_NOTE)
            policy.everything = False
        policy.mode = settings.mode
        if "disabled_tools" in changes:
            self._turn_off(set(settings.disabled_tools))
        if "theme" in changes:
            self.palette = pick_palette(settings.theme, self._env)
            self.console.pop_theme()
            self.console.push_theme(self.palette.rich())

    def _turn_off(self, tools: set[str]) -> None:
        off, on = tools - self._tools_off, self._tools_off - tools
        self._tools_off.clear()
        self._tools_off.update(tools)
        said = [f"{', '.join(sorted(t))} {state}" for t, state in ((off, "off"), (on, "on")) if t]
        if said:  # the system prompt may still speak of them
            self.remark(f"the user turned these tools {' and '.join(said)}.")

    async def start_server(self, name: str, config: ServerConfig) -> ServerStatus:
        """Start it, or start it again."""
        await self.stop_server(name)
        self.mcp.begin({name: config.model_copy(update={"enabled": True})})
        await self.mcp.wait()
        return next(s for s in self.mcp.statuses() if s.name == name)

    async def stop_server(self, name: str, *, forget: bool = False) -> None:
        # An "always" was for the server as it was.
        self.agent.policy.forget_tools(f"{name}__")
        await (self.mcp.remove(name) if forget else self.mcp.stop(name))

    def context_label(self) -> str:
        percent = self.session.context_percent(self.settings.context_window)
        if percent is not None:
            return f"{percent}%"
        return f"{self.session.last_usage.context_tokens:,} tokens"

    # --- prompts ---

    def _status_bar(self) -> StyleAndTextTuples:
        mode = self.agent.policy.mode
        dot = f" {self.glyphs.dot} "
        plain = "class:bottom-toolbar"
        bar: StyleAndTextTuples = [(plain, "  ")]
        percent = self.session.context_percent(self.settings.context_window)
        if percent is not None:
            full, empty = meter(percent / 100, self.glyphs)
            level = "mode"
            if percent >= _METER_WARNS:
                level = "full" if percent >= _METER_ALARMS else "auto"
            bar += [(f"class:bottom-toolbar.{level}", full), (plain, f"{empty} ")]
        style = {Mode.AUTO: "auto", Mode.ADMIN: "full"}.get(mode, "mode")
        bar += [
            (plain, f"{self.context_label()}{dot}{self.provider.model}{dot}"),
            (f"class:bottom-toolbar.{style}", str(mode)),
        ]
        if starting := self.mcp.starting:
            turn = spin(self.glyphs, time.monotonic())
            bar.append((f"{plain}.mode", f"{dot}{turn} starting {starting} MCP"))
        if label := self._task_label():
            bar.append((f"{plain}.mode" if self.runner.working else plain, f"{dot}{label}"))
        bar.append((plain, f"{dot}{self.folder} "))  # last, because a long one is cut off
        return bar

    @property
    def _colour_depth(self) -> ColorDepth | None:
        return ColorDepth.DEPTH_1_BIT if self._env.get("NO_COLOR") else None

    def _prompt_session(self) -> PromptSession[str]:
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def _(event: KeyPressEvent) -> None:
            event.current_buffer.insert_text("\n")

        @Condition
        def choosing_file() -> bool:
            state = get_app().current_buffer.complete_state
            if state is None or not state.completions:
                return False
            before = state.original_document
            # A name that was typed in full is sent, not completed.
            complete = before.text_before_cursor.endswith(state.completions[0].text)
            return is_typing_mention(before) and not (complete and state.complete_index is None)

        @keys.add("enter", filter=choosing_file)
        def _(event: KeyPressEvent) -> None:
            """Take the file and go on typing. The first one if none is marked."""
            buffer = event.current_buffer
            state = buffer.complete_state
            assert state is not None
            if state.current_completion is None:
                buffer.apply_completion(state.completions[0])
            else:
                buffer.complete_state = None
            buffer.insert_text(" ")

        # History stays in memory: what people type can contain secrets.
        return PromptSession(
            lambda: [("class:prompt", f"{self.glyphs.prompt} ")],
            bottom_toolbar=self._status_bar,
            completer=merge_completers(
                [
                    SlashCompleter(self.commands),
                    ThreadedCompleter(MentionCompleter(FileList(self.folder))),
                ]
            ),
            key_bindings=keys,
            style=DynamicStyle(lambda: self.palette.prompt()),
            color_depth=self._colour_depth,
        )
