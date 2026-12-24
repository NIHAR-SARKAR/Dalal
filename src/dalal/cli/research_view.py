"""How a research looks: while it runs, in lists, and when it is done."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime

from rich.cells import cell_len
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from dalal.cli.animations import (
    REDRAWS_PER_SECOND,
    flip,
    gradient,
    light,
    meter,
    mix,
    working_line,
)
from dalal.cli.render import safe_text, short_number
from dalal.cli.research_summary import time_text
from dalal.cli.theme import Glyphs, Palette
from dalal.core.events import SecurityAlert
from dalal.research.model import Kind, Plan, Research, State, Step
from dalal.research.report import main_points
from dalal.scheduler.when import countdown

_SETTLE = 0.35
"""Seconds until a new line can be read."""
_CELLS = 44
_QUIET: set[Kind] = {"facts"}
"""Steps that are only in the log, because others tell the same in short."""
_STYLES: dict[str, str] = {
    "completed": "primary",
    "running": "primary",
    "pending": "muted",
    "cancelled": "warning",
    "interrupted": "warning",
    "failed": "error",
}


def status_mark(research: Research, glyphs: Glyphs, now: float) -> str:
    marks = {"completed": glyphs.tick, "running": glyphs.on, "failed": glyphs.cross}
    return marks.get(research.shown_status(now), glyphs.off)


def status_text(research: Research, now: float) -> str:
    """Such as `completed 2 hours ago, 14 pages`."""
    status = research.shown_status(now)
    passed = now - research.updated
    ago = "just now" if passed < 60 else f"{countdown(passed)} ago"
    pages = len(research.state.sources)
    return f"{status} {ago}, {pages} page{'' if pages == 1 else 's'}"


def cells(research: Research, palette: Palette, glyphs: Glyphs) -> Text:
    """One cell for each statement: bright if confirmed, dim if from one site, red if disputed."""
    state = research.state
    order = {"confirmed": 0, "single": 1, "disputed": 2}
    standings = sorted((state.standing(c) for c in state.claims), key=order.__getitem__)
    fresh = len(state.fresh)
    line = Text(no_wrap=True)
    size = max(1, -(-(len(standings) + fresh) // _CELLS))  # one cell for several, if many
    cell = "#" if glyphs.ascii_only else "■"
    for standing in standings[::size]:
        style = {"confirmed": mix(palette, 1.0), "single": mix(palette, 0.15)}.get(standing)
        line.append(cell, style or "error")
    line.append(("." if glyphs.ascii_only else "□") * -(-fresh // size), "muted")
    return line


class Screen:
    """The view of a research while it runs. Implements Watcher."""

    def __init__(
        self,
        console: Console,
        palette: Palette,
        glyphs: Glyphs,
        research: Research,
        *,
        animate: bool,
        hint: str,
        on_alert: Callable[[SecurityAlert], None] = lambda alert: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._console, self._palette, self._glyphs = console, palette, glyphs
        self._research = research
        self._animate = animate
        self._hint = hint
        self._on_alert = on_alert
        self._clock = clock
        self._began = clock()
        self._doing = "Starting"
        self._coming: list[tuple[Text, float]] = []
        """Lines that still turn from signs into text, and since when."""
        self._live: Live | None = None

    def __enter__(self) -> Screen:
        if self._animate:
            self._live = Live(
                console=self._console,
                get_renderable=self._view,
                refresh_per_second=REDRAWS_PER_SECOND,
                transient=True,
            )
            self._live.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._settle(everything=True)
        if self._live is not None:
            self._live.stop()

    # --- implements Watcher ---

    def doing(self, what: str) -> None:
        self._doing = safe_text(" ".join(what.split()))

    def alert(self, alert: SecurityAlert) -> None:
        self._on_alert(alert)

    def step(self, step: Step, research: Research) -> None:
        self._research = research
        if step.kind in _QUIET:
            return
        for line in step_lines(step, self._palette, self._glyphs, self._console.width):
            self._coming.append((line, self._clock()))
        self._settle(everything=self._live is None)

    # --- drawing ---

    def _settle(self, *, everything: bool = False) -> None:
        """Print the lines that have arrived. What moves stays below them."""
        while self._coming and (everything or self._clock() - self._coming[0][1] > _SETTLE):
            self._console.print(self._coming.pop(0)[0])

    def _view(self) -> RenderableType:
        now = self._clock()
        moving = [
            flip(
                line,
                (now - since) / _SETTLE,
                self._palette,
                row=row,
                ascii_only=self._glyphs.ascii_only,
            )
            for row, (line, since) in enumerate(self._coming)
        ]
        elapsed = now - self._began
        return Group(*moving, Text(), *self._board(elapsed))

    def _board(self, elapsed: float) -> list[RenderableType]:
        research, state = self._research, self._research.state
        width = max(20, self._console.width - 1)
        title = gradient(safe_text(" ".join(research.topic.split())), self._palette, bold=True)
        start, end = light(len(title), elapsed, every=3.0)
        title.stylize("reverse" if self._glyphs.ascii_only else "bold white", start, end)
        head = Text("  ", no_wrap=True).append_text(title)
        full, empty = meter(state.round / research.plan.rounds, self._glyphs, 12)
        numbers = [
            f"{len(state.sources)} pages",
            f"{len(state.claims) + len(state.fresh)} statements",
            f"{state.count('confirmed')} confirmed",
        ]
        if disputed := state.count("disputed"):
            numbers.append(f"{disputed} disputed")
        if used := state.usage.sent_tokens + state.usage.output_tokens:
            numbers.append(f"{short_number(used)} tokens")
        bar = Text.assemble(
            "  ", (full, "primary"), (empty, "muted"),
            f" round {state.round} of {research.plan.rounds} ",
            (f" {self._glyphs.dot} ".join(["", *numbers]), "muted"),
            no_wrap=True,
        )  # fmt: skip
        lines = [head, bar]
        if state.claims or state.fresh:
            lines.append(Text("  ").append_text(cells(research, self._palette, self._glyphs)))
        for line in lines:
            line.truncate(width, overflow="ellipsis")
        work = working_line(self._palette, self._glyphs, elapsed, self._doing, self._hint)
        return [*lines, work]

    async def keep_moving(self) -> None:
        """Runs next to the research, so that finished lines go up although nothing happens."""
        import asyncio

        while True:
            await asyncio.sleep(0.1)
            self._settle()


def step_lines(step: Step, palette: Palette, glyphs: Glyphs, width: int) -> list[Text]:
    """What a step looks like while the research runs: one line, sometimes with a few more."""
    text = safe_text(" ".join(step.text.split()))
    detail = [safe_text(line) for line in step.detail.split("\n") if line.strip()]
    lines: list[Text] = []
    if step.kind == "round":
        rule = f"{glyphs.full * 3} {text} "
        lines.append(gradient(rule + glyphs.full * max(0, min(60, width - 2) - len(rule)), palette))
        lines += [Text(f"  {glyphs.right} {line}", "muted") for line in detail]
    elif step.kind in {"plan", "gap"}:
        mark = glyphs.opened if step.kind == "plan" else "?"
        lines.append(Text.assemble((f"{mark} ", "primary"), text))
        lines += [Text(f"  {line}", "muted") for line in detail]
    elif step.kind == "skip":
        lines.append(Text(f"{glyphs.dot} {text}", "muted"))
    elif step.kind == "error":
        lines.append(Text(f"{glyphs.cross} {text}", "error"))
        lines += [Text(f"  {line}", "muted") for line in detail]
    elif step.kind == "search":
        lines.append(Text.assemble((f"{glyphs.right} ", "primary"), text))
    elif step.kind == "check":
        lines.append(Text.assemble((f"{glyphs.tick} ", "primary"), (text, "bold")))
    else:
        lines.append(Text.assemble((f"{glyphs.tick} ", "primary"), text))
    for line in lines:
        line.no_wrap, line.overflow = True, "ellipsis"
        if cell_len(line.plain) >= width:
            line.truncate(width - 1, overflow="ellipsis")
    return lines


def plan_text(plan: Plan) -> str:
    rounds = "1 round" if plan.rounds == 1 else f"up to {plan.rounds} rounds"
    return f"{rounds}, {plan.words} words, .{plan.format}"


def details(research: Research, now: float) -> list[tuple[str, str]]:
    """Everything about one research, as rows."""
    state, plan = research.state, research.plan
    used = state.usage.sent_tokens
    rows = [
        ("topic", research.topic),
        ("wanted", research.description),
        ("status", status_text(research, now) + (", archived" if research.archived else "")),
        ("problem", research.problem),
        ("ended", state.ended),
        ("settings", plan_text(plan)),
        ("done", _done_text(state)),
        (
            "statements",
            f"{len(state.claims)}, {state.count('confirmed')} confirmed, "
            f"{state.count('disputed')} disputed",
        ),
        ("model", research.model),
        ("tokens", f"{short_number(used)} in, {short_number(state.usage.output_tokens)} out"),
        ("started", _moment(research.created)),
        ("reports", "\n".join(research.files)),
        ("id", research.id),
    ]
    return [(name, safe_text(value)) for name, value in rows if value]


def _done_text(state: State) -> str:
    """Such as `round 2, 22 tool calls (8 searches, 14 pages opened), 23 requests, 1m 27s`."""
    if not state.asked:
        return ""
    tally = state.tally
    parts = [f"round {state.round}"]
    if tally.calls:
        what = f"{tally.searches} searches, {tally.opened} pages opened"
        parts.append(f"{tally.calls} tool calls ({what})")
        parts.append(f"{tally.requests} requests to the model, {time_text(tally.seconds)}")
    return ", ".join(parts)


def result_panel(research: Research, palette: Palette, glyphs: Glyphs) -> RenderableType:
    """The summary and the key findings. The rest is in the file."""
    from rich.markdown import Markdown  # loads slowly

    assert research.report is not None
    summary, findings = main_points(research)
    text = safe_text("\n".join([summary, "", *(f"- {finding}" for finding in findings[:6])]))
    return Panel(
        Markdown(text, code_theme=palette.code_theme, hyperlinks=False),
        title=Text(f" {glyphs.tick} {safe_text(research.report.title or research.topic)} ", "bold"),
        title_align="left",
        border_style="primary",
        padding=(0, 1),
    )


def log_view(steps: Sequence[Step], glyphs: Glyphs) -> RenderableType:
    """The whole log, with all details."""
    lines = Text()
    round = 0
    for step in steps:
        if step.round != round:
            round = step.round
            lines.append(f"\n  Round {round}\n", "bold primary")
        style = {"error": "error", "skip": "muted"}.get(step.kind, "")
        clock = datetime.fromtimestamp(step.at).strftime("%H:%M:%S")
        lines.append(f"  {clock}  ", "muted")
        lines.append(f"{step.kind:<7}", "primary")
        lines.append(f"{safe_text(step.text)}\n", style)
        for detail in step.detail.split("\n"):
            if detail.strip():
                lines.append(f"{' ' * 19}{safe_text(detail)}\n", "muted")
    return lines


def _moment(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")
