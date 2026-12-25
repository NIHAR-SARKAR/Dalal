"""Searching with DuckDuckGo's page for browsers without scripts. It is free and needs no key.

Dalal says who it is and asks once. If the page wants proof that a person is searching, that is
the end of it: nothing here pretends to be a browser.
"""

from __future__ import annotations

from collections.abc import Iterator
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from dalal import __version__
from dalal.browser.driver import BrowserError
from dalal.browser.search import Hit, NothingFound
from dalal.loading import finished, in_background

PAGE = "https://html.duckduckgo.com/html/"
_AGENT = f"dalal/{__version__} (console program; searches for one person)"
_SECONDS = 15
LONGEST = 70
"""Characters of a search. The page wants proof of a person for long ones (84 when tried)."""


async def search_duckduckgo(query: str, count: int, *, url: str = PAGE) -> list[Hit]:
    """Raises BrowserError. The words of the search go to DuckDuckGo, and nothing else."""
    await finished(in_background(_load))
    import httpx2

    try:
        async with httpx2.AsyncClient(
            headers={"User-Agent": _AGENT}, timeout=_SECONDS, follow_redirects=True
        ) as http:
            answer = await http.get(url, params={"q": query})
    except httpx2.HTTPError as exc:
        raise BrowserError(f"DuckDuckGo could not be reached: {type(exc).__name__}.") from exc
    hits = list(read_page(answer.text))[:count]
    if hits:
        return hits
    if answer.status_code == 200 and "no-results" in answer.text:
        raise NothingFound(f"Nothing was found for {query!r}. Try other words.")
    raise BrowserError("DuckDuckGo gave no results. It may want proof that a person is searching.")


def _load() -> None:
    import httpx2  # noqa: F401


def read_page(text: str) -> Iterator[Hit]:
    reader = _Reader()
    reader.feed(text)
    reader.close()
    seen: set[str] = set()
    for title, link, about in reader.rows:
        url = _target(link)
        title = " ".join(title.split())
        if url and title and url not in seen:
            seen.add(url)
            yield Hit(title[:200], url, " ".join(about.split()))


def _target(link: str) -> str:
    """The website behind a link of the results. Adverts have no such address and are left out."""
    url = parse_qs(urlsplit(link).query).get("uddg", [""])[0]
    host = urlsplit(url).hostname or ""
    if not url.startswith(("http://", "https://")) or host.endswith("duckduckgo.com"):
        return ""
    return url


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._part: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        values = dict(attrs)
        kinds = (values.get("class") or "").split()
        if "result__a" in kinds:
            self.rows.append(["", values.get("href") or "", ""])
            self._part = 0
        elif "result__snippet" in kinds and self.rows:
            self._part = 2

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._part = None

    def handle_data(self, data: str) -> None:
        if self._part is not None:
            self.rows[-1][self._part] += data
