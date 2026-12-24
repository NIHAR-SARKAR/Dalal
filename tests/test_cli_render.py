from __future__ import annotations

import io
import math
import re
import time

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from dalal import __version__
from dalal.cli.animations import flip, light, meter, scrambled, working_line
from dalal.cli.effects import Painted, beam, decipher, power_off, reveal
from dalal.cli.home import SECONDS, Place, home, show_home
from dalal.cli.render import (
    TurnRenderer,
    approval_panel,
    describe_call,
    safe_text,
    split_finished,
)
from dalal.cli.theme import ASCII, DARK, LIGHT, UNICODE, Glyphs, pick_glyphs, pick_palette
from dalal.core import events as ev
from dalal.core.ports import Preview, Risk, ToolCheck, ToolRequest


def make_console(*, terminal: bool = False, width: int = 80, height: int = 25) -> Console:
    return Console(
        file=io.StringIO(),
        force_terminal=terminal,
        width=width,
        height=height,
        theme=DARK.rich(),
        color_system="truecolor" if terminal else None,
        legacy_windows=False,
        highlight=False,
    )


def output(console: Console) -> str:
    assert isinstance(console.file, io.StringIO)
    return console.file.getvalue()


def test_palette_choice() -> None:
    assert pick_palette("light", {}) is LIGHT
    assert pick_palette("auto", {}) is DARK
    assert pick_palette("auto", {"COLORFGBG": "0;15"}) is LIGHT
    assert pick_palette("dark", {"COLORFGBG": "0;15"}) is DARK
    assert (DARK.primary, LIGHT.primary) == ("#229977", "#1A7A5F")


def test_glyph_fallback() -> None:
    assert pick_glyphs("utf-8") is UNICODE
    assert pick_glyphs("cp1252") is ASCII
    assert pick_glyphs(None) is ASCII
    assert "".join((ASCII.tick, ASCII.cross, *ASCII.spinner, ASCII.prompt, ASCII.dot)).isascii()


PLACE = Place("model-a on azure", "C:/资料/project", "smart")
FACTS = [("loaded", "1 skill"), ("help", "type a request, / for commands")]


async def test_home_is_quick_and_skips_animation_when_asked() -> None:
    console = make_console(terminal=True)
    began = time.monotonic()
    await show_home(console, DARK, UNICODE, PLACE, FACTS, animate=True)
    assert time.monotonic() - began < SECONDS + 0.3
    plain = make_console()
    place = Place("model-a on azure", "C:/project", "smart")
    await show_home(plain, DARK, ASCII, place, FACTS, animate=False)
    assert "\x1b" not in output(plain) and output(plain).isascii()
    for text in ("D A L A L", ">_", "model-a on azure", "C:/project - smart", "1 skill"):
        assert text in output(plain)


@pytest.mark.parametrize("width", [20, 45, 80])
@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
def test_home_fits_and_keeps_its_height(width: int, glyphs: Glyphs) -> None:
    heights = set()
    for step in range(11):
        console = make_console(width=width)
        console.print(home(DARK, glyphs, PLACE, FACTS, width=width, done=step / 10))
        lines = output(console).rstrip("\n").split("\n")
        assert all(cell_len(line) <= width for line in lines)
        heights.add(output(console).count("\n"))
    assert len(heights) == 1  # nothing jumps while it plays
    assert f"v{__version__}" in output(console)


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
def test_home_keeps_the_mode_and_the_end_of_a_long_folder(glyphs: Glyphs) -> None:
    console = make_console(width=50)
    place = Place("model-a", "C:/资料/" + "very/long/" * 9 + "project", "smart")
    console.print(home(DARK, glyphs, place, FACTS, width=50))
    line = next(line for line in output(console).splitlines() if "smart" in line)
    assert f"long/project {glyphs.dot} smart" in line and "C:/" not in line
    assert cell_len(line) <= 50


def plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)


SECRET = Panel(Text("rm -rf build 资料\nsecond line"), title="Run a command")


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
def test_decipher_keeps_the_size_and_ends_with_the_text(glyphs: Glyphs) -> None:
    def drawn(done: float) -> list[str]:
        console = make_console(width=50)
        console.print(Painted(SECRET, decipher(done, DARK, ascii_only=glyphs.ascii_only)))
        return output(console).split("\n")

    whole = make_console(width=50)
    whole.print(SECRET)
    assert drawn(1.0) == output(whole).split("\n")
    assert "Run a command" not in "".join(drawn(0.0))
    assert "rm -rf build" not in "".join(drawn(0.3))
    for step in range(11):
        assert [cell_len(line) for line in drawn(step / 10)] == [50] * 4 + [0]


def test_reveal_leaves_exactly_what_print_would() -> None:
    long = Text("\n".join(f"step {i}" for i in range(40)))
    console, simple = make_console(terminal=True, height=12), make_console()
    reveal(console, long, DARK, UNICODE, animate=True, seconds=0.05)
    text = plain(output(console))
    assert [text.count(f"step {i}\n") for i in range(30)] == [1] * 30
    assert text.rstrip().endswith("step 39")
    reveal(simple, SECRET, DARK, UNICODE, animate=False)
    assert "\x1b" not in output(simple) and "rm -rf build" in output(simple)


def test_scrambled_text_keeps_its_width() -> None:
    text = "Allow this? 资料"
    assert scrambled(text, 1) == text == scrambled(text, math.inf)
    assert not scrambled(text, 0).strip("ABCDEFGHJKLMNPRSTUVXYZ0123456789#%&$ ")
    assert {cell_len(scrambled(text, step / 10)) for step in range(11)} == {cell_len(text)}


def test_light_stays_inside_the_word() -> None:
    assert light(5, math.inf, every=2) == (0, 0)
    for step in range(40):
        first, last = light(5, step / 10, every=2)
        assert 0 <= first <= last <= 5


def test_power_off_closes_and_leaves_nothing() -> None:
    sizes = []
    for step in range(11):
        console = make_console()
        console.print(beam(step / 10, DARK, ASCII, 40))
        sizes.append(len(output(console).strip()))
    assert sizes == sorted(sizes, reverse=True) and sizes[-1] == 1
    console = make_console()
    power_off(console, DARK, ASCII, animate=False)
    assert output(console) == ""


def test_flip_settles_on_the_text() -> None:
    line = Text("ready 资料", "bold")
    assert flip(line, 0, DARK, ascii_only=True).plain.strip() == "资料"
    assert flip(line, 1, DARK, ascii_only=True) is line
    assert cell_len(flip(line, 0.5, DARK, ascii_only=True).plain) == cell_len(line.plain)


def test_working_line() -> None:
    line = working_line(DARK, ASCII, 3.2, "shell ls", hint="Esc to cancel")
    assert line.plain == "| shell ls  3s - Esc to cancel"
    lines = [working_line(DARK, UNICODE, step / 10 + 0.01, "x").plain for step in range(8)]
    assert all(cell_len(line) == cell_len(lines[0]) and "\n" not in line for line in lines)
    assert len({line[:2] for line in lines}) == 8  # it turns


def test_meter() -> None:
    assert meter(0, ASCII) == ("", "----------")
    assert meter(0.01, ASCII) == ("=", "---------")
    assert meter(0.85, ASCII) == ("=========", "-")
    assert meter(3, ASCII) == ("==========", "")


def test_safe_text_shows_hidden_characters() -> None:
    assert safe_text("a\r\nb\tc") == "a\nb\tc"
    assert safe_text("\x1b[2Jrm\r-rf\u202e") == "\\x1b[2Jrm\\x0d-rf\\u202e"
    assert safe_text("\x1b[31mred\x1b[0m \x1b]0;title\x07x", strip_colours=True) == "red x"


@pytest.mark.parametrize(
    ("text", "finished"),
    [
        ("one", ""),
        ("one\n\n", ""),
        ("one\n\ntwo", "one\n\n"),
        ("```\na\n\nb\n", ""),
        ("```\na\n\nb\n```\n\nnext", "```\na\n\nb\n```\n\n"),
        ("1. a\n\n2. b\n\n3", ""),
        ("- a\n\n- b\n\nend", "- a\n\n- b\n\n"),
        ("a\n\n**bold**", "a\n\n"),
        ("a\n\n    code", ""),
    ],
)
def test_split_finished(text: str, finished: str) -> None:
    assert split_finished(text) == (finished, text[len(finished) :])


def test_describe_call() -> None:
    assert describe_call("shell", {"command": "ls\nrm x"}) == "shell ls ..."
    assert describe_call("read_file", {"path": "a\x1b.py"}) == "read_file a\\x1b.py"
    assert describe_call("other", {"n": 1}) == "other"


def run_turn(console: Console, *events: ev.AgentEvent, animate: bool = False) -> str:
    renderer = TurnRenderer(console, DARK, UNICODE, animate=animate)
    renderer.start()
    for event in events:
        renderer.handle(event)
    renderer.stop()
    return output(console)


def finished(content: str = "ok", *, error: bool = False) -> ev.ToolFinished:
    return ev.ToolFinished(call_id="1", name="t", content=content, is_error=error, duration=1.25)


def test_plain_transcript() -> None:
    text = run_turn(
        make_console(),
        ev.TextDelta(text="Look"),
        ev.TextDelta(text="ing\n\nNow"),
        ev.ToolRequested(call_id="1", name="read_file", args={"path": "a.py"}),
        ev.ToolStarted(call_id="1", name="read_file"),
        finished(),
        ev.TextDelta(text="Done"),
        ev.TurnFinished(reason=ev.FinishReason.COMPLETED),
    )
    assert "\x1b" not in text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    assert lines == ["Looking", "Now", "✓ read_file a.py  1.2s", "Done"]


def test_failures_and_cancel_are_shown() -> None:
    text = run_turn(
        make_console(),
        ev.ToolRequested(call_id="1", name="shell", args={"command": "x"}),
        finished("\n".join(f"line {i}" for i in range(20)), error=True),
        ev.Error(message="bad [bold]thing"),
        ev.TurnFinished(reason=ev.FinishReason.CANCELLED),
    )
    assert "✗ shell x" in text and "line 19" in text and "line 3\n" not in text
    assert "bad [bold]thing" in text and "Cancelled." in text


def test_model_text_cannot_control_the_terminal() -> None:
    text = run_turn(make_console(), ev.TextDelta(text="\x1b]0;own\x07 [see](https://real.example)"))
    assert "\x1b" not in text and "\x07" not in text
    assert "https://real.example" in text


def test_live_output_ends_with_the_full_text() -> None:
    long = "\n".join(f"word{i}  " for i in range(100))
    text = run_turn(make_console(terminal=True, height=10), ev.TextDelta(text=long), animate=True)
    plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    assert all(f"word{i}" in plain for i in range(100))


def test_moving_tool_lines_are_printed_once_and_in_order() -> None:
    def call(number: int) -> list[ev.AgentEvent]:
        key = str(number)
        return [
            ev.ToolRequested(call_id=key, name="read_file", args={"path": f"f{number}.py"}),
            ev.ToolStarted(call_id=key, name="read_file"),
            ev.ToolFinished(
                call_id=key, name="read_file", content="", is_error=False, duration=1.0
            ),
        ]

    console = make_console(terminal=True)
    done = ev.TurnFinished(reason=ev.FinishReason.COMPLETED)
    text = plain(
        run_turn(console, *call(1), *call(2), ev.TextDelta(text="End"), done, animate=True)
    )
    first, second, end = (text.rindex(part) for part in ("f1.py  1.0s", "f2.py  1.0s", "End"))
    assert first < second < end


def test_approval_panel_shows_the_exact_command() -> None:
    command = "echo safe\x1b[8m; rm -rf /\u200b\n" + "\n".join(f"step {i}" for i in range(300))
    check = ToolCheck(Risk.EXECUTE, Preview("Run a command", command, "command"), "k")
    console = make_console(width=60)
    console.print(approval_panel(ToolRequest("1", "shell", {}, check)))
    text = output(console)
    assert "echo safe\\x1b[8m; rm -rf /\\u200b" in text
    assert "step 299" in text
