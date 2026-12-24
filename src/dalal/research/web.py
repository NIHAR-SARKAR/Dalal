"""Pages for a research. Most are read without a browser, several at once.

It says honestly what it is, asks each site what programs may read, and takes no for an answer. The
browser is used only for pages that show nothing without one.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from dalal import __version__
from dalal.browser.driver import BrowserError
from dalal.browser.search import NothingFound
from dalal.browser.session import Browser, is_private, is_web
from dalal.research.model import Found, ResearchError

if TYPE_CHECKING:
    import httpx2

NAME = "Dalal"
_AGENT = f"{NAME}/{__version__} (research; reads pages for one person)"
_SECONDS = 20
_MOST_BYTES = 3_000_000
_MOST_CHARS = 200_000
_FEW_CHARS = 400
"""A page with less text than this probably needs a browser to show the rest."""
_CHECK_CHARS = 3_000
"""An article about such checks is longer than a check."""
_REDIRECTS = 5
_PERSON = re.compile(
    r"captcha|checking your browser|just a moment|attention required|are you (a )?(human|robot)|"
    r"verify(ing)? (that )?you are|access denied|security check(point)?$",
    re.IGNORECASE,
)
"""Titles of pages that want to know whether a person is reading."""
_REFUSED = {401, 402, 403, 407, 429, 451}


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    text: str
    published: str = ""


class PageProblem(Exception):
    """Why a page was not read."""


class Web(Protocol):
    async def search(self, query: str, count: int) -> list[Found]:
        """An empty list if there is nothing. Raises ResearchError if searching does not work."""
        ...

    async def read(self, url: str) -> Page:
        """Raises PageProblem."""
        ...


class ResearchWeb:
    """Implements Web."""

    def __init__(
        self, browser: Browser, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._browser = browser
        self._transport = transport
        self._rules: dict[str, asyncio.Task[RobotFileParser | None]] = {}

    async def search(self, query: str, count: int) -> list[Found]:
        try:
            hits = await self._browser.search(query, count)
        except NothingFound:
            return []
        except BrowserError as exc:
            raise ResearchError(str(exc)) from exc
        return [Found(url=h.url, title=h.title, extract=h.text) for h in hits if is_web(h.url)]

    async def read(self, url: str) -> Page:
        try:
            page = await self._fetch(url)
        except TimeoutError as exc:
            raise PageProblem("it took too long") from exc
        if _PERSON.search(page.title) and len(page.text) < _CHECK_CHARS:
            raise PageProblem("the site wants proof that a person is reading")
        if len(page.text) >= _FEW_CHARS:
            return page
        if self._browser.available:
            with contextlib.suppress(BrowserError):
                shown = await self._browser.open(page.url)
                text = shown.text
                for part in range(2, min(shown.parts, 6) + 1):
                    text += (await self._browser.open(page.url, part)).text
                if len(text) > len(page.text) and not _PERSON.search(shown.title):
                    return Page(shown.url, shown.title or page.title, text, page.published)
        if not page.text:
            raise PageProblem("it shows no text without a browser")
        return page

    async def _fetch(self, url: str) -> Page:
        import httpx2

        async with asyncio.timeout(_SECONDS):
            async with self._client() as client:
                for _ in range(_REDIRECTS + 1):
                    await _stay_outside(url)
                    if not await self._may_read(url):
                        raise PageProblem("the site does not want programs to read it")
                    try:
                        async with client.stream("GET", url) as response:
                            if response.is_redirect:
                                url = urljoin(url, response.headers.get("location", ""))
                                continue
                            return await _page(response, url)
                    except (httpx2.HTTPError, httpx2.InvalidURL, UnicodeError) as exc:
                        said = str(exc) or type(exc).__name__
                        raise PageProblem(f"it could not be loaded: {said[:120]}") from exc
        raise PageProblem("it leads from one address to the next")

    def _client(self) -> httpx2.AsyncClient:
        import httpx2

        return httpx2.AsyncClient(
            headers={"User-Agent": _AGENT, "Accept": "text/html, text/plain;q=0.9, */*;q=0.1"},
            timeout=_SECONDS,
            transport=self._transport,
        )

    async def _may_read(self, url: str) -> bool:
        parts = urlsplit(url)
        start = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        if start not in self._rules:
            self._rules[start] = asyncio.create_task(self._robots(f"{start}/robots.txt"))
        rules = await asyncio.shield(self._rules[start])
        return rules is None or rules.can_fetch(NAME, url)

    async def _robots(self, url: str) -> RobotFileParser | None:
        """None if the site has no rules, or none that can be read."""
        import httpx2

        try:
            async with asyncio.timeout(_SECONDS / 2), self._client() as client:
                response = await client.get(url, follow_redirects=False)
        except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError, UnicodeError):
            return None
        if response.status_code != 200:
            return None
        rules = RobotFileParser()
        rules.parse(response.text[:500_000].splitlines())
        return rules


async def _stay_outside(url: str) -> None:
    """A website must not lead Dalal into the user's own network."""
    if not is_web(url):
        raise PageProblem("it is not a web page")
    parts = urlsplit(url)
    if is_private(url):
        raise PageProblem("its address is private")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or 443, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError, ValueError):
        return  # behind a proxy only the proxy knows names. Otherwise loading fails too
    for *_, address in found:
        if not ipaddress.ip_address(str(address[0]).partition("%")[0]).is_global:
            raise PageProblem("its address is private")


async def _page(response: httpx2.Response, url: str) -> Page:
    status = response.status_code
    if status in _REFUSED:
        raise PageProblem(f"the site refused it ({status})")
    if status >= 400:
        raise PageProblem(f"the site answered with the error {status}")
    kind = response.headers.get("content-type", "text/html").partition(";")[0].strip().lower()
    if not (kind.startswith("text/") or kind in {"application/xhtml+xml", "application/json"}):
        raise PageProblem(f"it is a file, not a page ({kind[:40]})")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > _MOST_BYTES:
            break
    text = _decode(bytes(body), response.charset_encoding)
    if kind in {"text/html", "application/xhtml+xml"}:
        return read_html(text, url)
    return Page(url, urlsplit(url).path.rpartition("/")[2] or url, text[:_MOST_CHARS].strip())


def _decode(body: bytes, named: str | None) -> str:
    said = re.search(rb"<meta[^>]{0,200}charset=[\"']?([\w-]{1,40})", body[:4096], re.IGNORECASE)
    for name in (named, said[1].decode("ascii", "replace") if said else None, "utf-8"):
        if name:
            with contextlib.suppress(LookupError, UnicodeDecodeError):
                return body.decode(name)
    return body.decode("utf-8", errors="replace")


# --- text of a page ---

_LEFT_OUT = {
    *("script", "style", "noscript", "template", "svg", "iframe", "object", "canvas", "select"),
    *("nav", "header", "footer", "aside", "form", "button", "dialog"),
}
_NEVER_CLOSED = {
    *("br", "img", "hr", "input", "meta", "link", "source", "wbr", "col", "area", "base"),
    *("embed", "track", "param"),
}
_BLOCKS = {
    *("p", "div", "section", "article", "main", "br", "li", "ul", "ol", "tr", "table", "dl", "dt"),
    *("dd", "blockquote", "pre", "figure", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "hr"),
}
_DATES = {"article:published_time", "datepublished", "date", "dc.date", "citation_publication_date"}


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.published = ""
        self.everything: list[str] = []
        self.main: list[str] = []
        self._open: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            self._meta({name: value or "" for name, value in attrs})
        elif tag == "title":
            self._in_title = not self.title
        if tag in _BLOCKS:
            self._add("\n")
        elif tag in {"td", "th"}:
            self._add(" | ")
        if tag not in _NEVER_CLOSED:
            self._open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _NEVER_CLOSED:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self._open:  # pages often forget to close something inside
            while self._open.pop() != tag:
                pass
        if tag in _BLOCKS:
            self._add("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        else:
            self._add(data)

    def _add(self, text: str) -> None:
        inside = set(self._open)
        if inside & (_LEFT_OUT | {"head", "title"}):
            return
        self.everything.append(text)
        if inside & {"main", "article"}:
            self.main.append(text)

    def _meta(self, about: dict[str, str]) -> None:
        name = (about.get("property") or about.get("name") or about.get("itemprop") or "").lower()
        day = about.get("content", "")[:10]
        if name in _DATES and not self.published and re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            self.published = day


def read_html(html: str, url: str) -> Page:
    reader = _Reader()
    with contextlib.suppress(AssertionError):  # some broken pages; what was read so far is kept
        reader.feed(html)
        reader.close()
    text, main = tidy("".join(reader.everything)), tidy("".join(reader.main))
    if len(main) >= _FEW_CHARS:
        text = main
    title = " ".join(reader.title.split())[:200]
    return Page(url, title or site_title(url), text[:_MOST_CHARS], reader.published)


def site_title(url: str) -> str:
    return urlsplit(url).hostname or url


def tidy(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v\xa0]+", " ", text)
    lines = (line.strip(" |") for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# --- the parts that matter ---

_PASSAGE = 700


def terms(*texts: str) -> set[str]:
    """Words worth looking for. Short ones only if they are numbers or abbreviations."""
    words = re.findall(r"\w+", " ".join(texts))
    return {w.casefold() for w in words if len(w) > 3 or w.isupper() or w.isdigit()}


def passages(text: str) -> list[str]:
    """The text in pieces of about the same size, cut between lines or sentences."""
    pieces: list[str] = []
    current = ""
    for line in re.split(r"\n+|(?<=[.!?])\s+(?=\S)", text):
        for start in range(0, max(1, len(line)), _PASSAGE):
            part = line[start : start + _PASSAGE]
            if current and len(current) + len(part) > _PASSAGE:
                pieces.append(current)
                current = ""
            current = f"{current}\n{part}" if current else part
    return [piece for piece in [*pieces, current] if piece.strip()]


def pick(
    text: str, wanted: set[str], room: int, *, keep: Callable[[str], bool] = lambda passage: True
) -> str:
    """The beginning and the passages with most of the wanted words, in the order of the page.

    This is why a long page costs no more tokens than a short one.
    """
    pieces = [piece for piece in passages(text) if keep(piece)]
    words = [terms(piece) for piece in pieces]
    # A word that is everywhere on the page says little about where to look.
    weight = {w: 1 / (1 + sum(w in found for found in words)) for w in wanted}
    value = [sum(weight[w] for w in found & wanted) for found in words]
    order = sorted(range(len(pieces)), key=lambda n: (n != 0, -value[n], n))
    taken: set[int] = set()
    for number in order:
        if room >= len(pieces[number]):
            room -= len(pieces[number])
            taken.add(number)
    result = ""
    for number in sorted(taken):
        gap = "\n" if number - 1 in taken or not result else "\n[...]\n"
        result += f"{gap}{pieces[number]}"
    return result.strip()
