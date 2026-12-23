"""Terminal effects: letters that flip into place, and a small spinning circle.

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
_FLAPS = "ABCDEFGHJKLMNPRSTUVXYZ0123456789#%&$"
_BLOCK_FLAPS = "▀▄█▌▐░▒▓"


def mix(palette: Palette, amount: float) -> Style:
    """A colour from the palette's gradient: 0 is its dark end, 1 its bright end."""
    amount = min(1.0, max(0.0, amount))
    start, end = (Color.parse(c).get_truecolor() for c in palette.gradient)
    red, green, blue = (round(a + (b - a) * amount) for a, b in zip(start, end, strict=True))
    return Style(color=Color.from_rgb(red, green, blue))


def gradient(text: str, palette: Palette, *, bold: bool = False) -> Text:
    """Text that brightens from left to right."""
    result = Text(no_wrap=True)
    for column, char in enumerate(text):
        style = mix(palette, column / max(1, len(text) - 1))
        result.append(char, style + Style(bold=True) if bold else style)
    return result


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
        noise = (column * 7919 + row * 104729) % 97 / 97
        settles = 0.15 + 0.6 * column / width + 0.25 * noise
        if shown >= settles or char == " " or cell_len(char) != 1:
            result.append_text(line[column])
        elif shown <= 0 or shown < settles - 0.35:
            result.append(" ")
        else:
            blocks = not ascii_only and char in "█▀▄▌▐▖▗▘▙▚▛▜▝▞▟"
            flaps = _BLOCK_FLAPS if blocks else _FLAPS
            result.append(
                flaps[(column * 31 + row * 17 + int(shown * 24)) % len(flaps)],
                mix(palette, noise),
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
            await sleep(1 / 30)
        live.update(frame(1.0), refresh=True)


def spin(glyphs: Glyphs, elapsed: float) -> str:
    """The spinner at this moment."""
    return glyphs.spinner[int(elapsed * 10) % len(glyphs.spinner)]


def working_line(
    palette: Palette, glyphs: Glyphs, elapsed: float, label: str | None = None, hint: str = ""
) -> Text:
    """What is happening, the seconds so far, and how to stop."""
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(spin(glyphs, elapsed), "primary")
    line.append(f" {label or 'Thinking'}")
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
