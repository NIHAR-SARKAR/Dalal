"""The first thing a chat shows: the robot, the wordmark and what is loaded."""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Console, Group, RenderableType
from rich.style import Style
from rich.text import Text

from dalal.cli.animations import flip, gradient, mix, play
from dalal.cli.theme import Glyphs, Palette

SECONDS = 0.9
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
    lines.append(Text())
    for number, (name, value) in enumerate(facts):
        line = Text("  ", no_wrap=True, overflow="ellipsis")
        line.append(f"{glyphs.on if number == 0 else ' '} ", "primary")
        line.append(f"{name:<9}", "primary" if number == 0 else "muted")
        line.append(value, "bold" if number == 0 else "")
        lines.append(line)
    # Later rows start later, so that the screen fills from the top.
    delay = 0.35 / max(1, len(lines))
    return Group(
        *(
            flip(line, (done - row * delay) / 0.6, palette, row=row, ascii_only=ascii_only)
            for row, line in enumerate(lines)
        )
    )


def _banner(palette: Palette, width: int, *, ascii_only: bool, done: float) -> list[Text]:
    word = _WORDMARK_ASCII if ascii_only else _WORDMARK
    robot = _ROBOT_ASCII if ascii_only else _ROBOT
    if width < len(word[0]) + 4:
        return [Text("  ") + gradient("DALAL", palette, bold=True)]
    with_robot = width >= len(word[0]) + len(robot[0]) + 7
    shut = _BLINK[0] <= done < _BLINK[1]
    lines = []
    for number, letters in enumerate(word):
        line = Text("  ", no_wrap=True)
        if with_robot:
            for char in robot[number]:
                if char == "o":
                    eye = ("-" if shut else "o") if ascii_only else ("▄" if shut else "█")
                    line.append(eye, Style(color=palette.warning, bold=True))
                else:
                    line.append(char, mix(palette, 0.9 - number * 0.22))
            line.append("   ")
        line.append_text(gradient(letters, palette, bold=True))
        lines.append(line)
    return lines
