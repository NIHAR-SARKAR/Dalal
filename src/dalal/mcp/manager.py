"""Starts MCP servers, watches them, and shuts them down."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import tempfile
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import mcp_types as types
from mcp import Client, MCPError, RequestTimeoutError, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from dalal.core.ports import ToolSource
from dalal.mcp.adapter import McpTools
from dalal.storage.config import HttpServer, ServerConfig, StdioServer

# The SDK logs protocol noise, which would otherwise land in the middle of the chat.
logging.getLogger("mcp").addHandler(logging.NullHandler())
logging.getLogger("mcp").propagate = False

_CLOSE_SECONDS = 10.0
_MAX_PAGES = 50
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

    async def start(self) -> None:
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
        if self._client is None or self._task is None or self._task.done():
            return _failure(f"The MCP server {self.name} is no longer running.")
        try:
            return await self._client.call_tool(tool, args)
        except RequestTimeoutError:
            return _failure(f"Timed out after {self.config.timeout:g} seconds. It may have run.")
        except MCPError as exc:
            return _failure(f"The MCP server {self.name} reported: {exc.error.message}")

    async def _serve(self) -> None:
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as log:
            try:
                async with self._connect(log) as client:
                    self.tools = await _list_all(client)
                    self._client = client
                    self._ready.set()
                    await self._stop.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = _describe(exc) + _tail(log)
            finally:
                self._client = None

    @asynccontextmanager
    async def _connect(self, log: IO[str]) -> AsyncGenerator[Client, None]:
        config, timeout = self.config, self.config.timeout
        if isinstance(config, HttpServer):
            async with (
                create_mcp_http_client(headers=config.headers) as http,
                Client(
                    streamable_http_client(
                        config.url, http_client=http, keep_open_on_network_error=True
                    ),
                    read_timeout_seconds=timeout,
                    validate_tool_results=False,
                ) as client,
            ):
                yield client
            return
        # The SDK passes on only basic variables such as PATH, plus these.
        parameters = StdioServerParameters(
            command=config.command, args=config.args, env=config.env, cwd=self._folder
        )
        async with Client(
            stdio_client(parameters, errlog=log),  # type: ignore[arg-type]
            read_timeout_seconds=timeout,
            validate_tool_results=False,
        ) as client:
            yield client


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

    async def start(self, servers: Mapping[str, ServerConfig]) -> list[ServerStatus]:
        """Start all enabled servers at once. A failure is reported, never raised."""
        for name, config in servers.items():
            if not config.enabled:
                continue
            try:
                expanded = expand_config(config, self._env)
            except ServerError as exc:
                self._failed[name] = str(exc)
                continue
            for secret in config_secrets(expanded):
                self._on_secret(secret)
            self._servers.append(_Server(name, expanded, self._folder))
        await asyncio.gather(*(server.start() for server in self._servers))
        return self.statuses()

    def statuses(self) -> list[ServerStatus]:
        running = [ServerStatus(s.name, len(s.tools), s.error) for s in self._servers]
        failed = [ServerStatus(name, error=error) for name, error in self._failed.items()]
        return sorted(running + failed, key=lambda s: s.name)

    def sources(self) -> list[ToolSource]:
        return [
            McpTools(s.name, s.tools, s.call, trusted=s.config.trusted)
            for s in self._servers
            if s.tools
        ]

    async def close(self) -> None:
        await asyncio.gather(*(server.close() for server in self._servers))


async def _list_all(client: Client) -> list[types.Tool]:
    if client.server_capabilities.tools is None:
        return []
    tools: list[types.Tool] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        page = await client.list_tools(cursor=cursor)
        tools += page.tools
        cursor = page.next_cursor
        if cursor is None:
            break
    return tools


def _failure(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=message)], is_error=True)


def _describe(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    if isinstance(exc, FileNotFoundError):
        return "the command was not found"
    if isinstance(exc, MCPError):
        return exc.error.message
    return f"{type(exc).__name__}: {exc}"


def _tail(log: IO[str]) -> str:
    with contextlib.suppress(OSError, ValueError):
        log.seek(0)
        if text := log.read().strip():
            return f"\n{text[-_STDERR_TAIL:]}"
    return ""
