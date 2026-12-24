"""The first thing a chat shows: the robot, the wordmark and what is loaded."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from rich.console import Console, Group, RenderableType
from rich.style import Style
from rich.text import Text

from dalal import __version__
from dalal.cli.animations import gradient, mix, play
from dalal.cli.effects import RAIN_WIDTH, Painted, rain
from dalal.cli.theme import Glyphs, Palette

SECONDS = 1.3
_BLINK = (0.80, 0.90)
"""When the robot blinks, as a share of the time."""

_WORDMARK = (
    "████▄   ▄███▄  ██      ▄███▄  ██    ",
    "██  ██ ██   ██ ██     ██   ██ ██    ",
    "██  ██ ███████ ██     ███████ ██    ",
    "████▀  ██   ██ ██████ ██   ██ ██████",
)
_WORDMARK_ASCII = (
    r" ___    _   _      _   _     ",
    r"|   \  /_\ | |    /_\ | |    ",
    r"| |) |/ _ \| |__ / _ \| |__  ",
    r"|___//_/ \_\____/_/ \_\____| ",
)
# "o" marks an eye.
_ROBOT = (
    "     ▗▖     ",
    "  ▟██████▙  ",
    " ▐█ o  o █▌ ",
    "  ▜██████▛  ",
)
_ROBOT_ASCII = (
    r"  .------.  ",
    r" /        \ ",
    r" |  o  o  | ",
    r" '-u----u-' ",
)


ROBOT_WIDTH = len(_ROBOT[0])
Eyes = Literal["open", "shut", "happy"]
_EYES: dict[Eyes, str] = {"open": "█", "shut": "▄", "happy": "^"}
_EYES_ASCII: dict[Eyes, str] = {"open": "o", "shut": "-", "happy": "^"}


async def show_home(
    console: Console,
    palette: Palette,
    glyphs: Glyphs,
    facts: Sequence[tuple[str, str]],
    *,
    animate: bool,
) -> None:
    """The first fact is the headline; the rest are listed below it."""

    def frame(done: float) -> RenderableType:
        return home(palette, glyphs, facts, width=console.width, done=done)

    console.print()
    if animate:
        await play(console, frame, SECONDS)
    else:
        console.print(frame(1.0))
    console.print()


def home(
    palette: Palette,
    glyphs: Glyphs,
    facts: Sequence[tuple[str, str]],
    *,
    width: int,
    done: float = 1.0,
) -> RenderableType:
    ascii_only = glyphs.ascii_only
    lines = _banner(palette, width, ascii_only=ascii_only, done=done)
    version = Text(f"  v{__version__}", palette.muted)
    if lines[-1].cell_len + version.cell_len <= width:
        lines[-1].append_text(version)
    else:
        lines.append(version)
    logo_rows = len(lines)
    lines.append(Text())
    for number, (name, value) in enumerate(facts):
        line = Text("  ", no_wrap=True, overflow="ellipsis")
        line.append(f"{glyphs.on if number == 0 else ' '} ", "primary")
        line.append(f"{name:<9}", "primary" if number == 0 else "muted")
        line.append(value, "bold" if number == 0 else "")
        lines.append(line)
    if done >= 1:
        return Group(*lines)
    make = rain(done, palette, shiny_rows=logo_rows, ascii_only=ascii_only)
    return Painted(Group(*lines), make, fill=min(RAIN_WIDTH, width))


def robot(palette: Palette, *, ascii_only: bool, eyes: Eyes = "open") -> list[Text]:
    """Four lines of the same width."""
    look = (_EYES_ASCII if ascii_only else _EYES)[eyes]
    lines = []
    for number, row in enumerate(_ROBOT_ASCII if ascii_only else _ROBOT):
        line = Text(no_wrap=True)
        for char in row:
            if char == "o":
                line.append(look, Style(color=palette.warning, bold=True))
            else:
                line.append(char, mix(palette, 0.9 - number * 0.22))
        lines.append(line)
    return lines


def _banner(palette: Palette, width: int, *, ascii_only: bool, done: float) -> list[Text]:
    word = _WORDMARK_ASCII if ascii_only else _WORDMARK
    if width < len(word[0]) + 4:
        return [Text("  ") + gradient("DALAL", palette, bold=True)]
    with_robot = width >= len(word[0]) + ROBOT_WIDTH + 7
    eyes: Eyes = "shut" if _BLINK[0] <= done < _BLINK[1] else "open"
    body = robot(palette, ascii_only=ascii_only, eyes=eyes)
    lines = []
    for number, letters in enumerate(word):
        line = Text("  ", no_wrap=True)
        if with_robot:
            line.append_text(body[number]).append("   ")
        line.append_text(gradient(letters, palette, bold=True))
        lines.append(line)
    return lines
