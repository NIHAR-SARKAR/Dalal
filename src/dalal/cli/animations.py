"""The wordmark and the working indicator."""

from __future__ import annotations

import time

from rich.color import Color
from rich.console import Console
from rich.live import Live
from rich.style import Style
from rich.text import Text

from dalal.cli.theme import Glyphs, Palette

REVEAL_SECONDS = 0.5
_FRAMES = 12
_VERB_SECONDS = 4.0
_VERBS = ("Thinking", "Working", "Weighing options", "Joining the dots", "Checking details")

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


def wordmark(palette: Palette, *, unicode: bool, shown: float = 1.0) -> Text:
    """The wordmark in a left-to-right gradient, with the leading part revealed."""
    lines = _WORDMARK if unicode else _WORDMARK_ASCII
    width = max(map(len, lines))
    start, end = (Color.parse(c).get_truecolor() for c in palette.gradient)
    text = Text(no_wrap=True)
    for number, line in enumerate(lines):
        if number:
            text.append("\n")
        for column, char in enumerate(line):
            if column >= round(width * shown):
                break
            mix = column / (width - 1)
            red, green, blue = (round(a + (b - a) * mix) for a, b in zip(start, end, strict=True))
            text.append(char, Style(color=Color.from_rgb(red, green, blue), bold=True))
    return text


def show_wordmark(console: Console, palette: Palette, *, unicode: bool, animate: bool) -> None:
    if console.width < 40:
        console.print(Text("DALAL", style="bold primary"))
        return
    if not animate:
        console.print(wordmark(palette, unicode=unicode))
        return
    began = time.monotonic()
    with Live(console=console, auto_refresh=False) as live:
        for frame in range(1, _FRAMES + 1):
            live.update(wordmark(palette, unicode=unicode, shown=frame / _FRAMES), refresh=True)
            # Paced by the clock, so a slow terminal drops time rather than adding it.
            due = began + REVEAL_SECONDS * frame / _FRAMES
            time.sleep(max(0.0, due - time.monotonic()))


def working_line(glyphs: Glyphs, elapsed: float, label: str | None = None) -> Text:
    """Spinner, what is happening, seconds so far, and how to stop."""
    frame = glyphs.spinner[int(elapsed * 10) % len(glyphs.spinner)]
    verb = label or _VERBS[int(elapsed / _VERB_SECONDS) % len(_VERBS)]
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(f"{frame} ", "primary")
    line.append(verb)
    line.append(f"  {elapsed:.0f}s {glyphs.dot} Esc to cancel", "muted")
    return line
