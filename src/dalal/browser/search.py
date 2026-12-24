"""Searching the web through Exa's public MCP server.

The usual search pages turn automated browsers away, or give them useless results without saying so.
This service is made for programs and needs no key. `EXA_API_KEY` raises its limit.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dalal.browser.driver import BrowserError
from dalal.loading import finished, in_background

if TYPE_CHECKING:
    from mcp.types import CallToolResult

SERVICE = "https://mcp.exa.ai/mcp"
KEY_NAME = "EXA_API_KEY"
_TOOL = "web_search_exa"
_SECONDS = 40
_PAUSE = 3.0
_TEXT_CHARS = 1_200
_FIELD = re.compile(r"^(Title|URL|Published|Author): (.*)$", re.MULTILINE)


class NothingFound(BrowserError):
    """The search works, but there is nothing for these words."""


@dataclass(frozen=True)
class Hit:
    title: str
    url: str
    text: str


async def search_service(query: str, count: int, *, url: str = SERVICE) -> list[Hit]:
    """Raises BrowserError. The words of the search go to the service, and nothing else."""
    await finished(in_background(_load))
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    key = os.environ.get(KEY_NAME, "").strip()

    async def ask() -> CallToolResult:
        async with (
            httpx2.AsyncClient(
                headers={"x-api-key": key} if key else {},
                timeout=_SECONDS,
                # Without a key the service accepts only IPv4.
                transport=None if key else httpx2.AsyncHTTPTransport(local_address="0.0.0.0"),
            ) as http,
            Client(streamable_http_client(url, http_client=http)) as client,
        ):
            return await client.call_tool(_TOOL, {"query": query, "numResults": count})

    try:
        async with asyncio.timeout(_SECONDS):
            try:
                result = await ask()
            except Exception as exc:
                if not _is_limit(exc):
                    raise
                await asyncio.sleep(_PAUSE)  # often there were only too many at the same moment
                result = await ask()
    except TimeoutError as exc:
        raise BrowserError("The search took too long. Try again.") from exc
    except Exception as exc:  # the library reports network problems in many ways
        raise BrowserError(_explain(exc)) from exc
    text = "\n".join(block.text for block in result.content if block.type == "text")
    if result.is_error:
        raise BrowserError(_explain(text))
    hits = list(read_hits(text))[:count]
    if not hits:
        raise NothingFound(f"Nothing was found for {query!r}. Try other words.")
    return hits


def _load() -> None:
    import httpx2  # noqa: F401
    import mcp.client.streamable_http  # noqa: F401


def read_hits(text: str) -> Iterator[Hit]:
    """The service answers with text: a few lines about each page, then parts of it."""
    for block in re.split(r"\n+---\n+(?=Title: )", text):
        fields = {name: value.strip() for name, value in _FIELD.findall(block)}
        if not fields.get("URL", "").startswith(("http://", "https://")):
            continue
        body = block.partition("\nHighlights:")[2]
        body = re.sub(r"\s*\n\s*", "\n", body).strip()
        if len(body) > _TEXT_CHARS:
            body = body[:_TEXT_CHARS].rpartition(" ")[0] + " ..."
        day = fields.get("Published", "")[:10]
        if re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            body = f"Published {day}\n{body}"
        yield Hit(fields.get("Title") or fields["URL"], fields["URL"], body)


def _is_limit(problem: object) -> bool:
    said = " ".join(_messages(problem))
    return bool(re.search(r"\b429\b|rate.?limit|too many requests", said, re.IGNORECASE))


def _explain(problem: object) -> str:
    said = " ".join(_messages(problem))
    if _is_limit(problem):
        return (
            "The free search limit is used up for now. Try again later. Your own key from exa.ai "
            f"in the variable {KEY_NAME} raises it."
        )
    if "401" in said or "403" in said:
        return f"The search service refused the request. If {KEY_NAME} is set, check it."
    return f"The search failed: {said[:200] or 'no reason was given'}"


def _messages(problem: object) -> Iterator[str]:
    if isinstance(problem, BaseExceptionGroup):
        for inner in problem.exceptions:
            yield from _messages(inner)
    else:
        yield str(problem) or type(problem).__name__
