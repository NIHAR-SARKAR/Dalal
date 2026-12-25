"""Moving text: letters that flip into place, light that passes over a word, a small circle.

Each effect is a pure function of the time, so that it can be drawn at any speed and tested.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import sys
import time
from collections.abc import Awaitable, Callable, Iterator

from rich.cells import cell_len
from rich.color import Color
from rich.console import Console, RenderableType
from rich.live import Live
from rich.style import Style
from rich.text import Text

from dalal.cli.theme import Glyphs, Palette

REDRAWS_PER_SECOND = 12
_FRAME = 1 / 30
_FLAPS = "ABCDEFGHJKLMNPRSTUVXYZ0123456789#%&$"
_BLOCK_FLAPS = "▀▄█▌▐░▒▓"
_BLOCKS = frozenset("█▀▄▌▐▖▗▘▙▚▛▜▝▞▟")


def blend(start: str, end: str, amount: float) -> str:
    """A colour between two others, all written like #229977."""
    amount = min(1.0, max(0.0, amount))
    pairs = zip(bytes.fromhex(start[1:]), bytes.fromhex(end[1:]), strict=True)
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in pairs)


def mix(palette: Palette, amount: float) -> Style:
    """A colour from the palette's gradient: 0 is its dark end, 1 its bright end."""
    return Style(color=Color.parse(blend(*palette.gradient, amount)))


def gradient(text: str, palette: Palette, *, bold: bool = False) -> Text:
    """Text that brightens from left to right."""
    result = Text(no_wrap=True)
    for column, char in enumerate(text):
        style = mix(palette, column / max(1, len(text) - 1))
        result.append(char, style + Style(bold=True) if bold else style)
    return result


def _mixed(*numbers: int) -> int:
    """Numbers that are close to each other give results that are not."""
    result = 0
    for number in numbers:
        result = (result ^ (number + 1)) * 2654435761 % 2**32
        result ^= result >> 15
    return result


def noise(row: int, column: int) -> float:
    """A number from 0 to 1 that looks random but is always the same for a place."""
    return _mixed(column, row) % 97 / 97


def sign(char: str, row: int, column: int, moment: float, *, ascii_only: bool) -> str:
    """What stands in for a character that is not there yet. It changes with the moment."""
    flaps = _BLOCK_FLAPS if char in _BLOCKS and not ascii_only else _FLAPS
    return flaps[_mixed(column, row, int(moment * 24)) % len(flaps)]


def scrambled(text: str, shown: float, *, row: int = 0) -> str:
    """Text part way through being deciphered from left to right. It keeps its width."""
    if shown >= 1:
        return text
    result = []
    for column, char in enumerate(text):
        settles = 0.7 * column / max(1, len(text)) + 0.3 * noise(row, column)
        if char == " " or shown >= settles:
            result.append(char)
        elif shown < settles - 0.4 or cell_len(char) != 1:
            result.append(" " * cell_len(char))
        else:
            result.append(sign(char, row, column, shown, ascii_only=True))
    return "".join(result)


def light(length: int, elapsed: float, *, every: float) -> tuple[int, int]:
    """Which characters of a word are lit now. It passes once in `every` seconds."""
    if not math.isfinite(elapsed):
        return 0, 0
    middle = int(elapsed % every / every * (length + 12)) - 3
    return max(0, min(length, middle - 1)), max(0, min(length, middle + 2))


def flip(line: Text, shown: float, palette: Palette, *, row: int = 0, ascii_only: bool) -> Text:
    """A line part way through flipping into place.

    `shown` goes from 0 (blank) to 1 (the finished line). Each cell turns through a few other
    characters before it settles, and the cells settle roughly from left to right.
    """
    if shown >= 1:
        return line
    width = max(1, len(line.plain))
    result = Text(no_wrap=True)
    for column, char in enumerate(line.plain):
        chance = noise(row, column)
        settles = 0.15 + 0.6 * column / width + 0.25 * chance
        if shown >= settles or char == " " or cell_len(char) != 1:
            result.append_text(line[column])
        elif shown <= 0 or shown < settles - 0.35:
            result.append(" ")
        else:
            result.append(
                sign(char, row, column, shown, ascii_only=ascii_only), mix(palette, chance)
            )
    return result


@contextlib.contextmanager
def no_echo() -> Iterator[None]:
    """Keep typed keys out of the picture. They wait for the next question.

    Only Linux and macOS terminals echo keys while nothing reads them.
    """
    if sys.platform == "win32":
        yield
        return
    import termios

    try:
        keyboard = sys.stdin.fileno()
        before = termios.tcgetattr(keyboard)
    except (OSError, ValueError, termios.error):  # not a terminal
        yield
        return
    quiet = [*before]
    quiet[3] = before[3] & ~termios.ECHO
    termios.tcsetattr(keyboard, termios.TCSANOW, quiet)
    try:
        yield
    finally:
        termios.tcsetattr(keyboard, termios.TCSANOW, before)


async def play(
    console: Console,
    frame: Callable[[float], RenderableType],
    seconds: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Show frame(0..1) over a fixed time. A slow terminal drops frames instead of adding time.

    Servers and libraries go on starting meanwhile.
    """
    began = clock()
    with no_echo(), Live(console=console, auto_refresh=False) as live:
        while (done := (clock() - began) / seconds) < 1:
            live.update(frame(done), refresh=True)
            await sleep(_FRAME)
        live.update(frame(1.0), refresh=True)


def play_now(
    console: Console,
    frame: Callable[[float], RenderableType],
    seconds: float,
    *,
    leave: bool = True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """The same for short effects, where the caller cannot wait. Everything else stands still."""
    began = clock()
    with no_echo(), Live(console=console, auto_refresh=False, transient=not leave) as live:
        while (done := (clock() - began) / seconds) < 1:
            live.update(frame(done), refresh=True)
            sleep(_FRAME)
        if leave:
            live.update(frame(1.0), refresh=True)


def spin(glyphs: Glyphs, elapsed: float) -> str:
    """The spinner at this moment."""
    return glyphs.spinner[int(elapsed * 10) % len(glyphs.spinner)]


_LABEL_SECONDS = 0.3


def working_line(
    palette: Palette, glyphs: Glyphs, elapsed: float, label: str | None = None, hint: str = ""
) -> Text:
    """What is happening, the seconds so far, and how to stop."""
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(spin(glyphs, elapsed), "primary")
    text = label or "Thinking"
    first, last = light(len(text), elapsed, every=1.8)
    text = scrambled(text, elapsed / _LABEL_SECONDS)
    line.append(f" {text[:first]}")
    line.append(text[first:last], Style(color=palette.shine, bold=True))
    line.append(text[last:])
    line.append(f"  {elapsed:.0f}s", "muted")
    if hint:
        line.append(f" {glyphs.dot} {hint}", "muted")
    return line


@contextlib.contextmanager
def busy(
    console: Console, palette: Palette, glyphs: Glyphs, label: str, *, animate: bool
) -> Iterator[None]:
    """Show that something is going on for as long as the block runs."""
    if not animate:
        yield
        return
    began = time.monotonic()
    with Live(
        console=console,
        get_renderable=lambda: working_line(palette, glyphs, time.monotonic() - began, label),
        refresh_per_second=REDRAWS_PER_SECOND,
        transient=True,
    ):
        yield


def meter(share: float, glyphs: Glyphs, width: int = 10) -> tuple[str, str]:
    """A gauge as its filled and empty parts. Anything above zero shows."""
    filled = min(width, math.ceil(max(0.0, share) * width))
    return glyphs.full * filled, glyphs.empty * (width - filled)
