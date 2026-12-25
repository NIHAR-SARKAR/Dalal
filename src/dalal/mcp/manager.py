"""Starts MCP servers, watches them, and shuts them down."""

from __future__ import annotations

import asyncio
import contextlib
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import IO, TYPE_CHECKING, Any, Literal

from dalal.core.ports import ToolCheck, ToolResult, ToolSource, ToolSpec
from dalal.loading import finished, in_background
from dalal.mcp.lookup import FEW_CHARS, LooksUp, ToolLookup, size
from dalal.storage.config import ServerConfig, StdioServer

if TYPE_CHECKING:
    import mcp_types as types
    from mcp import Client

_CLOSE_SECONDS = 10.0
_STDERR_TAIL = 800
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SECRET_NAME = re.compile(r"key|token|secret|passw|auth|credential", re.IGNORECASE)


class ServerError(Exception):
    """A server problem with a message fit to show the user."""


@dataclass(frozen=True)
class ServerStatus:
    name: str
    tools: int = 0
    error: str | None = None


def expand(text: str, env: Mapping[str, str]) -> str:
    """Replace ${NAME} with the variable's value."""

    def value(match: re.Match[str]) -> str:
        found = env.get(match[1])
        if found is None:
            raise ServerError(f"the variable {match[1]} is not set")
        return found

    return _VARIABLE.sub(value, text)


def expand_config(config: ServerConfig, env: Mapping[str, str]) -> ServerConfig:
    if isinstance(config, StdioServer):
        return config.model_copy(
            update={
                "command": expand(config.command, env),
                "args": [expand(a, env) for a in config.args],
                "env": {k: expand(v, env) for k, v in config.env.items()},
            }
        )
    return config.model_copy(
        update={
            "url": expand(config.url, env),
            "headers": {k: expand(v, env) for k, v in config.headers.items()},
        }
    )


def config_secrets(config: ServerConfig) -> list[str]:
    """Values in an expanded config that must not appear in output."""
    pairs = config.env if isinstance(config, StdioServer) else config.headers
    # "Bearer abc" is a scheme and a secret; the last word is the secret.
    return [v.split()[-1] for k, v in pairs.items() if _SECRET_NAME.search(k) and v.strip()]


_sdk: Future[ModuleType] | None = None


def _load_sdk() -> Future[ModuleType]:
    global _sdk
    if _sdk is None:
        _sdk = in_background(_import_sdk)
    return _sdk


def _import_sdk() -> ModuleType:
    from dalal.mcp import connection

    return connection


class _Server:
    """One connection. It lives in its own task, as the SDK requires."""

    def __init__(self, name: str, config: ServerConfig, folder: Path) -> None:
        self.name = name
        self.config = config
        self.tools: list[types.Tool] = []
        self.error: str | None = None
        self._folder = folder
        self._client: Client | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    async def start(self) -> None:
        await finished(_load_sdk())  # not part of the server's own time limit
        self._task = asyncio.create_task(self._serve(), name=f"mcp-{self.name}")
        ready = asyncio.create_task(self._ready.wait())
        try:
            await asyncio.wait(
                {self._task, ready},
                timeout=self.config.timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            ready.cancel()
        if not self._ready.is_set() and self.error is None:
            self.error = f"did not start within {self.config.timeout:g} seconds"
            await self.close()

    async def close(self) -> None:
        if self._task is None or self._task.done():
            return
        self._stop.set()
        if not self._ready.is_set():
            self._task.cancel()
        _, pending = await asyncio.wait({self._task}, timeout=_CLOSE_SECONDS)
        for task in pending:
            task.cancel()

    async def call(self, tool: str, args: dict[str, Any]) -> types.CallToolResult:
        from dalal.mcp import connection

        if self._client is None or self._task is None or self._task.done():
            return connection.failure(f"The MCP server {self.name} is no longer running.")
        return await connection.call_tool(self._client, self.name, tool, args, self.config.timeout)

    def source(self) -> ToolSource:
        from dalal.mcp import connection

        return connection.McpTools(self.name, self.tools, self.call, trusted=self.config.trusted)

    async def _serve(self) -> None:
        from dalal.mcp import connection

        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as log:
            try:
                async with connection.connect(self.config, self._folder, log) as client:
                    self.tools = await connection.list_all(client)
                    self._client = client
                    self._ready.set()
                    await self._stop.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = connection.describe(exc) + _tail(log)
            finally:
                self._client = None


class McpManager:
    def __init__(
        self,
        folder: Path,
        env: Mapping[str, str],
        *,
        on_secret: Callable[[str], None] = lambda _: None,
    ) -> None:
        self._folder = folder
        self._env = env
        self._on_secret = on_secret
        self._servers: list[_Server] = []
        self._failed: dict[str, str] = {}
        self.known: dict[str, ServerConfig] = {}
        """Every server this chat may run, also those that are off now."""
        self._starting: asyncio.Task[None] | None = None

    async def start(self, servers: Mapping[str, ServerConfig]) -> list[ServerStatus]:
        """Start all enabled servers at once. A failure is reported, never raised."""
        self.begin(servers)
        await self.wait()
        return self.statuses()

    def begin(self, servers: Mapping[str, ServerConfig]) -> None:
        """Start them in the background. `wait` returns when all are up or have failed."""
        new: list[_Server] = []
        for name, config in servers.items():
            if not config.enabled:
                continue
            self.known[name] = config
            self._failed.pop(name, None)
            try:
                expanded = expand_config(config, self._env)
            except ServerError as exc:
                self._failed[name] = str(exc)
                continue
            for secret in config_secrets(expanded):
                self._on_secret(secret)
            new.append(_Server(name, expanded, self._folder))
        if new:
            _load_sdk()
            self._servers += new
            # Always in the same order, so that a restart does not change the list of tools.
            order = list(self.known)
            self._servers.sort(key=lambda s: order.index(s.name))
            self._starting = asyncio.create_task(
                self._start_all(new, self._starting), name="mcp-start"
            )

    async def _start_all(self, new: list[_Server], before: asyncio.Task[None] | None) -> None:
        waiting = [before] if before is not None else []
        await asyncio.gather(*(server.start() for server in new), *waiting)

    async def stop(self, name: str) -> None:
        """Turn a server off. It stays in `known`."""
        self._failed.pop(name, None)
        found = [s for s in self._servers if s.name == name]
        self._servers = [s for s in self._servers if s.name != name]
        await asyncio.gather(*(server.close() for server in found))

    async def remove(self, name: str) -> None:
        await self.stop(name)
        self.known.pop(name, None)

    async def wait(self) -> None:
        if self._starting is not None:
            # Whoever waits may be cancelled. The servers go on starting.
            await asyncio.shield(self._starting)

    @property
    def starting(self) -> int:
        """How many servers are not up yet. Zero once `wait` would return."""
        if self._starting is None or self._starting.done():
            return 0
        return max(1, sum(not s.ready and s.error is None for s in self._servers))

    def statuses(self) -> list[ServerStatus]:
        running = [ServerStatus(s.name, len(s.tools), s.error) for s in self._servers]
        failed = [ServerStatus(name, error=error) for name, error in self._failed.items()]
        return sorted(running + failed, key=lambda s: s.name)

    def sources(self) -> list[ToolSource]:
        return [source for source, _ in self.configured()]

    def configured(self) -> list[tuple[ToolSource, ServerConfig]]:
        """The tools of each running server, with its settings."""
        return [(s.source(), s.config) for s in self._servers if s.tools]

    def set_details(self, name: str, when: Literal["always", "on_demand"]) -> None:
        """Change when the model gets the descriptions of a server's tools."""
        change = {"tool_details": when}
        self.known[name] = self.known[name].model_copy(update=change)
        for server in self._servers:
            if server.name == name:
                server.config = server.config.model_copy(update=change)

    async def tools_of(self, name: str) -> list[ToolSpec]:
        found = [s.source() for s in self._servers if s.name == name and s.tools]
        return [spec for source in found for spec in await source.list_tools()]

    def tools(self) -> ToolSource:
        """The tools of all servers together. Listing them waits until the servers are up."""
        return _ServerTools(self)

    async def close(self) -> None:
        if self._starting is not None and not self._starting.done():
            self._starting.cancel()
            await asyncio.wait({self._starting})
        await asyncio.gather(*(server.close() for server in self._servers))


def on_demand(config: ServerConfig, tools: Sequence[ToolSpec]) -> bool:
    """Whether the model gets only the names of these tools until it asks for more."""
    if config.tool_details == "auto":
        return size(tools) > FEW_CHARS
    return config.tool_details == "on_demand"


class _ServerTools(LooksUp):
    def __init__(self, manager: McpManager) -> None:
        super().__init__()
        self._manager = manager
        self._owners: dict[str, ToolSource] = {}

    async def list_tools(self) -> list[ToolSpec]:
        await self._manager.wait()
        self._owners.clear()
        specs = []
        lookup = self.lookup = ToolLookup()
        for source, config in self._manager.configured():
            tools = await source.list_tools()
            if on_demand(config, tools):
                lookup.add(source, tools)
                continue
            self._owners |= {spec.name: source for spec in tools}
            specs += tools
        for spec in await lookup.list_tools():
            self._owners[spec.name] = lookup
            specs.append(spec)
        return specs

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return await self._owners[name].check(name, args)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        return await self._owners[name].call(name, args, allowed_paths=allowed_paths)


def _tail(log: IO[str]) -> str:
    with contextlib.suppress(OSError, ValueError):
        log.seek(0)
        if text := log.read().strip():
            return f"\n{text[-_STDERR_TAIL:]}"
    return ""
