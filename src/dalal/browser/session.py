"""One browser, started when it is first needed. Works hidden or in a window of its own.

Sign-ins are kept as a file with cookies and not as a browser profile, because only one program at a
time can use a profile, and a scheduled task may run next to a chat.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import re
import sys
import time
from collections.abc import AsyncIterator, Collection, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote_plus, urldefrag, urlsplit

from dalal.browser.driver import BrowserError, driver_folder, find_browser, use_driver
from dalal.browser.duckduckgo import LONGEST, search_duckduckgo
from dalal.browser.search import Hit, NothingFound, search_service
from dalal.loading import finished, in_background
from dalal.storage.keyfile import SIGN_INS
from dalal.tools.shell import clean_env

if TYPE_CHECKING:
    from playwright.async_api import Browser as Program
    from playwright.async_api import BrowserContext, Page, Playwright, Response

PART_CHARS = 8_000
LOOK_CHARS = 10_000
_PAGE_MS = 30_000
_ACT_MS = 10_000
_SETTLE_MS = 3_000
_SAVE_SECONDS = 2.0
_TAB_SECONDS = 5.0
_SEARCH_GAP = 2.0
_SECOND_SECONDS = 600.0
"""How long searches go to Exa after DuckDuckGo failed."""
"""A busy computer can take long to open a tab."""
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)
_REF = re.compile(r"(?:f\d+)?e\d+")

Action = Literal["click", "type", "choose", "press", "back"]


@dataclass(frozen=True)
class PageText:
    title: str
    url: str
    text: str
    part: int
    parts: int


_RESULTS = """
rows => rows.map(row => {
    const link = row.querySelector('h2 a, h3 a') || row.querySelector('a[href]');
    const text = row.querySelector('p');
    return [(row.querySelector('h2, h3') || link)?.textContent || '', link?.href || '',
            text?.textContent || ''];
})
"""
_OTHER_RESULTS = """
links => links.map(link => [link.textContent || '', link.href, ''])
"""
_TEXT = """
() => {
    const all = document.body ? document.body.innerText.trim() : '';
    const main = document.querySelector('main, [role=main], article');
    const text = main ? main.innerText.trim() : '';
    const before = text.length < 400 ? 0 : all.indexOf(text);
    if (before < 1500) return [all];
    // A long menu comes first. Put it last, so that the first part has what the page is about.
    return [all.slice(before) + '\\n\\n[Above this on the page:]\\n' + all.slice(0, before)];
}
"""
_OPENS_TAB = "element => !!element.closest('a[target=_blank]')"
_LINKS = "links => links.slice(0, 2000).map(link => link.href)"


class Browser:
    """Pages for one chat, run or task. One call at a time uses it."""

    def __init__(
        self,
        data: Path,
        *,
        visible: bool = False,
        search_url: str = "",
        program: Path | None = None,
        hidden_env: Collection[str] = (),
    ) -> None:
        self.data = data
        self.visible = visible
        self.search_url = search_url
        self._searching = asyncio.Lock()
        self._next_search = 0.0
        self._second_until = 0.0
        self._first_problem = ""
        self._program = program
        self._hidden_env = hidden_env  # may grow when the chat switches to another model
        self._seen: set[str] = set()
        self._typed: set[str] = set()
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Program | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._tab_opened = asyncio.Event()
        self._saver: asyncio.Task[None] | None = None
        self._text = ""
        self._snapshot = ""
        self._version: int | None = None

    @property
    def available(self) -> bool:
        """Whether it could start. Quick, and starts nothing."""
        return driver_folder(self.data) is not None and self.program is not None

    @property
    def program(self) -> Path | None:
        return self._program or find_browser(self.data)

    @property
    def sign_ins(self) -> Path:
        return self.data / SIGN_INS

    @property
    def is_open(self) -> bool:
        return self._context is not None

    @property
    def address(self) -> str:
        """Where the open page is. Empty if there is none."""
        return self._page.url if self._page is not None and not self._page.is_closed() else ""

    # --- which addresses are known ---

    def trust_links(self, text: str) -> None:
        """Addresses the user typed. The model may open them without asking again."""
        self._typed.update(_plain(url.rstrip(".,;:!?")) for url in _URL.findall(text))

    def _note(self, urls: Iterable[str]) -> None:
        self._seen.update(map(_plain, urls))

    def knows(self, url: str) -> bool:
        """Whether this exact address came from the user, a search or a page.

        The model did not make it up then, so opening it cannot carry anything out that it has read.
        """
        plain = _plain(url)
        return plain in self._typed or (plain in self._seen and not is_private(url))

    # --- what the tools do ---

    async def search(self, query: str, count: int = 6) -> list[Hit]:
        """With the search service, or on the search page that the user chose."""
        if self.search_url:
            hits = await self._search_page(query, count)
        else:
            hits = await self._search_services(query, count)
        self._note(hit.url for hit in hits)
        return hits

    async def _search_services(self, query: str, count: int) -> list[Hit]:
        """DuckDuckGo, or Exa for long searches, and for a while if DuckDuckGo fails."""
        if len(query) > LONGEST:
            try:
                return await search_service(query, count)
            except NothingFound:
                raise
            except BrowserError as exc:
                raise BrowserError(f"{exc} Search again with at most 8 words.") from exc
        async with self._searching:  # many searches at once are refused, so each waits its turn
            if time.monotonic() >= self._second_until:
                await asyncio.sleep(self._next_search - time.monotonic())
                try:
                    return await search_duckduckgo(query, count)
                except NothingFound:
                    raise
                except BrowserError as exc:
                    self._first_problem = str(exc)
                    self._second_until = time.monotonic() + _SECOND_SECONDS
                finally:
                    self._next_search = time.monotonic() + _SEARCH_GAP
        try:
            return await search_service(query, count)
        except NothingFound:
            raise
        except BrowserError as exc:
            self._second_until = 0.0
            raise BrowserError(f"{self._first_problem} {exc}") from exc

    async def _search_page(self, query: str, count: int) -> list[Hit]:
        async with self._ready() as page:
            url = self.search_url.replace("{}", quote_plus(query))
            await self._go(page, url)
            await self._settle(page)
            rows = await self._ask(page, ".result", _RESULTS)
            if not rows:
                rows = await self._ask(page, "main a[href], body a[href]", _OTHER_RESULTS)
            hits = list(_hits(rows, own=urlsplit(page.url).hostname or ""))[:count]
            if not hits:
                raise BrowserError(
                    f"The search on {urlsplit(url).hostname} gave no results. It may want proof "
                    "that a person is searching. Only the user can do that: /browser open shows "
                    "the page in a window."
                )
            return hits

    async def open(self, url: str, part: int = 1) -> PageText:
        async with self._ready() as page:
            if part == 1 or urldefrag(page.url).url != urldefrag(url).url or not self._text:
                response = await self._go(page, url)
                await self._settle(page)
                await self._stay_outside(page, url)
                if response is not None and response.status >= 400:
                    raise BrowserError(f"{url} answered with the error {response.status}.")
                await self._read(page)
            parts = max(1, -(-len(self._text) // PART_CHARS))
            if part > parts:
                raise BrowserError(f"The page has only {parts} part{'' if parts == 1 else 's'}.")
            text = self._text[(part - 1) * PART_CHARS : part * PART_CHARS]
            return PageText(await page.title(), page.url, text, part, parts)

    async def look(self, find: str = "") -> str:
        """What is on the open page, with a reference for each thing that can be used."""
        async with self._ready() as page:
            if page.url == "about:blank":
                raise BrowserError("No page is open yet. Open one first.")
            return await self._look(page, find)

    def describe(self, ref: str) -> str | None:
        """The line about this reference when the page was last looked at."""
        mark = f"[ref={ref}]"
        found = (line for line in self._snapshot.splitlines() if mark in line)
        return next((line.partition(mark)[0].strip(" -") for line in found), None)

    async def act(self, action: Action, ref: str = "", text: str = "") -> str:
        """Do one thing on the page. Returns how the page looks then."""
        async with self._ready() as page:
            before, new_tab = page.url, False
            if action == "back":
                await page.go_back(wait_until="domcontentloaded", timeout=_PAGE_MS)
            elif action == "press":
                await page.keyboard.press(text)
            else:
                if not _REF.fullmatch(ref):
                    raise BrowserError(f"{ref!r} is not a reference such as e12.")
                target = page.locator(f"aria-ref={ref}")
                if action == "click":
                    with contextlib.suppress(Exception):  # the click tells what is wrong
                        new_tab = await target.evaluate(_OPENS_TAB, timeout=1000)
                    self._tab_opened.clear()
                    await target.click(timeout=_ACT_MS)
                elif action == "choose":
                    await target.select_option(label=text, timeout=_ACT_MS)
                else:
                    await target.fill(text, timeout=_ACT_MS)
            await asyncio.sleep(0.2)  # a click may only now start to load another page
            if new_tab:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._tab_opened.wait(), _TAB_SECONDS)
            page = self._page or page  # or have opened a new tab
            await self._settle(page)
            await self._stay_outside(page, before)
            await self._read(page)
            return await self._look(page)

    # --- for the user ---

    async def start(self) -> None:
        """Raises BrowserError if it does not start."""
        async with self._ready():
            pass

    async def show(self, url: str) -> None:
        """Open a window for the user, with the sign-ins so far. `close` ends it."""
        await self.close()
        self.visible = True
        async with self._ready() as page:
            await self._go(page, url)

    def forget_sign_ins(self) -> None:
        try:
            self.sign_ins.unlink(missing_ok=True)
        except OSError as exc:
            raise BrowserError(f"Cannot delete {self.sign_ins}: {exc}") from exc

    async def close(self, *, keep: bool = True) -> None:
        """Close the browser. With `keep`, sign-ins stay for the next time."""
        if self._saver is not None:
            self._saver.cancel()
            self._saver = None
        if keep:
            await self._save()
        browser, playwright = self._browser, self._playwright
        self._browser = self._context = self._page = self._playwright = None
        self._text = self._snapshot = ""
        with contextlib.suppress(Exception):  # it may have gone already
            if browser is not None:
                await asyncio.wait_for(browser.close(), 10)
        with contextlib.suppress(Exception):
            if playwright is not None:
                await asyncio.wait_for(playwright.stop(), 10)

    # --- inside ---

    @asynccontextmanager
    async def _ready(self) -> AsyncIterator[Page]:
        """The open page. Problems become messages that say what to do."""
        async with self._lock:
            api = await finished(in_background(_load))
            try:
                yield await self._start(api)
            except api.TimeoutError as exc:
                raise BrowserError("The page took too long. It may still be loading.") from exc
            except api.Error as exc:
                raise BrowserError(_explain(exc.message)) from exc

    async def _start(self, api: ModuleType) -> Page:
        if self._context is not None and self._browser is not None and self._browser.is_connected():
            if self._page is None or self._page.is_closed():
                self._page = await self._context.new_page()
            return self._page
        await self.close(keep=False)
        folder, program = driver_folder(self.data), self.program
        if folder is None or program is None:
            raise BrowserError("The browser is not set up yet. The user can do that with /browser.")
        if self.visible and sys.platform == "linux" and not _has_screen():
            raise BrowserError("This computer has no screen to show a window on.")
        use_driver(folder)
        self._playwright = await api.async_playwright().start()
        self._browser = await self._launch(self._playwright, program, api)
        self._context = await self._browser.new_context(
            accept_downloads=False,
            storage_state=self._saved(),
            no_viewport=True if self.visible else None,
        )
        self._context.on("page", self._new_tab)
        self._page = await self._context.new_page()
        if self.visible:
            self._saver = asyncio.create_task(self._keep_saving(), name="browser-sign-ins")
        return self._page

    async def _launch(self, playwright: Playwright, program: Path, api: ModuleType) -> Program:
        start = partial(
            playwright.chromium.launch,
            executable_path=program,
            headless=not self.visible,
            env={k: v for k, v in clean_env().items() if k not in self._hidden_env},
        )
        try:
            return await start(chromium_sandbox=True)
        except api.Error as exc:
            if sys.platform != "linux":
                raise BrowserError(_no_start(program, exc.message)) from exc
            # Containers, some WSL systems and the root user cannot have the browser's sandbox.
            try:
                return await start(chromium_sandbox=False)
            except api.Error as again:
                raise BrowserError(_no_start(program, again.message)) from again

    def _new_tab(self, page: Page) -> None:
        self._page = page
        self._tab_opened.set()

    async def _go(self, page: Page, url: str) -> Response | None:
        try:
            return await page.goto(url, wait_until="domcontentloaded", timeout=_PAGE_MS)
        except Exception as exc:
            if "interrupted by another navigation" not in str(exc):
                raise
        # The page before was still loading, for example because the user cancelled it.
        await self._settle(page)
        return await page.goto(url, wait_until="domcontentloaded", timeout=_PAGE_MS)

    async def _settle(self, page: Page) -> None:
        """Give a page a moment to finish. Many never do, so this never fails."""
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("load", timeout=_SETTLE_MS)
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=_SETTLE_MS // 3)

    async def _stay_outside(self, page: Page, start: str) -> None:
        """A website must not lead the model into the user's own network."""
        if is_web(page.url) and is_private(page.url) and not is_private(start):
            where = urlsplit(page.url).netloc
            await page.goto("about:blank")
            raise BrowserError(f"The page led to {where}, which is private, so it was not read.")

    async def _read(self, page: Page) -> None:
        (text,) = await self._ask(page, "html", _TEXT)
        self._text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\xa0]+", " ", text)).strip()
        self._note(await self._ask(page, "a[href]", _LINKS))

    async def _ask(self, page: Page, selector: str, script: str) -> Any:
        """Run a script on the page. Some pages load again by themselves in the middle of it."""
        for _ in range(3):
            with contextlib.suppress(Exception):
                return await page.eval_on_selector_all(selector, script)
            await self._settle(page)
        return await page.eval_on_selector_all(selector, script)

    async def _look(self, page: Page, find: str = "") -> str:
        self._snapshot = await page.aria_snapshot(mode="ai", timeout=_ACT_MS)
        secrets = await page.eval_on_selector_all(
            "input[type=password]", "fields => fields.map(field => field.value)"
        )
        for secret in filter(None, secrets):
            self._snapshot = self._snapshot.replace(secret, "[hidden]")
        text = _shorter(self._snapshot)
        if find:
            lines = [line.strip() for line in text.splitlines() if find.lower() in line.lower()]
            text = "\n".join(lines) or f"[nothing on the page contains {find!r}]"
        if len(text) > LOOK_CHARS:
            text = (
                text[:LOOK_CHARS].rpartition("\n")[0]
                + "\n[the rest is not shown, but find reaches it]"
            )
        return f"{await page.title()}\n{page.url}\n{text}"

    # --- sign-ins ---

    def _saved(self) -> Any:
        self._version = _changed(self.sign_ins)
        try:
            return json.loads(self.sign_ins.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    async def _save(self) -> None:
        if self._context is None:
            return
        if not self.visible and _changed(self.sign_ins) != self._version:
            return  # the user signed in or out meanwhile, and that is what counts
        with contextlib.suppress(Exception):  # the user may have closed the window
            state = await asyncio.wait_for(self._context.storage_state(), 10)
            await asyncio.to_thread(_write_private, self.sign_ins, json.dumps(state))
            self._version = _changed(self.sign_ins)

    async def _keep_saving(self) -> None:
        """The user may close the window, and then it is too late to ask for its cookies."""
        while True:
            await asyncio.sleep(_SAVE_SECONDS)
            await self._save()


def _load() -> ModuleType:
    from playwright import async_api

    return async_api


def _has_screen() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _plain(url: str) -> str:
    return urldefrag(url).url.rstrip("/")


def is_web(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def is_private(url: str) -> bool:
    """Whether this is an address of this computer or the local network."""
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".localhost", ".internal", ".lan"))


def _hits(rows: Iterable[tuple[str, str, str]], *, own: str) -> Iterable[Hit]:
    seen: set[str] = set()
    for title, link, text in rows:
        url, title = link, " ".join(title.split())
        host = urlsplit(url).hostname or ""
        if not is_web(url) or not title or url in seen or host == own:
            continue
        if not text and len(title) < 15:  # a menu entry of a search page that is not known
            continue
        seen.add(url)
        yield Hit(title[:200], url, " ".join(text.split())[:300])


def _shorter(snapshot: str) -> str:
    """Leave out what the model has no use for."""
    lines = []
    for line in snapshot.replace(" [cursor=pointer]", "").splitlines():
        _, found, url = line.partition("/url: ")
        if found and (len(url) > 150 or url.startswith(("javascript:", '"javascript:'))):
            continue
        lines.append(line)
    return "\n".join(lines)


def _explain(message: str) -> str:
    first = message.strip().splitlines()[0] if message.strip() else "unknown error"
    if "Download is starting" in message or "ERR_ABORTED" in message:
        return "This address is a file to download, and the browser tools read only pages."
    if "ERR_NAME_NOT_RESOLVED" in message:
        return "There is no website at this address, or there is no internet connection."
    if "has been closed" in message or "Connection closed" in message:
        return "The browser was closed. Try again to start it."
    return f"The browser reported: {first[:300]}"


def _no_start(program: Path, message: str) -> str:
    if "error while loading shared libraries" in message:
        return (
            "The browser cannot start, because Linux lacks libraries for it. Install it with your "
            "package manager, for example: sudo apt install chromium"
        )
    said = re.findall(r"\[err\] (.+)", message) or message.strip().splitlines()[:1] or ["no reason"]
    return f"{program.name} did not start: {said[-1][:300]}"


def _changed(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _write_private(path: Path, text: str) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary.unlink(missing_ok=True)
    with open(
        os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as file:
        file.write(text)
    temporary.replace(path)
