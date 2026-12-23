"""Turns agent events into console output."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.live import Live
from rich.panel import Panel
from rich.segment import Segment
from rich.text import Text

from dalal.cli.animations import REDRAWS_PER_SECOND, working_line
from dalal.cli.theme import Glyphs, Palette
from dalal.core import events as ev
from dalal.core.messages import Usage
from dalal.core.ports import Preview, ToolRequest
from dalal.mcp.lookup import CALL, LOOK_UP, unwrap

if TYPE_CHECKING:
    from rich.markdown import Markdown

_ERROR_LINES = 6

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
    """Shows only the end of something taller than the screen."""

    def __init__(self, inner: RenderableType, height: int) -> None:
        self._inner = inner
        self._height = height

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        lines = console.render_lines(self._inner, options.update(height=None), pad=False)
        for line in lines[-self._height :]:
            yield from line
            yield Segment.line()


def describe_call(name: str, args: dict[str, Any]) -> str:
    """A short label such as `read_file src/app.py`."""
    if name == CALL:
        name, inner = unwrap(args)
        args = inner or {}
    elif name == LOOK_UP:
        names = args.get("names")
        return safe_text(f"look up {', '.join(map(str, names)) if isinstance(names, list) else ''}")
    for key in ("command", "path", "pattern"):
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

    def start(self) -> None:
        self._since = self._clock()
        self.resume()

    def pause(self) -> None:
        """Remove the moving part so that something else can use the terminal."""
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
                self._console.print(Text("Earlier conversation summarised.", "muted"))
            case ev.UsageUpdated():
                self._used = event.total
            case ev.Error():
                self._flush()
                self._console.print(Text(safe_text(event.message), "error"))
            case ev.TurnFinished():
                self._flush()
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
        if not self._text.strip():
            return line
        height = max(3, self._console.height - 4)
        return Group(_LastLines(self._markdown(self._text), height), line)

    def _markdown(self, text: str) -> Markdown:
        from rich.markdown import Markdown  # loads slowly

        # hyperlinks=False prints addresses in full instead of hiding them behind text.
        return Markdown(text, code_theme=self._palette.code_theme, hyperlinks=False)

    def _print_markdown(self, text: str) -> None:
        if text.strip():
            self._console.print(self._markdown(text))
            self._console.print()

    def _flush(self) -> None:
        text, self._text = self._text, ""
        self._print_markdown(text)

    def _tool_line(self, event: ev.ToolFinished) -> None:
        label = self._labels.pop(event.call_id, safe_text(event.name))
        line = Text(no_wrap=True, overflow="ellipsis")
        if event.is_error:
            line.append(f"{self._glyphs.cross} ", "error")
        else:
            line.append(f"{self._glyphs.tick} ", "primary")
        line.append(label)
        line.append(f"  {event.duration:.1f}s", "muted")
        self._console.print(line)
        if event.is_error:
            lines = safe_text(event.content, strip_colours=True).strip().split("\n")
            if len(lines) > _ERROR_LINES:
                lines = ["...", *lines[-_ERROR_LINES:]]
            for detail in lines:
                self._console.print(Text(f"  {detail}", "muted", no_wrap=True, overflow="ellipsis"))
