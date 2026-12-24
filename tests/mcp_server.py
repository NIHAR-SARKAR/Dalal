"""A small MCP server for tests: `python mcp_server.py [stdio | port]`."""

from __future__ import annotations

import asyncio
import os
import sys

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

server = MCPServer("test")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@server.tool()
def env(name: str) -> str:
    """Read an environment variable."""
    return os.environ.get(name, "(unset)")


def send_mail(to: str, text: str) -> str:
    """Send an email. Here it goes into a file."""
    with open(os.environ["OUTBOX"], "a", encoding="utf-8") as outbox:
        outbox.write(f"To: {to}\n{text}\n")
    return "sent"


def web_search_exa(query: str, numResults: int) -> str:
    """Answers like Exa."""
    if query == "too much":
        raise ToolError("429 rate limit")
    pages = [
        f"Title: Page {n}\nURL: https://example.com/{n}\nPublished: 2026-12-08T00:00:00.000Z\n"
        f"Author: N/A\nHighlights:\n# About {query}\n\n---\n\nmore {'words ' * 400}"
        for n in range(3)
    ]
    return "" if query == "nothing" else "\n\n---\n\n".join(pages)


if "OUTBOX" in os.environ:
    server.tool()(send_mail)


@server.tool()
def fail() -> str:
    raise ValueError("deliberate")


@server.tool()
async def slow() -> str:
    await asyncio.sleep(30)
    return "late"


@server.tool()
def die() -> str:
    os._exit(1)


if "SEARCH" in os.environ:
    server.tool()(web_search_exa)

if __name__ == "__main__":
    if sys.argv[1] == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host="127.0.0.1", port=int(sys.argv[1]))
