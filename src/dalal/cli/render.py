"""Turns agent events into console output."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.live import Live
from rich.panel import Panel
from rich.segment import Segment
from rich.text import Text

from dalal.browser.tools import ACT
from dalal.cli.animations import REDRAWS_PER_SECOND, flip, mix, sign, working_line
from dalal.cli.theme import Glyphs, Palette
from dalal.core import events as ev
from dalal.core.messages import Usage
from dalal.core.ports import Finding, Preview, ToolRequest
from dalal.mcp.lookup import CALL, LOOK_UP, unwrap

if TYPE_CHECKING:
    from rich.markdown import Markdown

_ERROR_LINES = 6
_SETTLE = 0.35  # seconds until the line of a finished tool stands still
_HEAD = 5  # signs that run ahead of the answer while it is written

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
# Control characters, plus invisible and direction-changing ones that can disguise text.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]"
)
_LIST_ITEM = re.compile(r"\s|[-*+](\s|$)|\d{1,9}([.)]|$)")


def safe_text(text: str, *, strip_colours: bool = False) -> str:
    """Make untrusted text safe to print, showing hidden characters as escapes."""
    text = text.replace("\r\n", "\n")
    if strip_colours:
        text = _ANSI.sub("", text)
    return _UNSAFE.sub(_escape, text)


def _escape(match: re.Match[str]) -> str:
    code = ord(match.group())
    return f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}"


def split_finished(text: str) -> tuple[str, str]:
    """Split streamed Markdown into blocks that can no longer change, and the rest."""
    cut = position = 0
    fence = ""
    after_blank = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if after_blank and not fence and stripped and not _LIST_ITEM.match(line):
            cut = position
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
        elif match := re.match(r"\s*(`{3,}|~{3,})", line):
            fence = match[1]
        after_blank = not stripped and line.endswith("\n")
        position += len(line)
    return text[:cut], text[cut:]


class _LastLines:
    """Shows only the end of something taller than the screen, and `head` after its last word."""

    def __init__(self, inner: RenderableType, height: int, head: Sequence[Segment] = ()) -> None:
        self._inner = inner
        self._height = height
        self._head = head

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(self._inner, options.update(height=None), pad=False)
        lines = lines[-self._height :]
        last = max((n for n, line in enumerate(lines) if _written(line)), default=-1)
        for number, line in enumerate(lines):
            if number == last:
                text = "".join(s.text for s in line)
                blank = len(text) - len(text.rstrip())
                used = Segment.get_line_length(line) - blank
                if used + len(self._head) < options.max_width:
                    line = [*Segment.adjust_line_length(line, used), *self._head]
            yield from line
            yield Segment.line()


def _written(line: list[Segment]) -> bool:
    return any(s.text.strip() for s in line)


def describe_call(name: str, args: dict[str, Any]) -> str:
    """A short label such as `read_file src/app.py`."""
    if name == CALL:
        name, inner = unwrap(args)
        args = inner or {}
    elif name == LOOK_UP:
        names = args.get("names")
        return safe_text(f"look up {', '.join(map(str, names)) if isinstance(names, list) else ''}")
    if name == ACT:
        parts = (args.get(key) for key in ("action", "ref"))
        return " ".join(safe_text(str(part)) for part in (name, *parts) if part)
    for key in ("command", "path", "pattern", "query", "url"):
        if isinstance(value := args.get(key), str):
            first, *more = safe_text(value).strip().split("\n")
            return f"{safe_text(name)} {first}{' ...' if more else ''}"
    return safe_text(name)


def describe_usage(used: Usage) -> str:
    """Tokens of one turn. Empty if the server does not count them."""
    if not used.context_tokens:
        return ""
    text = f"{short_number(used.sent_tokens)} tokens in"
    if used.cache_read_tokens:
        text += f" ({short_number(used.cache_read_tokens)} from cache)"
    return f"{text}, {short_number(used.output_tokens)} out"


def short_number(count: int) -> str:
    """950, 1.2k, 48k, 1.3M."""
    for size, unit in ((1_000_000, "M"), (1_000, "k")):
        if count >= size:
            value = count / size
            return f"{value:.1f}{unit}" if value < 10 else f"{value:.0f}{unit}"
    return str(count)


def render_preview(preview: Preview) -> RenderableType:
    body = safe_text(preview.body)
    if preview.kind != "diff":
        return Text(body)
    text = Text()
    for line in body.split("\n"):
        if line.startswith(("+++", "---", "@@")):
            style = "muted"
        elif line.startswith("+"):
            style = "primary"
        elif line.startswith("-"):
            style = "error"
        else:
            style = ""
        text.append(line + "\n", style)
    text.rstrip()
    return text


def finding_panel(finding: Finding) -> Panel:
    body = Text()
    body.append(f"This call {safe_text(finding.reason)}.\n")
    body.append("Seen in  ", "muted")
    body.append(f"{safe_text(finding.evidence)}\n")
    body.append("If you did not expect this, say No. ", "bold")
    body.append(finding.id, "muted")
    title = Text(f" Security check, {finding.percent}% sure ", "error")
    return Panel(body, title=title, title_align="left", border_style="error", padding=(0, 1))


def alert_text(alert: ev.SecurityAlert) -> str:
    """One line about something that nobody was asked about."""
    if alert.place == "result":
        what = f"{alert.tool} returned text that {alert.reason}"
    else:
        what = f"{alert.tool}: this call {alert.reason}"
    return safe_text(f"{alert.finding_id}, {alert.confidence:.0%} sure. {what}: {alert.evidence}")


def approval_panel(request: ToolRequest) -> Panel:
    preview = request.check.preview
    title = Text(f" {safe_text(preview.title)} ", "warning")
    return Panel(
        render_preview(preview) if preview.body else Text(safe_text(str(request.args))),
        title=title,
        title_align="left",
        border_style="warning",
        padding=(0, 1),
    )


class TurnRenderer:
    """Prints one turn. Finished text scrolls away; only the last part is redrawn."""

    def __init__(
        self,
        console: Console,
        palette: Palette,
        glyphs: Glyphs,
        *,
        animate: bool,
        clock: Callable[[], float] = time.monotonic,
        used: Usage | None = None,
        waiting: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._console = console
        self._palette = palette
        self._glyphs = glyphs
        self._animate = animate
        self._clock = clock
        self._used_before = used or Usage()
        self._used = self._used_before
        self._waiting = waiting
        """Names what holds up the whole turn, if anything does."""
        self._text = ""
        self._label: str | None = None
        self._labels: dict[str, str] = {}
        self._since = clock()
        self._live: Live | None = None
        self._settling: tuple[Text, float] | None = None
        """The line of the last tool, which still moves, and since when."""

    def start(self) -> None:
        self._since = self._clock()
        self.resume()

    def pause(self) -> None:
        """Remove the moving part so that something else can use the terminal."""
        self._settle()
        if self._live is not None:
            self._live.stop()
            self._live = None

    def resume(self) -> None:
        if self._animate and self._live is None:
            self._live = Live(
                console=self._console,
                get_renderable=self._view,
                refresh_per_second=REDRAWS_PER_SECOND,
                transient=True,
            )
            self._live.start()

    def stop(self) -> None:
        self._flush()
        self.pause()

    def handle(self, event: ev.AgentEvent) -> None:
        match event:
            case ev.TextDelta():
                self._text += safe_text(event.text)
                finished, self._text = split_finished(self._text)
                self._print_markdown(finished)
            case ev.ToolRequested():
                self._flush()
                self._labels[event.call_id] = describe_call(event.name, event.args)
            case ev.ToolStarted():
                self._label = self._labels.get(event.call_id)
                self._since = self._clock()
            case ev.ToolFinished():
                self._label = None
                self._since = self._clock()
                self._tool_line(event)
            case ev.Compacted():
                self._flush()
                self._settle()
                self._console.print(Text("Earlier conversation summarised.", "muted"))
            case ev.UsageUpdated():
                self._used = event.total
            case ev.Error():
                self._flush()
                self._settle()
                self._console.print(Text(safe_text(event.message), "error"))
            case ev.Notice():
                self._flush()
                self._settle()
                self._console.print(Text(f"  {safe_text(event.message)}", "warning"))
            case ev.SecurityAlert(outcome="warned"):
                self._flush()
                self._settle()
                self._console.print(Text(f"  ! {alert_text(event)}", "warning"))
                if event.place == "result":
                    self._console.print(Text("  The model is told not to follow it.", "muted"))
            case ev.TurnFinished():
                self._flush()
                self._settle()
                if event.reason is ev.FinishReason.CANCELLED:
                    self._console.print(Text("Cancelled.", "warning"))
                if used := describe_usage(self._used.since(self._used_before)):
                    self._console.print(Text(f"  {used}", "muted"))
            case _:
                pass

    def _view(self) -> RenderableType:
        line = working_line(
            self._palette,
            self._glyphs,
            self._clock() - self._since,
            self._waiting() or self._label,
            hint="Esc to cancel",
        )
        parts: list[RenderableType] = []
        if (settling := self._settling) is not None:
            tool, since = settling
            shown = (self._clock() - since) / _SETTLE
            parts.append(flip(tool, shown, self._palette, ascii_only=self._glyphs.ascii_only))
        if self._text.strip():
            height = max(3, self._console.height - 5)
            parts.append(_LastLines(self._markdown(self._text), height, self._writing_head()))
        return Group(*parts, line)

    def _writing_head(self) -> list[Segment]:
        """Signs that are not deciphered yet. They stand after the text and never hide any of it."""
        now = self._clock()
        ascii_only = self._glyphs.ascii_only
        return [
            Segment(sign("x", 0, n, now, ascii_only=ascii_only), mix(self._palette, 1 - n / _HEAD))
            for n in range(_HEAD)
        ]

    def _markdown(self, text: str) -> Markdown:
        from rich.markdown import Markdown  # loads slowly

        # hyperlinks=False prints addresses in full instead of hiding them behind text.
        return Markdown(text, code_theme=self._palette.code_theme, hyperlinks=False)

    def _print_markdown(self, text: str) -> None:
        if text.strip():
            self._settle()
            self._console.print(self._markdown(text))
            self._console.print()

    def _flush(self) -> None:
        text, self._text = self._text, ""
        self._print_markdown(text)

    def _settle(self) -> None:
        """Print the line that was moving, because something comes after it."""
        if self._settling is not None:
            line, self._settling = self._settling[0], None
            self._console.print(line)

    def _tool_line(self, event: ev.ToolFinished) -> None:
        label = self._labels.pop(event.call_id, safe_text(event.name))
        line = Text(no_wrap=True, overflow="ellipsis")
        if event.is_error:
            line.append(f"{self._glyphs.cross} ", "error")
        else:
            line.append(f"{self._glyphs.tick} ", "primary")
        line.append(label)
        line.append(f"  {event.duration:.1f}s", "muted")
        self._settle()
        if self._live is not None and not event.is_error:
            line.truncate(self._console.width - 1, overflow="ellipsis")
            self._settling = (line, self._clock())
            return
        self._console.print(line)
        if event.is_error:
            lines = safe_text(event.content, strip_colours=True).strip().split("\n")
            if len(lines) > _ERROR_LINES:
                lines = ["...", *lines[-_ERROR_LINES:]]
            for detail in lines:
                self._console.print(Text(f"  {detail}", "muted", no_wrap=True, overflow="ellipsis"))
