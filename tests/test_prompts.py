"""Menus and typed answers, with keys sent through a pipe."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.formatted_text.utils import fragment_list_to_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from dalal.cli.prompts import (
    Cancelled,
    Choice,
    Menu,
    TerminalPrompts,
    Tree,
    confirm,
    menu_text,
    show_heading,
    split_words,
)
from dalal.cli.theme import ASCII, DARK, UNICODE
from tests.test_cli_render import make_console, output

FRUIT = [Choice(n, n, h) for n, h in (("apple", "red"), ("banana", ""), ("pineapple", "spiky"))]
UP, DOWN = "\x1b[A", "\x1b[B"


async def press(keys: str, ask: Callable[[TerminalPrompts], Awaitable[Any]]) -> tuple[Any, str]:
    console = make_console()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(keys)
        prompts = TerminalPrompts(console, lambda: DARK, UNICODE, animate=False, env={})
        answer = await asyncio.wait_for(ask(prompts), 5)
    return answer, output(console)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("\r", "banana"),
        (DOWN + "\r", "pineapple"),
        (DOWN * 2 + "\r", "apple"),
        (UP * 2 + "\r", "pineapple"),
        ("p\r", "pineapple"),
        ("z\r", "banana"),
    ],
)
async def test_select(keys: str, expected: str) -> None:
    answer, printed = await press(keys, lambda p: p.select("Fruit", FRUIT, default="banana"))
    assert answer == expected and f"✓ Fruit  {expected}" in printed


async def test_search_and_other_answers() -> None:
    def ask(prompts: TerminalPrompts) -> Awaitable[str]:
        return prompts.select("Fruit", FRUIT, search=True, other=lambda text: text.upper())

    assert (await press("app\r", ask))[0] == "apple"
    assert (await press("app" + DOWN + "\r", ask))[0] == "pineapple"
    assert (await press("spiky\r", ask))[0] == "pineapple"
    assert (await press("kiwi\r", ask))[0] == "KIWI"
    assert (await press("kiwi" + "\x7f" * 4 + "ban\r", ask))[0] == "banana"
    # Without `other`, Enter does nothing until something matches.
    only = await press("kiwi\r" + "\x7f" * 4 + "\r", lambda p: p.select("F", FRUIT, search=True))
    assert only[0] == "apple"


async def test_select_many() -> None:
    def ask(prompts: TerminalPrompts) -> Awaitable[list[str]]:
        return prompts.select_many("Fruit", FRUIT, chosen=["banana"])

    assert (await press(" " + DOWN + " \r", ask))[0] == ["apple"]
    answer, printed = await press(DOWN + " \r", ask)
    assert answer == [] and "Fruit  none" in printed


RIGHT, LEFT = "\x1b[C", "\x1b[D"
SERVER = Choice("chai__*", "chai", "3 tools", inside=(Choice("chai__scan", "scan", "look at ports"),
    Choice("chai__report", "report"), Choice("chai__stop", "stop")))  # fmt: skip
FILES = Choice("Files", "Files", inside=(Choice("read", "read"), Choice("write", "write")),
    whole=False)  # fmt: skip
TOOLS = [FILES, SERVER, Choice("shell", "shell")]


@pytest.mark.parametrize(
    ("keys", "chosen", "expected"),
    [
        (DOWN + " \r", [], ["chai__*"]),  # all of a server, also what it adds later
        (" \r", [], ["read", "write"]),
        (DOWN + "\r" + DOWN + " \r", [], ["chai__scan"]),  # the first Enter opens it
        (DOWN + RIGHT + DOWN * 2 + " " + LEFT + "\r", [], ["chai__report"]),
        (DOWN + RIGHT + DOWN + " \r", ["chai__*"], ["chai__report", "chai__stop"]),
        ("port \r", ["read"], ["read", "chai__scan"]),  # typing searches in all
        ("\r\r", ["read", "write"], ["read", "write"]),
        (DOWN * 2 + " \r", ["read", "chai__stop"], ["read", "chai__stop", "shell"]),
    ],
)
async def test_a_list_that_opens(keys: str, chosen: list[str], expected: list[str]) -> None:
    answer, _ = await press(keys, lambda p: p.select_many("Tools", TOOLS, chosen=chosen))
    assert answer == expected


def test_a_list_that_opens_says_what_is_in_it() -> None:
    menu = Tree(TOOLS, ["chai__scan"])
    text = fragment_list_to_text(menu_text(menu, "Tools", "", DARK, ASCII, 9.0))
    assert "1 of 3" in text and "scan" not in text and "> open" in text and text.isascii()
    menu.move(1)
    menu.fold(True)
    text = fragment_list_to_text(menu_text(menu, "Tools", "", DARK, ASCII, 9.0))
    assert "* scan" in text and "o report" in text
    menu.toggle()
    assert "all 3" in fragment_list_to_text(menu_text(menu, "Tools", "", DARK, ASCII, 9.0))


@pytest.mark.parametrize("key", ["\x1b", "\x03", "\x04"])
async def test_leaving_a_question(key: str) -> None:
    asks: list[Callable[[TerminalPrompts], Awaitable[Any]]] = [
        lambda p: p.select("Fruit", FRUIT),
        lambda p: p.text("Name"),
    ]
    for ask in asks:
        with pytest.raises(Cancelled):
            await press(key, ask)


async def test_text() -> None:
    assert (await press(" hi \r", lambda p: p.text("Name")))[0] == "hi"
    assert (await press("\r", lambda p: p.text("Name", default="Ada")))[0] == "Ada"
    secret, printed = await press("hunter2\r", lambda p: p.text("Key", hidden=True))
    assert secret == "hunter2" and "hunter2" not in printed and "hidden" in printed

    def number(answer: str) -> str | None:
        return None if answer.isdecimal() else "Enter a number."

    assert (await press("x\r\x7f7\r", lambda p: p.text("Age", check=number)))[0] == "7"


async def test_confirm() -> None:
    assert (await press("\r", lambda p: confirm(p, "Sure?", default=False)))[0] is False
    assert (await press("y\r", lambda p: confirm(p, "Sure?", default=False)))[0] is True


def test_long_lists_scroll() -> None:
    menu = Menu([Choice(n, f"row {n}") for n in range(30)], rows=5)
    for index, above, below in ((0, 0, 25), (15, 13, 12), (29, 25, 0)):
        menu.index = index
        rows, hidden_above, hidden_below = menu.window()
        assert (hidden_above, hidden_below, len(rows)) == (above, below, 5)
        assert [n for n, active in rows if active] == [index]
    menu.page(-1)
    assert menu.index == 24
    menu.move(10)
    assert menu.index == 4


def test_labels_cannot_control_the_terminal() -> None:
    menu = Menu([Choice(1, "evil\x1b[2J", "hint\x07")])
    text = fragment_list_to_text(menu_text(menu, "Pick", "", DARK, ASCII, 9.0))
    assert "\x1b" not in text and "\x07" not in text and text.isascii()


def test_rows_appear_one_after_another() -> None:
    menu = Menu(FRUIT)
    first = fragment_list_to_text(menu_text(menu, "Pick", "", DARK, ASCII, 0.0))
    last = fragment_list_to_text(menu_text(menu, "Pick", "", DARK, ASCII, 1.0))
    assert "apple" not in first and "apple" in last and "banana" in last
    assert first.split("\n")[3].strip() == ""  # the second row has not begun
    assert first.count("\n") == last.count("\n")


def test_split_words_and_heading() -> None:
    assert split_words(r'"C:\my dir\a.exe" --x=1') == [r"C:\my dir\a.exe", "--x=1"]
    for width in (20, 80):
        console = make_console(width=width)
        show_heading(console, DARK, UNICODE, "SETUP")
        assert "SETUP" in output(console)
