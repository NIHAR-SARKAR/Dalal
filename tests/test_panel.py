"""The settings with tabs: moving, searching, changing, and what is drawn in which window."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import fragment_list_to_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.cells import cell_len

from dalal.cli.panel import OFF, ON, SWITCH, Group, Meter, Panel, Row, Tab
from dalal.cli.panel_view import Motion, PanelView
from dalal.cli.prompts import Cancelled, TerminalPrompts
from dalal.cli.theme import ASCII, DARK, LIGHT, UNICODE, Glyphs, Palette
from tests.test_cli_render import make_console

LEFT, RIGHT, UP, DOWN, ESC, ENTER = "\x1b[D", "\x1b[C", "\x1b[A", "\x1b[B", "\x1b", "\r"


def switch(name: str, cost: int, low: int, value: str = ON) -> Row:
    costs = {"normal": cost, "low": low}
    return Row(name, name.title(), value, f"about {name}", SWITCH, costs=costs)


def tabs(model: str = "m-one", mode: str = "smart") -> list[Tab]:
    files = Row("files", "Files", inside=(switch("read", 100, 60), switch("write", 80, 50)))
    run = switch("run", 200, 90)
    level = Row("tokens", "Token use", "normal", "", {"normal": "all advice", "low": "shorter"})
    return [
        Tab("Model", (Group("In use", (Row("model", "Model", model, "Pick one"),)),)),
        Tab("Tools", (Group("Tokens", (level,)), Group("Built in", (files, run)))),
        Tab("Chat", (Group("Safety", (Row("mode", "Ask", mode, "", {"smart": "", "auto": ""}),)),)),
    ]


METER = Meter("Tools", "tokens", 1000, "This chat so far: 10 in, 2 out")


def panel() -> Panel:
    return Panel(tabs(), METER)


def picture(
    shown: Panel,
    columns: int = 100,
    rows: int = 40,
    *,
    motion: Motion | None = None,
    now: float = 0.0,
    glyphs: Glyphs = UNICODE,
    palette: Palette = DARK,
) -> str:
    motion = motion or Motion(still=True)
    motion.watch(shown, now)
    return fragment_list_to_text(PanelView(palette, glyphs).draw(shown, motion, columns, rows))


# --- moving and changing ---


def test_moving_and_opening() -> None:
    it = panel()
    assert it.enter() is it.tabs[0].groups[0].rows[0]  # it has questions to ask
    it.turn(1)
    it.move(1)
    assert [r.key for r in it.rows()] == ["tokens", "files", "run"]
    assert it.enter() is None and [r.key for r in it.rows()][1:4] == ["files", "read", "write"]
    it.move(1)
    it.space()
    files = it.rows()[1]
    assert it.changes() == {"read": OFF} and it.value(files) == "1 of 2"
    it.move(-1)
    it.space()  # some are on, so all of them go on
    assert it.changes() == {}
    it.space()
    assert it.changes() == {"read": OFF, "write": OFF} and it.value(files) == OFF
    it.move(-2)
    assert it.active is not None and it.active.key == "run"  # from the first to the last
    it.turn(-2)
    assert it.tab == 2 and it.index == 0
    it.enter()
    it.enter()
    assert it.value(it.rows()[0]) == "smart"  # after the last value comes the first


def test_search_looks_in_all_tabs() -> None:
    it = panel()
    it.turn(1)
    it.move(2)
    for char in "about":
        it.type(char)
    assert [r.key for r in it.rows()] == ["read", "write", "run"]
    assert it.lines()[0].heading == "Tools"
    it.space()  # belongs to the words now
    for char in "write":
        it.type(char)
    assert it.query == "about write" and [r.key for r in it.rows()] == ["write"]
    it.enter()
    assert it.changes() == {"write": OFF}
    assert it.escape() is False and it.active is not None and it.active.key == "run"
    assert it.escape() is True
    it.type("zz")
    assert it.active is None and it.enter() is None
    it.type("  ")
    it.space()
    assert "Nothing matches" in picture(it)


def test_changes_stay_when_the_settings_are_read_again() -> None:
    """While a row asks its questions, other settings may change."""
    it = panel()
    it.turn(2)
    it.enter()
    it.show(tabs(model="m-two"), METER)
    assert it.changes() == {"mode": "auto"} and it.fresh == {"model"} and it.tab == 2
    it.show(tabs(mode="auto"), METER)  # saved meanwhile
    assert it.changes() == {}


def test_the_meter_counts_what_is_on() -> None:
    it = panel()
    assert it.tokens() == it.most_tokens() == 1380
    it.turn(1)
    it.enter()
    assert it.tokens() == 1200  # low: 60 + 50 + 90
    it.move(2)
    it.space()
    assert it.tokens() == 1110 and it.most_tokens() == 1380
    text = picture(it)
    assert "sends about 1,110 tokens" in text and "20% less" in text and "10 in, 2 out" in text


# --- drawing ---


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
@pytest.mark.parametrize("size", [(200, 60), (78, 24), (41, 24), (41, 15), (25, 8), (5, 3)])
def test_it_never_leaves_its_window(size: tuple[int, int], glyphs: Glyphs) -> None:
    it = panel()
    motion = Motion()
    for step in range(60):
        lines = picture(it, *size, motion=motion, now=step / 15, glyphs=glyphs).split("\n")
        assert len(lines) <= max(9, min(24, size[1] - 1))
        assert {cell_len(line) for line in lines} == {max(20, min(78, size[0] - 1))}
        if glyphs is ASCII:
            assert "".join(lines).isascii()
        steps: list[Callable[[], object]] = [
            it.space,
            it.enter,
            lambda: it.move(1),
            lambda: it.turn(1),
        ]
        steps[step % 4]()


def test_folder_and_small_window() -> None:
    it = panel()
    it.turn(1)
    top, names, below = picture(it, 41, 24).split("\n")[:3]
    assert top.strip() == "╭───────╮" and "│ Tools │" in names and below.startswith("───")
    assert top.index("╭") == names.index("│") == below.index("╯")
    small, wide = picture(it, 41, 24), picture(it, 78, 24)
    assert "Each request: about" in small and "Every request sends about" in wide
    assert "━━● on" in small and small.count("━") < wide.count("━")
    it.type("x")
    assert "╭" not in picture(it)  # a search is not in one of the tabs


def test_long_and_wide_texts_are_cut() -> None:
    model = Row("model", "Modèle 模型" * 9, "名前" * 60, "Größe\n" * 80)
    it = Panel([Tab("Model", (Group("In use", (model,)),))])
    for columns in (30, 41, 78, 79, 80):
        lines = picture(it, columns).split("\n")
        assert {cell_len(line) for line in lines} == {min(78, columns - 1)}
        assert sum("…" in line for line in lines) >= 2


def test_more_rows_than_fit_scroll() -> None:
    rows = tuple(Row(f"r{n}", f"Row {n}", "x") for n in range(40))
    it = Panel([Tab("Many", (Group("All", rows),))])
    assert "↓ " in picture(it)
    it.page(len(rows))
    text = picture(it)
    assert "Row 39" in text and "Row 1 " not in text and "more" in text


# --- what moves ---


def test_everything_settles() -> None:
    """After an effect, the picture is that of a terminal where nothing moves."""
    it = panel()
    motion = Motion()
    begin = picture(it, motion=motion, now=100.0)
    assert begin.replace("\n", "").strip(" ━") == ""  # it opens as a line of light
    picture(it, motion=motion, now=101.0)
    it.turn(1)
    during = picture(it, motion=motion, now=101.0)
    assert "Token use" not in during and "Tools" in during
    folder = during.split("\n")[0].index("╭")
    settled = picture(it, motion=motion, now=110.0)
    assert folder < settled.split("\n")[0].index("╭")  # it glides from the tab before
    assert settled == picture(it)


def test_the_meter_runs_to_its_new_number() -> None:
    it = panel()
    it.turn(1)
    motion = Motion()
    picture(it, motion=motion, now=10.0)
    picture(it, motion=motion, now=20.0)
    it.enter()
    assert "1,380 tokens" in picture(it, motion=motion, now=20.0)
    between = motion.tokens(1200, 20.3)
    assert 1200 < between < 1380 and "1,200 tokens" in picture(it, motion=motion, now=30.0)


def test_it_comes_back_without_opening_again() -> None:
    it = panel()
    it.visits = 2
    it.show(tabs(model="m-two"), METER)
    motion = Motion()
    text = picture(it, motion=motion, now=5.0)
    assert "Model" in text and "m-two" not in text  # the new value is deciphered
    assert "m-two" in picture(it, motion=motion, now=6.0)


# --- in the terminal ---


class Window(DummyOutput):
    def __init__(self, columns: int = 80, rows: int = 25) -> None:
        self.size = Size(rows=rows, columns=columns)

    def get_size(self) -> Size:
        return self.size


async def browse(it: Panel, *keys: str, animate: bool = True, **options: Any) -> Row | None:
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Window()):
        prompts = TerminalPrompts(make_console(), lambda: DARK, UNICODE, animate=animate)
        task = asyncio.create_task(prompts.browse(it, **options))
        for key in keys:
            pipe.send_text(key)
            await asyncio.sleep(0.1 if key == ESC else 0.01)
        async with asyncio.timeout(10):
            return await task


@pytest.mark.parametrize("animate", [True, False])
async def test_keys(animate: bool) -> None:
    it = panel()
    assert await browse(it, RIGHT, ENTER, DOWN, " ", ESC, animate=animate) is None
    assert it.changes() == {"tokens": "low", "read": OFF, "write": OFF}
    assert it.visits == 1
    row = await browse(it, "m", "o", "d", ENTER, animate=animate)
    assert row is not None and row.key == "model" and it.visits == 2
    it.escape()
    await browse(it, "\t", "\x1b[Z", "\x1b[200~ask\x1b[201~", ENTER, ESC, ESC, animate=animate)
    assert it.changes()["mode"] == "auto"
    with pytest.raises(Cancelled):
        await browse(it, "x", "\x7f", "\x03", animate=animate)


async def test_a_change_of_the_look_shows_at_once() -> None:
    asked: list[str] = []

    def palette() -> Palette:
        asked.append("palette")
        return LIGHT

    await browse(panel(), ESC, palette=palette, moves=lambda: False)
    assert asked
