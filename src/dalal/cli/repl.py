"""The interactive chat."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.input import Input, create_input
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import DynamicStyle
from rich.console import Console

from dalal.cli.commands import CommandRegistry
from dalal.cli.render import TurnRenderer, approval_panel, safe_text
from dalal.cli.theme import Glyphs, Palette, pick_glyphs, pick_palette
from dalal.core.agent import Agent
from dalal.core.context import Session
from dalal.core.events import AgentEvent
from dalal.core.permissions import Mode, PermissionPolicy
from dalal.core.ports import Decision, ModelInfo, ProviderError, ToolRequest, ToolSource
from dalal.mcp.manager import ServerStatus
from dalal.plugins.loader import Plugins
from dalal.providers import ModelProvider
from dalal.recipes import RecipeFile
from dalal.skills.loader import Skill
from dalal.skills.tool import skill_text
from dalal.storage.config import Settings
from dalal.storage.sessions import SessionError

ProviderFactory = Callable[[Settings], ModelProvider]
Ask = Callable[[str], Awaitable[str]]

_ANSWERS = {
    "y": Decision.YES,
    "yes": Decision.YES,
    "n": Decision.NO,
    "no": Decision.NO,
    "a": Decision.ALWAYS_SESSION,
    "always": Decision.ALWAYS_SESSION,
}
_ESCAPE_DELAY = 0.05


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

    def __init__(self, repl: Repl, ask: Ask) -> None:
        self._repl = repl
        self._ask = ask

    async def approve(self, request: ToolRequest) -> Decision:
        with self._repl.terminal_released():
            self._repl.console.print(approval_panel(request))
            choices = "[y]es  [n]o"
            if request.can_remember:
                exact = request.check.session_key.startswith("shell:")
                scope = "this exact command" if exact else safe_text(request.name)
                choices += f"  [a]lways allow {scope} this session"
            while True:
                try:
                    answer = (await self._ask(f"{choices}: ")).strip().lower()
                except (KeyboardInterrupt, EOFError):
                    self._repl.agent.cancel()
                    return Decision.NO
                decision = _ANSWERS.get(answer)
                if decision is Decision.ALWAYS_SESSION and not request.can_remember:
                    decision = None
                if decision is not None:
                    return decision


class SlashCompleter(Completer):
    def __init__(self, commands: CommandRegistry) -> None:
        self._commands = commands

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text
        if not text.startswith("/") or " " in text or "\n" in text:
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
        ask: Ask | None = None,
        make_input: Callable[[], Input] | None = create_input,
        skills: Sequence[Skill] = (),
        mcp_statuses: Callable[[], list[ServerStatus]] = list,
        save: Callable[[Session, str], None] = lambda session, model: None,
        session: Session | None = None,
        recipes: Sequence[RecipeFile] = (),
        plugins: Plugins | None = None,
    ) -> None:
        self.console = console
        self.settings = settings
        self.folder = folder
        self.tools = tools
        self.commands = commands
        self.skills = {skill.name: skill for skill in skills}
        self.recipes = recipes
        self.plugins = plugins or Plugins()
        self.mcp_statuses = mcp_statuses
        self.ask_line: Ask = ask or self._ask
        self.session = session or Session()
        self.leaving = False
        self._save = save
        self._save_failed = False
        self._loaded_skills: list[Skill] = []
        self._make_provider = make_provider
        self._animate = animate
        self._env = env
        self.palette: Palette = pick_palette(settings.theme, env)
        self.glyphs: Glyphs = pick_glyphs(console.encoding)
        console.push_theme(self.palette.rich())
        self.provider = make_provider(settings)
        self.agent = Agent(
            self.provider,
            tools,
            ConsoleApprover(self, self.ask_line),
            PermissionPolicy(settings.mode),
            system=system,
            max_turns=settings.max_turns,
            context_window=settings.context_window,
            redact=redact,
        )
        self._renderer: TurnRenderer | None = None
        self._keys = KeyWatcher(self.agent.cancel, make_input) if make_input else None

    # --- running ---

    async def run(self) -> None:
        prompt = self._prompt_session()
        while not self.leaving:
            try:
                text = await prompt.prompt_async()
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            await self.submit(text)

    async def submit(self, text: str) -> None:
        """Handle one line of input: a slash command or a message."""
        text = text.strip()
        if not text:
            return
        if not text.startswith("/"):
            await self.send(text)
            return
        name, _, rest = text[1:].partition(" ")
        command = self.commands.get(name)
        if command is None:
            self.console.print(
                f"Unknown command: /{safe_text(name)}. Try /help.", style="error", markup=False
            )
            return
        await command.handler(self, rest.strip())

    async def send(self, text: str) -> None:
        """Send a message to the model, whatever it starts with."""
        parts = [skill_text(skill) for skill in self._loaded_skills]
        self._loaded_skills.clear()
        await self._play(self.agent.run(self.session, "\n\n".join([*parts, text])))

    async def _play(self, events: AsyncGenerator[AgentEvent, None]) -> None:
        """Show a turn as it happens, then save the conversation."""
        problems: list[str] = []
        self.console.print()
        self._renderer = TurnRenderer(
            self.console, self.palette, self.glyphs, animate=self._animate
        )
        try:
            self._renderer.start()
            self._watch_keys()
            async with contextlib.aclosing(events):
                async for event in events:
                    self._renderer.handle(event)
                    problems += await self.plugins.publish(event)
        finally:
            self._stop_watching()
            self._renderer.stop()
            self._renderer = None
            for problem in problems:
                self.console.print(safe_text(problem), style="warning", markup=False)
            self._save_session()

    def _save_session(self) -> None:
        try:
            self._save(self.session, self.provider.model)
        except SessionError as exc:
            if not self._save_failed:  # say it once, not after every turn
                self.console.print(
                    f"This chat is not being saved: {exc}", style="warning", markup=False
                )
            self._save_failed = True

    @contextlib.contextmanager
    def terminal_released(self) -> Iterator[None]:
        """Stop drawing and reading keys while a question is on screen."""
        self._stop_watching()
        if self._renderer is not None:
            self._renderer.pause()
        try:
            yield
        finally:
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

    # --- used by commands ---

    def show_resumed(self) -> None:
        """Remind the user where a resumed conversation stopped."""
        if not self.session.messages:
            return
        text = next((m.text for m in reversed(self.session.messages) if m.text.strip()), "")
        self.console.print(
            f"Resumed {self.session.id[:8]}. You asked: {safe_text(self.session.last_request)}",
            style="muted",
            markup=False,
        )
        self.console.print(safe_text(text), markup=False)
        self.console.print()

    async def compact(self) -> None:
        if self.session.messages:
            await self._play(self.agent.compact(self.session))
        else:
            self.console.print("There is nothing to summarise yet.", style="muted")

    def load_skill(self, name: str) -> bool:
        """Send a skill along with the next message."""
        skill = self.skills.get(name)
        if skill is not None and skill not in self._loaded_skills:
            self._loaded_skills.append(skill)
        return skill is not None

    def new_session(self) -> None:
        self._loaded_skills.clear()
        self.session = Session()
        self.agent.policy.forget_all()

    async def change_model(self, name: str) -> None:
        info = ModelInfo(name)
        with contextlib.suppress(ProviderError):
            known = {m.id: m for m in await self.provider.list_models()}
            info = known.get(name, info)
        limits = [n for n in (self.settings.max_tokens, info.max_output_tokens) if n]
        self.settings = self.settings.model_copy(
            update={
                "model": name,
                "context_window": info.context_window,
                "max_tokens": min(limits) if limits and self.settings.max_tokens else None,
            }
        )
        old, self.provider = self.provider, self._make_provider(self.settings)
        self.agent.provider = self.provider
        self.agent.context_window = info.context_window
        await old.aclose()

    def set_theme(self, name: str) -> None:
        self.palette = pick_palette(name, self._env)
        self.console.pop_theme()
        self.console.push_theme(self.palette.rich())

    def context_label(self) -> str:
        percent = self.session.context_percent(self.settings.context_window)
        if percent is not None:
            return f"{percent}%"
        return f"{self.session.last_usage.context_tokens:,} tokens"

    # --- prompts ---

    def _status_bar(self) -> StyleAndTextTuples:
        mode = self.agent.policy.mode
        dot = f" {self.glyphs.dot} "
        style = "auto" if mode is Mode.AUTO else "mode"
        return [
            ("class:bottom-toolbar", f" {self.provider.model}{dot}"),
            (f"class:bottom-toolbar.{style}", str(mode)),
            ("class:bottom-toolbar", f"{dot}{self.context_label()}{dot}{self.folder} "),
        ]

    @property
    def _colour_depth(self) -> ColorDepth | None:
        return ColorDepth.DEPTH_1_BIT if self._env.get("NO_COLOR") else None

    def _prompt_session(self) -> PromptSession[str]:
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def _(event: KeyPressEvent) -> None:
            event.current_buffer.insert_text("\n")

        # History stays in memory: what people type can contain secrets.
        return PromptSession(
            lambda: [("class:prompt", f"{self.glyphs.prompt} ")],
            bottom_toolbar=self._status_bar,
            completer=SlashCompleter(self.commands),
            key_bindings=keys,
            style=DynamicStyle(lambda: self.palette.prompt()),
            color_depth=self._colour_depth,
        )

    async def _ask(self, question: str) -> str:
        session: PromptSession[str] = PromptSession(
            style=self.palette.prompt(), color_depth=self._colour_depth
        )
        return await session.prompt_async([("class:warning", question)])
