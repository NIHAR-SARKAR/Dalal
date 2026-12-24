"""The card at the end of a research: the logo, and what the research took and found.

The squares fill up and the numbers count up. Like every effect, it is a pure function of the time.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rich.console import Console, Group, RenderableType
from rich.style import Style
from rich.text import Text

from dalal.cli.animations import flip, gradient, mix, play, scrambled
from dalal.cli.effects import reveal
from dalal.cli.home import LOGO_WIDTH, logo
from dalal.cli.render import describe_usage, safe_text, short_number
from dalal.cli.theme import Glyphs, Palette
from dalal.research.model import Research

SECONDS = 1.8
_WIDTH = 72
_NAME, _NUMBER = 12, 6
_TITLE = "RESEARCH COMPLETE"
_SQUARES, _FEWEST = 14, 6
"""So many squares a row has, and the fewest that still say something."""
_MARKS, _MARKS_ASCII = "■■■", "#=."
"""One for each part: bright for the first one, dark for the second, red for the third."""
_TO_COME, _TO_COME_ASCII = "□", "-"


@dataclass(frozen=True)
class Part:
    amount: int
    label: str
    style: Style | str


@dataclass(frozen=True)
class Row:
    name: str
    parts: tuple[Part, ...]

    @property
    def total(self) -> int:
        return sum(part.amount for part in self.parts)


async def show_summary(
    console: Console, palette: Palette, glyphs: Glyphs, research: Research, *, animate: bool
) -> None:
    def frame(done: float) -> RenderableType:
        return summary(research, palette, glyphs, width=console.width, done=done)

    console.print()
    height = len(console.render_lines(frame(1.0), pad=False))
    if animate and height + 2 < console.height:
        await play(console, frame, SECONDS)
    else:  # what is taller than the window cannot be drawn twice
        reveal(console, frame(1.0), palette, glyphs, animate=animate)
    console.print()


def rows(research: Research, palette: Palette) -> list[Row]:
    """What is worth a bar. What was not counted is left out."""
    state = research.state
    usage, tally = state.usage, state.tally
    strong, weak = mix(palette, 1.0), mix(palette, 0.25)
    cached = usage.cache_read_tokens
    extracts = sum(source.is_extract for source in state.sources)
    every = [
        Row(
            "tokens",
            (
                Part(
                    usage.sent_tokens,
                    f"in ({short_number(cached)} from cache)" if cached else "in",
                    strong,
                ),
                Part(usage.output_tokens, "out", weak),
            ),
        ),
        Row(
            "tool calls",
            (
                Part(tally.searches, _many(tally.searches, "search", "searches"), strong),
                Part(tally.opened, _many(tally.opened, "page", "pages"), weak),
            ),
        ),
        Row(
            "sources",
            (
                Part(len(state.sources) - extracts, "read", strong),
                Part(extracts, _many(extracts, "extract", "extracts"), weak),
            ),
        ),
        Row(
            "statements",
            (
                Part(state.count("confirmed"), "confirmed", strong),
                Part(state.count("single"), "single", weak),
                Part(state.count("disputed"), "disputed", "error"),
            ),
        ),
    ]
    return [row for row in every if row.total]


def summary(
    research: Research, palette: Palette, glyphs: Glyphs, *, width: int, done: float = 1.0
) -> RenderableType:
    """`done` goes from 0 to 1, the finished card."""
    width = max(24, min(_WIDTH, width - 1))
    edge = gradient(glyphs.full * round(width * _ease(done / 0.3)), palette)
    lines = [edge, *_head(research, palette, glyphs, width, done), Text()]
    listed = rows(research, palette)
    left = 2 + _NAME + _NUMBER + 2
    longest = max((_details(row, glyphs, 1.0, 0, _WIDTH)[0].cell_len for row in listed), default=0)
    squares = min(_SQUARES, width - left - 2 - longest)
    beside = squares >= _FEWEST
    if not beside:  # a narrow window: the details go below
        squares = max(4, min(_SQUARES, width - left))
    for number, row in enumerate(listed):
        shown = _ease((done - 0.25 - 0.1 * number) / 0.4)
        line = _squares(row, palette, glyphs, squares, shown, number)
        details = _details(row, glyphs, shown, number, _WIDTH if beside else width - 4)
        if beside:
            lines.append(line.append("  ").append_text(details[0]))
        else:
            lines += [line, *(Text("    ").append_text(detail) for detail in details)]
    lines.append(edge)
    for line in lines:
        line.rstrip()
        line.no_wrap = True
        line.truncate(width, overflow="crop" if glyphs.ascii_only else "ellipsis")
    return Group(*lines)


def _head(
    research: Research, palette: Palette, glyphs: Glyphs, width: int, done: float
) -> list[Text]:
    title = gradient(_TITLE, palette, bold=True)
    if 0.7 < done < 1:  # light runs over it once
        middle = round((done - 0.7) / 0.3 * (len(_TITLE) + 6)) - 3
        first, last = max(0, middle - 1), max(0, middle + 2)
        title.stylize(Style(color=palette.shine, bold=True), first, last)
    words = [
        title,
        Text(safe_text(" ".join(research.topic.split())), "bold"),
        Text(_took(research, glyphs), "muted"),
    ]
    beside = width >= LOGO_WIDTH + 34
    room = width - (LOGO_WIDTH + 5 if beside else 2)
    for line in words:
        line.truncate(room, overflow="crop" if glyphs.ascii_only else "ellipsis")
    words = [
        flip(line, (done - 0.05 * n) / 0.35, palette, row=n, ascii_only=glyphs.ascii_only)
        for n, line in enumerate(words)
    ]
    if not beside:
        return [Text("  ").append_text(line) for line in words]
    mark = logo(palette, ascii_only=glyphs.ascii_only, blink=0.8 <= done < 0.9)
    return [
        Text("  ")
        .append_text(flip(part, done / 0.3, palette, row=n, ascii_only=glyphs.ascii_only))
        .append("   ")
        .append_text(line)
        for n, (part, line) in enumerate(zip(mark, words, strict=True))
    ]


def _squares(
    row: Row, palette: Palette, glyphs: Glyphs, size: int, shown: float, number: int
) -> Text:
    """The name, the number, and squares that show how it is made up."""
    name = scrambled(f"{row.name:<{_NAME}}", shown * 2, row=number)
    line = Text("  ").append(name if shown else " " * _NAME, "primary")
    line.append(f"{short_number(round(row.total * shown)):>{_NUMBER}}  ", "bold")
    marks = _MARKS_ASCII if glyphs.ascii_only else _MARKS
    filled = round(size * shown)
    column = 0
    cells = shares([part.amount for part in row.parts], size)
    for part, mark, wide in zip(row.parts, marks, cells, strict=False):
        line.append(mark * max(0, min(wide, filled - column)), part.style)
        column += wide
    if 0 < shown < 1 and filled:
        line.stylize(Style(color=palette.shine, bold=True), len(line) - 1)
    to_come = _TO_COME_ASCII if glyphs.ascii_only else _TO_COME
    return line.append(to_come * (size - filled), "muted")


def _details(row: Row, glyphs: Glyphs, shown: float, number: int, room: int) -> list[Text]:
    """What the parts are, in the colours of the squares. It keeps its size while it appears."""
    lines = [Text()]
    for place, part in enumerate(row.parts):
        if not part.amount:
            continue
        text = f"{short_number(part.amount)} {part.label}"
        if lines[-1] and lines[-1].cell_len + 3 + len(text) > room:
            lines.append(Text())
        elif lines[-1]:
            lines[-1].append(f" {glyphs.dot} " if shown else "   ", "muted")
        text = scrambled(text, shown, row=number) if shown else " " * len(text)
        lines[-1].append(text, "muted" if place == 1 else part.style)
    return lines


def shares(amounts: Sequence[int], size: int) -> list[int]:
    """Cells of a bar for each amount: together `size`, and at least one for what is not zero."""
    total = sum(amounts)
    if not total:
        return [0 for _ in amounts]
    cells = [max(1, round(size * amount / total)) if amount else 0 for amount in amounts]
    cells[cells.index(max(cells))] += size - sum(cells)
    return cells


def in_words(research: Research) -> str:
    """The card as text, for where nothing can be drawn."""
    state = research.state
    parts = [f"{state.round} {_many(state.round, 'round', 'rounds')}"]
    if state.tally.seconds >= 1:
        parts.append(time_text(state.tally.seconds))
    if state.usage.context_tokens:
        parts.append(describe_usage(state.usage))
    tally = state.tally
    searches = f"{tally.searches} {_many(tally.searches, 'search', 'searches')}"
    pages = f"{tally.opened} {_many(tally.opened, 'page', 'pages')} opened"
    calls = f"{tally.calls} tool {_many(tally.calls, 'call', 'calls')}"
    parts.append(f"{calls} ({searches}, {pages})")
    parts.append(
        f"{len(state.claims)} statements ({state.count('confirmed')} confirmed, "
        f"{state.count('disputed')} disputed)"
    )
    return f"This research took {', '.join(parts[:-1])} and found {parts[-1]}."


def time_text(seconds: float) -> str:
    """46s, 1m 27s, 1h 02m."""
    whole = round(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60:02}s"
    return f"{whole // 3600}h {whole % 3600 // 60:02}m"


def _took(research: Research, glyphs: Glyphs) -> str:
    """Such as `2 rounds, 1m 27s, 23 requests to Mistral-Large-3`."""
    state = research.state
    parts = [f"{state.round} {_many(state.round, 'round', 'rounds')}"]
    if state.tally.seconds >= 1:
        parts.append(time_text(state.tally.seconds))
    if asked := state.tally.requests:
        model = f" to {safe_text(research.model)}" if research.model else ""
        parts.append(f"{asked} {_many(asked, 'request', 'requests')}{model}")
    return f" {glyphs.dot} ".join(parts)


def _many(count: int, one: str, more: str) -> str:
    return one if count == 1 else more


def _ease(share: float) -> float:
    """Fast at first, then slower."""
    share = min(1.0, max(0.0, share))
    return 1 - (1 - share) ** 3
