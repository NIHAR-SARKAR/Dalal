"""How things appear: deciphered from the top, behind falling signs, or in a beam that closes.

An effect decides about one character at a time, from where it is and how far the effect has come.
So it works on anything that Rich can draw, and ends with exactly what would have been printed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from dalal.cli.animations import mix, noise, play_now, sign
from dalal.cli.theme import Glyphs, Palette

LINE_SECONDS = 0.22
BLOCK_SECONDS = 0.5
OFF_SECONDS = 0.35

_TRAIL = 5.0  # rows of signs behind each falling head
RAIN_WIDTH = 76

Look = tuple[str, Style | None]
Effect = Callable[[str, Style | None, int, int], Look]
"""What to show for a character with its style, in this row and column."""


class Painted:
    """Something with an effect on it. It keeps its size."""

    def __init__(
        self, inner: RenderableType, make: Callable[[int, int], Effect], fill: int = 0
    ) -> None:
        """`make` gets the number of rows and columns. `fill` widens short lines with blanks."""
        self._inner = inner
        self._make = make
        self._fill = fill

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(self._inner, options.update(height=None), pad=False)
        sizes = [Segment.get_line_length(line) for line in lines]
        fill = min(self._fill, options.max_width - 1)
        effect = self._make(len(lines), max([1, fill, *sizes]))
        for row, (line, size) in enumerate(zip(lines, sizes, strict=True)):
            yield from _paint([*line, Segment(" " * max(0, fill - size))], effect, row)
            yield Segment.line()


def _paint(line: list[Segment], effect: Effect, row: int) -> list[Segment]:
    painted: list[Segment] = []
    column = 0
    for text, style, _ in line:
        for char in text:
            size = cell_len(char)
            shown, look = effect(char, style, row, column)
            if cell_len(shown) != size:  # only the finished character is as wide
                shown, look = " " * size, None
            painted.append(Segment(shown, look))
            column += size
    return list(Segment.simplify(painted))


def decipher(done: float, palette: Palette, *, ascii_only: bool) -> Callable[[int, int], Effect]:
    """Each row turns from signs into text, from left to right, and glows for a moment."""

    def make(rows: int, width: int) -> Effect:
        late = 0.5 if rows > 1 else 0.0  # how much later the last row starts than the first
        glow = mix(palette, 1.0) + Style(bold=True)

        def effect(char: str, style: Style | None, row: int, column: int) -> Look:
            shown = (done - late * row / rows) / (1 - late)
            chance = noise(row, column)
            settles = 0.12 + 0.5 * column / width + 0.18 * chance
            if shown >= settles + 0.2 or (char == " " and shown >= settles):
                return char, style
            if shown >= settles:
                return char, glow
            if char == " " or shown < settles - 0.3:
                return " ", None
            return sign(char, row, column, done, ascii_only=ascii_only), mix(palette, chance)

        return effect

    return make


def rain(
    done: float, palette: Palette, *, shiny_rows: int, ascii_only: bool
) -> Callable[[int, int], Effect]:
    """Signs fall down each column and leave the picture behind. Then light runs over the logo."""

    def make(rows: int, width: int) -> Effect:
        head_style = mix(palette, 1.0) + Style(bold=True)
        light = (done - 0.84) / 0.14 * (width + 8) - 4

        def effect(char: str, style: Style | None, row: int, column: int) -> Look:
            begins = 0.3 * noise(0, column)
            behind = (done - begins) / 0.52 * (rows + _TRAIL) - row
            if behind < 0:
                return " ", None
            if behind >= _TRAIL:
                if row < shiny_rows and char != " " and abs(column + row - light) < 2.5:
                    return char, (style or Style()) + Style(color=palette.shine, bold=True)
                return char, style
            # Some columns stay dry, so that the signs do not form a wall.
            if char == " " and noise(1, column) > 0.55:
                return char, style
            look = head_style if behind < 1 else mix(palette, 0.9 - behind / _TRAIL)
            return sign("x", row, column, done, ascii_only=ascii_only), look

        return effect

    return make


class _Lines:
    def __init__(self, lines: list[list[Segment]]) -> None:
        self._lines = lines

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        for line in self._lines:
            yield from line
            yield Segment.line()


def reveal(
    console: Console,
    what: RenderableType,
    palette: Palette,
    glyphs: Glyphs,
    *,
    animate: bool,
    tint: str | None = None,
    seconds: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Print something, deciphered while it appears. `tint` is for warnings and errors."""
    if not animate:
        console.print(what)
        return
    if tint is not None:
        palette = replace(palette, gradient=(tint, tint))
    lines = console.render_lines(what, pad=False)
    # What is taller than the window cannot be drawn twice, so its beginning is just printed.
    room = max(1, console.height - 3)
    if len(lines) > room:
        console.print(_Lines(lines[:-room]), end="")
        lines = lines[-room:]
    rest = _Lines(lines)

    def frame(done: float) -> RenderableType:
        if done >= 1:
            return rest
        return Painted(rest, decipher(done, palette, ascii_only=glyphs.ascii_only))

    if seconds is None:
        seconds = LINE_SECONDS if len(lines) < 3 else BLOCK_SECONDS
    play_now(console, frame, seconds, sleep=sleep)


def power_off(console: Console, palette: Palette, glyphs: Glyphs, *, animate: bool) -> None:
    """A beam that closes to a point, like an old screen that is switched off."""
    if animate:
        width = min(60, console.width - 4)
        play_now(console, lambda done: beam(done, palette, glyphs, width), OFF_SECONDS, leave=False)


def beam(done: float, palette: Palette, glyphs: Glyphs, width: int) -> RenderableType:
    size = max(1, round(width * (1 - done) ** 2))
    line = Text(" " * (2 + (width - size) // 2), no_wrap=True)
    for column in range(size):
        middle = 1 - abs(2 * column - size + 1) / size
        line.append(glyphs.full if size > 1 else glyphs.dot, mix(palette, 0.2 + 0.8 * middle))
    return Group(line)
