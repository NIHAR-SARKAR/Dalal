"""The first thing a chat shows: the logo, the model, the folder and what is loaded."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console, Group, RenderableType
from rich.text import Text

from dalal import __version__
from dalal.cli.animations import gradient, mix, play
from dalal.cli.effects import RAIN_WIDTH, Painted, rain
from dalal.cli.theme import Glyphs, Palette

SECONDS = 1.3
_BLINK = (0.80, 0.90)
"""When the cursor in the logo blinks, as a share of the time."""

# The logo: an arrow in the shape of a D, with a prompt in it.
_LOGO = (
    "▀▀▀▀██▄▀█▄ ",
    "❯_   ███ ██",  # noqa: RUF001
    "▄▄▄▄██▀▄█▀ ",
)
_LOGO_ASCII = (
    r"-----.\ \  ",
    r">_    > >  ",
    r"-----'/ /  ",
)
_PROMPT = 2
"""So many characters of the middle line are the prompt."""
_SHADES = (0.95, 0.75, 0.5)
_NAME = "D A L A L"
LOGO_WIDTH = len(_LOGO[0])
_LEFT = 2 + LOGO_WIDTH + 3
"""Where the text beside the logo begins, and the values below it."""
_NARROW = _LEFT + 24
"""In a smaller window there is no logo."""


@dataclass(frozen=True)
class Place:
    """What stands beside the logo."""

    model: str
    folder: str
    mode: str


async def show_home(
    console: Console,
    palette: Palette,
    glyphs: Glyphs,
    place: Place,
    facts: Sequence[tuple[str, str]],
    *,
    animate: bool,
) -> None:
    def frame(done: float) -> RenderableType:
        return home(palette, glyphs, place, facts, width=console.width, done=done)

    console.print()
    if animate:
        await play(console, frame, SECONDS)
    else:
        console.print(frame(1.0))
    console.print()


def home(
    palette: Palette,
    glyphs: Glyphs,
    place: Place,
    facts: Sequence[tuple[str, str]],
    *,
    width: int,
    done: float = 1.0,
) -> RenderableType:
    with_logo = width >= _NARROW
    left = _LEFT if with_logo else 2
    lines = _beside(palette, glyphs, place, width - left)
    if with_logo:
        blink = _BLINK[0] <= done < _BLINK[1]
        mark = logo(palette, ascii_only=glyphs.ascii_only, blink=blink)
        lines = [Text("  ") + a + Text("   ") + b for a, b in zip(mark, lines, strict=True)]
    else:
        lines = [Text("  ") + line for line in lines]
    logo_rows = len(lines)
    lines.append(Text())
    for name, value in facts:
        line = Text("  ").append(f"{name:<{_LEFT - 2 if with_logo else 9}}", "muted")
        lines.append(line.append(value))
    for line in lines:
        line.no_wrap = True
        line.truncate(width, overflow="crop" if glyphs.ascii_only else "ellipsis")
    if done >= 1:
        return Group(*lines)
    make = rain(done, palette, shiny_rows=logo_rows, ascii_only=glyphs.ascii_only)
    return Painted(Group(*lines), make, fill=min(RAIN_WIDTH, width))


def _beside(palette: Palette, glyphs: Glyphs, place: Place, room: int) -> list[Text]:
    name = gradient(_NAME, palette, bold=True).append(f"  v{__version__}", palette.muted)
    mode = f" {glyphs.dot} {place.mode}"
    folder = _end_of(place.folder, room - len(mode), "..." if glyphs.ascii_only else "…")
    where = Text(folder, "muted")
    where.append(mode, "warning" if place.mode == "admin" else "muted")
    return [name, Text(place.model, "bold"), where]


def _end_of(path: str, room: int, dots: str) -> str:
    """The end of a long path says more than its beginning."""
    if cell_len(path) <= room:
        return path
    while path and cell_len(dots + path) > room:
        path = path[1:]
    return dots + path


def logo(palette: Palette, *, ascii_only: bool, blink: bool = False) -> list[Text]:
    """Three lines of the same width. `blink` takes the cursor away."""
    lines = []
    for number, row in enumerate(_LOGO_ASCII if ascii_only else _LOGO):
        line = Text(row, mix(palette, _SHADES[number]))
        if number == 1:
            prompt = f"{row[0]} " if blink else row[:_PROMPT]
            line = Text(prompt, "bold").append(row[_PROMPT:], mix(palette, _SHADES[number]))
        lines.append(line)
    return lines
