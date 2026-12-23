"""Everything that needs the MCP SDK. Imported in the background, because it loads slowly."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import IO, Any

import mcp_types as types
from mcp import Client, MCPError, RequestTimeoutError, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from dalal.mcp.adapter import McpTools
from dalal.storage.config import HttpServer, ServerConfig

# The SDK logs protocol noise, which would otherwise land in the middle of the chat.
logging.getLogger("mcp").addHandler(logging.NullHandler())
logging.getLogger("mcp").propagate = False

_MAX_PAGES = 50

__all__ = ["McpTools", "call_tool", "connect", "describe", "failure", "list_all"]


@asynccontextmanager
async def connect(config: ServerConfig, folder: Path, log: IO[str]) -> AsyncGenerator[Client, None]:
    timeout = config.timeout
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
        command=config.command, args=config.args, env=config.env, cwd=folder
    )
    async with Client(
        stdio_client(parameters, errlog=log),  # type: ignore[arg-type]
        read_timeout_seconds=timeout,
        validate_tool_results=False,
    ) as client:
        yield client


async def list_all(client: Client) -> list[types.Tool]:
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


async def call_tool(
    client: Client, server: str, tool: str, args: dict[str, Any], limit: float
) -> types.CallToolResult:
    try:
        return await client.call_tool(tool, args)
    except RequestTimeoutError:
        return failure(f"Timed out after {limit:g} seconds. It may have run.")
    except MCPError as exc:
        return failure(f"The MCP server {server} reported: {exc.error.message}")


def failure(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=message)], is_error=True)


def describe(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    if isinstance(exc, FileNotFoundError):
        return "the command was not found"
    if isinstance(exc, MCPError):
        return exc.error.message
    return f"{type(exc).__name__}: {exc}"
