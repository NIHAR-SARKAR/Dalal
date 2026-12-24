"""How scheduled tasks look. Every effect is a pure function of the time, as in `animations`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from rich.cells import cell_len
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.style import Style
from rich.text import Text

from dalal.cli.animations import flip, gradient, meter, mix, spin
from dalal.cli.render import safe_text
from dalal.cli.theme import Glyphs, Palette
from dalal.core.inputs import show_value
from dalal.scheduler.permission import ALL
from dalal.scheduler.store import Run, Task
from dalal.scheduler.when import countdown, describe, moment_text, next_after

SECONDS = 0.9
SAVED_SECONDS = 0.7
DAY = 86400.0
CAREFUL = {"write_file", "edit_file", "shell"}
"""Tools that change things, shown in the warning colour."""
_RESULT_LINES = 30


def board(
    palette: Palette,
    glyphs: Glyphs,
    tasks: Sequence[Task],
    latest: Mapping[str, Run],
    now: float,
    *,
    width: int,
    done: float = 1.0,
    elapsed: float = 0.0,
) -> RenderableType:
    """The next 24 hours as a line, then a row for each task."""
    width = min(width, 110)
    lines: list[Text] = []
    if any(t.active for t in tasks):
        lines += [*_day_line(palette, glyphs, tasks, now, width - 6, done), Text()]
    rows = [
        line
        for task in tasks
        for line in _rows(palette, glyphs, task, latest.get(task.id), now, width, elapsed)
    ]
    delay = 0.4 / max(1, len(rows))
    lines += [
        flip(line, (done - 0.1 - n * delay) / 0.5, palette, row=n, ascii_only=glyphs.ascii_only)
        for n, line in enumerate(rows)
    ]
    return Group(*lines)


def _day_line(
    palette: Palette, glyphs: Glyphs, tasks: Sequence[Task], now: float, width: int, done: float
) -> list[Text]:
    """A sweep from now to this time tomorrow. Each run is a mark that lights up as it passes."""
    width = max(24, width)
    marks: set[int] = set()
    step = DAY / width
    for task in tasks:
        if task.active:
            for column in range(width):
                due = next_after(task.plan, now + column * step)
                if due is not None and due <= now + (column + 1) * step:
                    marks.add(column)
    head = done * 1.25 * width
    line = Text("  ", no_wrap=True)
    for column in range(width):
        passed = head - column
        if passed <= 0:
            line.append(" ")
        elif column in marks:
            fresh = passed < 4 and done < 1
            colour = Style(color=palette.warning) if fresh else mix(palette, 1.0)
            line.append(glyphs.on, colour + Style(bold=True))
        else:
            glow = max(0.0, 1 - passed / 8) if done < 1 else 0.0
            line.append(glyphs.empty, mix(palette, 0.1 + 0.9 * glow))
    labels = [" "] * width
    for part in range(4):
        moment = datetime.fromtimestamp(now + part * DAY / 4)
        text = moment.strftime("%H:%M") if part else "now"
        column = part * width // 4
        labels[column : column + len(text)] = text
    end = "+24h"
    labels[width - len(end) :] = end
    return [line, Text("  " + "".join(labels[:width]), "muted", no_wrap=True)]


def _rows(
    palette: Palette,
    glyphs: Glyphs,
    task: Task,
    last: Run | None,
    now: float,
    width: int,
    elapsed: float,
) -> list[Text]:
    running = last is not None and last.is_running(now)
    first = Text("  ", no_wrap=True, overflow="ellipsis")
    if running:
        turn = spin(glyphs, elapsed)
        first.append(turn + " " * (3 - cell_len(turn)), "primary")
    elif task.active:
        first.append(f"{glyphs.on}  ", "primary")
    else:
        first.append(f"{glyphs.tick if task.finished(now) else glyphs.off}  ", "muted")
    first.append(_fit(safe_text(task.name), 20), "bold" if task.active else "muted")
    first.append(_fit(state_text(task, last, now), 14), "primary" if task.active else "muted")
    if task.active and task.next_run is not None:
        since = max(task.created, last.started if last else 0.0)
        whole = max(1.0, task.next_run - since)
        full, empty = meter((now - since) / whole, glyphs)
        first.append(full, mix(palette, min(1.0, (now - since) / whole)))
        first.append(f"{empty}  ", "muted")
    else:
        first.append(" " * 12)
    first.append(describe(task.plan), "" if task.active else "muted")

    second = Text("     ", no_wrap=True, overflow="ellipsis")
    if last is not None and not running:
        mark, style = _outcome(glyphs, last)
        second.append(f"{mark} ", style)
        second.append(f"{_ago(now - last.started)}  ", "muted")
    second.append(" ".join(safe_text(task.summary).split()), "muted")
    second.truncate(max(20, width - 2), overflow="ellipsis")
    return [first, second]


def state_text(task: Task, last: Run | None, now: float) -> str:
    if last is not None and last.is_running(now):
        return "running"
    if task.active and task.next_run is not None:
        return f"in {countdown(task.next_run - now)}" if task.next_run > now else "now"
    return "finished" if task.finished(now) else "off"


def card(
    palette: Palette, glyphs: Glyphs, task: Task, now: float, *, problems: Sequence[str] = ()
) -> RenderableType:
    """Everything a person needs to know before saying yes."""
    body = Text()

    def row(name: str, value: str, style: str = "") -> None:
        body.append(f"{name:<8}", "muted")
        body.append(f"{value}\n", style)

    row("When", describe(task.plan), "bold")
    first = next_after(task.plan, now)
    if first is not None:
        row("Next", f"{moment_text(first)}, in {countdown(first - now)}")
    for call in task.calls:
        row("Run", safe_text(call.tool), "warning" if is_careful(call.tool) else "bold")
        for name, value in call.inputs.items():
            row("", f"{safe_text(name)}: {safe_text(show_value(value))}")
    if task.request:
        row("Then" if task.calls else "Do", safe_text(task.request))
    row("Folder", safe_text(task.folder))
    if task.request:
        body.append(f"{'May use':<8}", "muted")
        body.append("" if task.tools else "no tools")
        for number, tool in enumerate(task.tools):
            body.append(", " if number else "")
            body.append(tool_label(tool), "warning" if is_careful(tool) else "")
        if task.tools:
            body.append(f"\n{'':<8}The model works out their inputs from your words.", "muted")
    else:
        body.append(f"{'Then':<8}", "muted")
        body.append("shows you the result, without the model")
    if any(is_careful(tool) for tool in (*task.tools, *(call.tool for call in task.calls))):
        body.append("\n\nThese run without asking you, at any time.", "warning")
    for problem in problems:
        body.append(f"\n{glyphs.dot} {safe_text(problem)}", "warning")
    return Panel(
        body,
        title=Text(f" {safe_text(task.name)} ", f"bold {palette.primary}"),
        title_align="left",
        border_style="primary",
        padding=(0, 1),
    )


def is_careful(tool: str) -> bool:
    return tool in CAREFUL or "__" in tool


def tool_label(tool: str) -> str:
    return f"{tool.removesuffix(ALL)} (all tools)" if tool.endswith(ALL) else safe_text(tool)


def saved_line(palette: Palette, glyphs: Glyphs, text: str, done: float, width: int) -> Text:
    """A bar that fills up and leaves the finished line behind."""
    line = Text(f"  {glyphs.tick} ", "primary", no_wrap=True, overflow="ellipsis")
    line.append(safe_text(text), "")
    if done >= 1:
        return line
    if done < 0.45:
        size = min(max(8, width - 6), 40)
        bar = gradient(glyphs.full * size, palette)
        return Text("  ") + bar[: max(1, round(done / 0.45 * size))]
    return flip(line, (done - 0.45) / 0.55, palette, ascii_only=glyphs.ascii_only)


def result_panel(palette: Palette, glyphs: Glyphs, task: Task, run: Run) -> RenderableType:
    from rich.markdown import Markdown  # loads slowly

    mark, style = _outcome(glyphs, run)
    took = f" {glyphs.dot} {countdown(run.ended - run.started)}" if run.ended else ""
    lines = safe_text(run.result or "It said nothing.", strip_colours=True).split("\n")
    if len(lines) > _RESULT_LINES:
        lines = [*lines[:_RESULT_LINES], f"[{len(lines) - _RESULT_LINES} more lines]"]
    body: list[RenderableType] = [
        Markdown("\n".join(lines), code_theme=palette.code_theme, hyperlinks=False)
    ]
    if run.chat:
        body.append(Text(f"\n/resume {run.chat[:8]} goes on from here", "muted"))
    return Panel(
        Group(*body),
        title=Text.assemble((f" {mark} ", style), (f"{safe_text(task.name)}{took} ", "bold")),
        title_align="left",
        border_style="primary" if run.status == "done" else style,
        padding=(0, 1),
    )


def _outcome(glyphs: Glyphs, run: Run) -> tuple[str, str]:
    if run.status == "done":
        return glyphs.tick, "primary"
    if run.status == "missed":
        return glyphs.off, "warning"
    return glyphs.cross, "error"


def _ago(seconds: float) -> str:
    return "just now" if seconds < 60 else f"{countdown(seconds)} ago"


def _fit(text: str, width: int) -> str:
    """Exactly this wide, with a space at the end."""
    line = Text(text, no_wrap=True)
    line.truncate(width - 1, overflow="ellipsis")
    return line.plain + " " * (width - cell_len(line.plain))
