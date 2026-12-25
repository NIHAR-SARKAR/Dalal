"""`/browser` and `dalal browser`: set the browser up, turn it on or off, and use it by hand."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from rich.text import Text

from dalal.browser.driver import (
    BrowserError,
    driver_folder,
    fetch_driver,
    find_browser,
    install_browser,
)
from dalal.browser.duckduckgo import PAGE
from dalal.browser.search import SERVICE
from dalal.browser.session import is_web
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, Choice, confirm
from dalal.cli.render import safe_text
from dalal.storage.config import read_browser, save_user_config

OPTIONS = {
    "open": "Open a window to sign in or look yourself: open github.com",
    "search": "Search the web without the model: search WORDS",
    "on": "Let the model search and use web pages",
    "off": "No web pages in chats and tasks",
    "forget": "Delete the sign-ins that are kept",
}
_START = "https://duckduckgo.com"
_LINUX = (
    " It may lack system libraries here, so this is better: sudo apt install chromium"
    if sys.platform == "linux"
    else ""
)


async def browser(setup: Setup, tools: BrowserTools, rest: str = "") -> None:
    """`/browser`, with or without words after it."""
    word, _, text = rest.partition(" ")
    text = text.strip()
    try:
        if not rest:
            await _menu(setup, tools)
        elif word == "open":
            await open_window(setup, tools, text)
        elif word == "search" and text:
            await _search(setup, tools, text)
        elif word in {"on", "off"}:
            await _switch(setup, tools, word == "on")
        elif word == "forget":
            await forget_sign_ins(setup, tools)
        else:
            setup.note("Use /browser, or add: open, search WORDS, on, off, forget.", "warning")
    except BrowserError as exc:
        setup.note(str(exc), "error", setup.glyphs.cross)


async def _menu(setup: Setup, tools: BrowserTools) -> None:
    setup.heading("BROWSER")
    if not tools.browser.available and not await prepare(setup, tools):
        return
    program = tools.browser.program
    setup.note(f"Dalal uses {program.stem if program else 'no browser'}, apart from your own tabs.")
    page = tools.browser.search_url
    second = "" if page else f", or to {search_site(SERVICE)} if that fails"
    setup.note(f"The words of a search go to {search_site(page or PAGE)}{second}.")
    while True:
        saved = read_browser(setup.config_path)
        kept = tools.browser.sign_ins.exists()
        choices: list[Choice[Callable[[Setup, BrowserTools], Awaitable[None]] | None]] = [
            Choice(open_window, "Open a window", "to sign in somewhere, or to look yourself"),
            Choice(
                _toggle_window,
                "Hide the window while Dalal works"
                if saved.visible
                else "Show the window while Dalal works",
                "it is shown now" if saved.visible else "it is hidden now",
            ),
            Choice(_turn, "Turn it off" if tools.on else "Turn it on", "for chats and tasks"),
        ]
        if kept:
            choices.append(Choice(forget_sign_ins, "Forget the sign-ins", "log out everywhere"))
        choices.append(Choice(None, "Done"))
        try:
            step = await setup.prompts.select("What would you like to do?", choices)
        except Cancelled:
            return
        if step is None:
            return
        try:
            await step(setup, tools)
        except Cancelled:
            continue
        except BrowserError as exc:
            setup.note(str(exc), "error", setup.glyphs.cross)


async def prepare(setup: Setup, tools: BrowserTools) -> bool:
    """Get what is missing, after asking. Returns whether the browser can be used."""
    data = tools.browser.data
    if driver_folder(data) is None:
        if not await confirm(
            setup.prompts,
            "Get the browser part?",
            help="About 50 MB, once. It is Playwright by Microsoft, free and open source.",
        ):
            return False
        with setup.busy("Getting the browser part"):
            await asyncio.to_thread(fetch_driver, data)
    if tools.browser.program is None:
        if not await confirm(
            setup.prompts,
            "Get Chromium too?",
            help="No Chrome, Edge, Brave or Chromium was found. It is about 200 MB." + _LINUX,
        ):
            return False
        with setup.busy("Getting Chromium"):
            await asyncio.to_thread(install_browser, data)
    with setup.busy("Starting it once"):
        await tools.browser.start()
    found = find_browser(data) or tools.browser.program
    setup.note(f"Ready, with {found.stem if found else 'a browser'}.", "primary", setup.glyphs.tick)
    return True


async def open_window(setup: Setup, tools: BrowserTools, address: str = "") -> None:
    url = address if "://" in address else f"https://{address}" if address else _START
    if not is_web(url):
        raise BrowserError("Only web addresses can be opened, such as github.com.")
    if not tools.browser.available and not await prepare(setup, tools):
        return
    try:
        with setup.busy("Opening a window"):
            await tools.browser.show(url)
        await setup.prompts.select(
            "The window is open. What now?",
            [Choice(True, "I am finished", "keep my sign-ins and close the window")],
            help="Sign in where you like. What you type there does not go to the model.",
        )
    except Cancelled:
        pass
    finally:
        await tools.browser.close()
        tools.browser.visible = read_browser(setup.config_path).visible
    setup.note("Your sign-ins are kept for chats and tasks.", "primary", setup.glyphs.tick)


async def _search(setup: Setup, tools: BrowserTools, words: str) -> None:
    page = tools.browser.search_url
    if page and not tools.browser.available and not await prepare(setup, tools):
        return
    with setup.busy("Searching"):
        hits = await tools.browser.search(words)
    setup.console.print()
    for hit in hits:
        setup.show(Text(f"  {safe_text(hit.title)}", "primary"))
        setup.console.print(Text(f"  {safe_text(hit.url)}", "muted"), soft_wrap=True)
        if hit.text:
            text = " ".join(hit.text.split())[:200]
            setup.console.print(Text(f"  {safe_text(text)}"))
        setup.console.print()


async def _turn(setup: Setup, tools: BrowserTools) -> None:
    await _switch(setup, tools, not tools.on)


async def _switch(setup: Setup, tools: BrowserTools, on: bool) -> None:
    if on and not tools.browser.available and not await prepare(setup, tools):
        return
    await turn_web(setup, tools, on)


async def turn_web(setup: Setup, tools: BrowserTools, on: bool) -> None:
    tools.on = on
    if not on:
        await tools.browser.close()
    _save(setup, enabled=on)
    text = "The model can search and use web pages" if on else "The browser is off"
    setup.note(f"{text}, here and in new chats and tasks.", "primary", setup.glyphs.tick)


async def _toggle_window(setup: Setup, tools: BrowserTools) -> None:
    await show_window(setup, tools, not read_browser(setup.config_path).visible)


async def show_window(setup: Setup, tools: BrowserTools, visible: bool) -> None:
    _save(setup, visible=visible)
    await tools.browser.close()  # it starts again as wanted
    tools.browser.visible = visible
    text = "You see what Dalal does, and can take over" if visible else "Dalal works out of sight"
    setup.note(f"{text}. Scheduled tasks never show a window.", "primary", setup.glyphs.tick)


async def ask_sign_ins(setup: Setup, tools: BrowserTools) -> None:
    """Sign in somewhere, or forget where the user did."""
    if tools.browser.sign_ins.exists():
        steps: list[Choice[Callable[[Setup, BrowserTools], Awaitable[None]]]] = [
            Choice(open_window, "Open a window", "to sign in somewhere, or to look yourself"),
            Choice(forget_sign_ins, "Forget the sign-ins", "log out everywhere"),
        ]
        await (await setup.prompts.select("Sign-ins", steps))(setup, tools)
    else:
        await open_window(setup, tools)


async def ask_search_page(setup: Setup, tools: BrowserTools) -> None:
    before = tools.browser.search_url

    def problem(answer: str) -> str | None:
        good = answer in {"", "-"} or (is_web(answer) and "{}" in answer)
        return None if good else "Enter an address with {} where the words go."

    url = await setup.prompts.text(
        "Search page",
        help="Your own, such as https://search.example.com/?q={}. "
        + ("A single - goes back to DuckDuckGo." if before else "Enter keeps DuckDuckGo."),
        default=before,
        check=problem,
    )
    if url == before:
        return
    tools.browser.search_url = "" if url == "-" else url
    _save(setup, search_url=tools.browser.search_url)
    place = search_site(url) if tools.browser.search_url else "DuckDuckGo"
    setup.note(
        f"Dalal searches with {place}, here and in new chats and tasks.",
        "primary",
        setup.glyphs.tick,
    )


async def forget_sign_ins(setup: Setup, tools: BrowserTools) -> None:
    if not await confirm(setup.prompts, "Delete all sign-ins of Dalal's browser?", default=False):
        return
    await tools.browser.close(keep=False)
    tools.browser.forget_sign_ins()
    setup.note("Dalal's browser is signed out everywhere.", "primary", setup.glyphs.tick)


def _save(setup: Setup, **changes: Any) -> None:
    saved = read_browser(setup.config_path).model_dump(exclude_defaults=True) | changes
    save_user_config(setup.config_path, {"browser": saved})


def search_site(url: str) -> str:
    return (urlsplit(url).hostname or url).removeprefix("www.")
