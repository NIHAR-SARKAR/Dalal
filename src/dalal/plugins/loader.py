"""Finds installed plugins and collects what they register."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import sys
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from dalal.core.events import AgentEvent
from dalal.core.ports import Risk
from dalal.plugins.api import (
    CommandHandler,
    EventHandler,
    EventT,
    PluginError,
    ProviderFactory,
)
from dalal.plugins.tools import FunctionTool, make_tool
from dalal.storage.config import BUILTIN_PROVIDERS, PROVIDERS, ProviderDefaults

GROUP = "dalal.plugins"
HANDLER_SECONDS = 5.0
# Double underscores are kept for MCP tools, which are named server__tool.
_TOOL_NAME = re.compile(r"[A-Za-z](?:_?[A-Za-z0-9-]){0,63}")
_COMMAND_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_PROVIDER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")


@dataclass(frozen=True)
class PluginCommand:
    plugin: str
    name: str
    help: str
    handler: CommandHandler


@dataclass(frozen=True)
class PluginProvider:
    factory: ProviderFactory
    defaults: ProviderDefaults


@dataclass(frozen=True)
class PluginStatus:
    name: str
    package: str
    adds: tuple[str, ...] = ()
    disabled: bool = False
    error: str | None = None


@dataclass
class _Watcher:
    plugin: str
    event: type[Any]
    handler: EventHandler[Any]


@dataclass
class Plugins:
    """Everything the working plugins registered."""

    statuses: list[PluginStatus] = field(default_factory=list)
    tools: dict[str, FunctionTool] = field(default_factory=dict)
    commands: dict[str, PluginCommand] = field(default_factory=dict)
    providers: dict[str, PluginProvider] = field(default_factory=dict)
    _watchers: list[_Watcher] = field(default_factory=list)

    async def publish(self, event: AgentEvent) -> list[str]:
        """Tell watchers about an event. Returns a message for each one that failed.

        A watcher that fails is not called again.
        """
        problems = []
        for watcher in list(self._watchers):
            if not isinstance(event, watcher.event):
                continue
            try:
                result = watcher.handler(event)
                if inspect.isawaitable(result):
                    async with asyncio.timeout(HANDLER_SECONDS):
                        await result
            except Exception as exc:
                self._watchers.remove(watcher)
                problems.append(
                    f"Plugin {watcher.plugin} stopped watching {event.type}: {_describe(exc)}"
                )
        return problems


class _Registration:
    """Implements PluginApi for one plugin. Nothing counts until `register` returns."""

    def __init__(self, plugin: str, taken: Plugins, reserved: Collection[str]) -> None:
        self._plugin = plugin
        self._taken = taken
        self._reserved = reserved
        self.found = Plugins()
        self.adds: list[str] = []

    def add_tool(
        self,
        function: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
        risk: Risk = Risk.EXECUTE,
    ) -> None:
        name = name or getattr(function, "__name__", "")
        self._claim("tool", name, _TOOL_NAME, self._reserved, self._taken.tools, self.found.tools)
        self.found.tools[name] = make_tool(self._plugin, function, name, description, risk)
        self.adds.append(name)

    def add_command(self, name: str, help: str, handler: CommandHandler) -> None:
        name = name.removeprefix("/")
        taken = {n.removeprefix("/") for n in self._reserved if n.startswith("/")}
        self._claim(
            "command", name, _COMMAND_NAME, taken, self._taken.commands, self.found.commands
        )
        self.found.commands[name] = PluginCommand(self._plugin, name, help, handler)
        self.adds.append(f"/{name}")

    def add_provider(
        self,
        name: str,
        factory: ProviderFactory,
        *,
        default_base_url: str,
        key_env: str | None = None,
    ) -> None:
        taken = (BUILTIN_PROVIDERS, self._taken.providers, self.found.providers)
        self._claim("provider", name, _PROVIDER_NAME, *taken)
        if not default_base_url.startswith(("http://", "https://")):
            raise PluginError(f"the provider {name} needs an http or https default_base_url")
        defaults = ProviderDefaults(default_base_url.rstrip("/"), key_env)
        self.found.providers[name] = PluginProvider(factory, defaults)
        self.adds.append(f"provider {name}")

    def on(self, event: type[EventT], handler: EventHandler[EventT]) -> None:
        self.found._watchers.append(_Watcher(self._plugin, event, handler))
        self.adds.append(f"watches {event.__name__}")

    @staticmethod
    def _claim(kind: str, name: str, pattern: re.Pattern[str], *taken: Collection[str]) -> None:
        if not pattern.fullmatch(name):
            raise PluginError(f"{name!r} is not a valid {kind} name")
        if any(name in names for names in taken):
            raise PluginError(f"the {kind} {name} already exists")


def plugins_available() -> bool:
    """The packaged program carries its own Python and cannot see installed packages."""
    return not getattr(sys, "frozen", False)


def load_plugins(
    *,
    disabled: Collection[str] = (),
    reserved: Collection[str] = (),
    found: Iterable[EntryPoint] | None = None,
) -> Plugins:
    """Load every installed plugin that is not disabled. A broken one is only reported.

    `reserved` holds built-in tool names, and built-in commands with their slash.
    """
    plugins = Plugins()
    if not plugins_available():
        return plugins
    for entry in sorted(entry_points(group=GROUP) if found is None else found):
        package = f"{entry.dist.name} {entry.dist.version}" if entry.dist else "unknown"
        if entry.name in disabled:
            plugins.statuses.append(PluginStatus(entry.name, package, disabled=True))
            continue
        registration = _Registration(entry.name, plugins, reserved)
        try:
            # Standard output belongs to the answer, so keep stray prints away from it.
            with contextlib.redirect_stdout(sys.stderr):
                entry.load()(registration)
        except (Exception, SystemExit) as exc:
            plugins.statuses.append(PluginStatus(entry.name, package, error=_describe(exc)))
            continue
        new = registration.found
        plugins.tools |= new.tools
        plugins.commands |= new.commands
        plugins.providers |= new.providers
        plugins._watchers += new._watchers
        plugins.statuses.append(PluginStatus(entry.name, package, tuple(registration.adds)))
    PROVIDERS.update({name: p.defaults for name, p in plugins.providers.items()})
    return plugins


def _describe(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, PluginError) else f"{type(exc).__name__}: {exc}"
