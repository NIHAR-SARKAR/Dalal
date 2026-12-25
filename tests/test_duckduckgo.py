"""Searching with DuckDuckGo. A page of the test stands for it."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from dalal.browser import session
from dalal.browser.driver import BrowserError
from dalal.browser.duckduckgo import read_page, search_duckduckgo
from dalal.browser.search import Hit, NothingFound
from dalal.browser.session import Browser
from dalal.browser.tools import OPEN, SEARCH, BrowserTools

ROW = (
    '<h2><a rel="nofollow" class="result__a" href="{0}">{1}</a></h2>'
    '<a class="result__url" href="{0}">shown</a>'
    '<a class="result__snippet" href="{0}">All <b>about</b>\n {1}</a>'
)
LINK = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2F{}%3Fx%3D1%26y%3D2&amp;rut=1"
ADVERT = "https://duckduckgo.com/y.js?ad_domain=shop.example"
RESULTS = "".join(
    [
        ROW.format(ADVERT, "Buy tea"),
        ROW.format(LINK.format("a"), "Tea &amp; cups"),
        ROW.format(LINK.format("a"), "The same again"),
        ROW.format(LINK.format("b"), "More tea"),
    ]
)


class Page(BaseHTTPRequestHandler):
    asked: ClassVar[list[tuple[str, str]]] = []

    def do_GET(self) -> None:
        self.asked.append((self.path, self.headers["User-Agent"]))
        body = RESULTS
        if "nothing" in self.path:
            body = '<div class="no-results">No results.</div>'
        elif "robot" in self.path:
            body = "<p>Select all squares containing a duck</p>"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def page() -> Iterator[str]:
    Page.asked = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/html/"
    server.shutdown()
    server.server_close()


def test_reading_the_page() -> None:
    first, second = read_page(RESULTS)  # no advert, and nothing twice
    assert first == Hit("Tea & cups", "https://example.com/a?x=1&y=2", "All about Tea & cups")
    assert second.url == "https://example.com/b?x=1&y=2"
    assert not list(read_page("<a class='result__a'>")) and not list(read_page("<"))


async def test_searching(page: str) -> None:
    assert len(await search_duckduckgo("tea & milk", 1, url=page)) == 1
    path, agent = Page.asked[0]
    assert path.endswith("?q=tea+%26+milk") or path.endswith("?q=tea%20%26%20milk")
    assert agent.startswith("dalal/") and "Mozilla" not in agent
    with pytest.raises(NothingFound):
        await search_duckduckgo("nothing", 5, url=page)
    with pytest.raises(BrowserError, match="proof that a person"):
        await search_duckduckgo("robot", 5, url=page)
    assert len(Page.asked) == 3  # it does not insist
    with pytest.raises(BrowserError, match="could not be reached"):
        await search_duckduckgo("tea", 5, url="http://127.0.0.1:1/")


async def test_searches_wait_their_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    at: list[float] = []

    async def search(query: str, count: int) -> list[Hit]:
        at.append(time.monotonic())
        return [Hit("Tea", "https://example.com", "")]

    monkeypatch.setattr(session, "search_duckduckgo", search)
    monkeypatch.setattr(session, "_SEARCH_GAP", 0.2)
    browser = Browser(tmp_path)
    await asyncio.gather(*(browser.search("tea") for _ in range(3)))
    assert at[1] - at[0] > 0.15 and at[2] - at[1] > 0.15


async def test_exa_is_asked_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    asked: list[str] = []

    async def exa(query: str, count: int) -> list[Hit]:
        asked.append(query)
        if query.strip() == "limit":
            raise BrowserError("The limit is used up.")
        return [Hit("From Exa", "https://example.com/exa", "")]

    monkeypatch.setattr(session, "search_service", exa)
    monkeypatch.setattr(session, "_SEARCH_GAP", 0.0)
    monkeypatch.setattr(session, "search_duckduckgo", partial(search_duckduckgo, url=page))
    browser = Browser(tmp_path)
    assert [h.title for h in await browser.search("tea")] == ["Tea & cups", "More tea"]
    assert browser.knows("https://example.com/b?x=1&y=2") and not asked
    assert [h.title for h in await browser.search("tea " * 30)] == ["From Exa"]
    assert len(Page.asked) == 1  # long searches are refused there, so it is not even asked
    with pytest.raises(BrowserError, match=r"limit is used up.*at most 8 words"):
        await browser.search("limit" + " " * 99)
    asked.clear()
    with pytest.raises(NothingFound):  # an answer too, so nobody else is asked
        await browser.search("nothing")
    assert not asked
    assert [h.title for h in await browser.search("robot")] == ["From Exa"]
    await browser.search("tea")
    assert asked == ["robot", "tea"] and len(Page.asked) == 3  # DuckDuckGo is left alone a while
    with pytest.raises(BrowserError, match=r"proof that a person.*limit is used up"):
        await browser.search("limit")
    assert [h.title for h in await browser.search("tea")] == ["Tea & cups", "More tea"]


async def test_what_the_model_is_told_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Failing(Browser):
        available = True
        problem = BrowserError("It broke.")

        async def search(self, query: str, count: int = 6) -> list[Hit]:
            raise self.problem

        async def open(self, url: str, part: int = 1) -> Any:
            raise self.problem

    browser = Failing(tmp_path)
    tools = BrowserTools(browser, on=True)

    async def told(tool: BrowserTools, name: str, **args: Any) -> str:
        result = await tool.call(name, args)
        assert result.is_error
        return result.content

    assert "open a website" in await told(tools, SEARCH, query="tea")
    assert await told(BrowserTools(browser, on=True, unattended=True), SEARCH, query="tea") == (
        "It broke."  # nobody could approve the address
    )
    address = {"url": "https://example.com"}
    assert await told(tools, OPEN, **address) == "It broke."
    assert "Open no more" in await told(tools, OPEN, **address)
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 500)
    assert await told(tools, OPEN, **address) == "It broke."  # the user asked something else since
    browser.problem = NothingFound("Nothing was found.")
    assert await told(tools, SEARCH, query="tea") == "Nothing was found."
