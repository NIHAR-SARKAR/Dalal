"""Questions in the terminal: lists to move through, and lines to type."""

from __future__ import annotations

import math
import os
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.validation import ValidationError, Validator
from rich.console import Console
from rich.text import Text

from dalal.cli.animations import gradient, mix
from dalal.cli.render import safe_text
from dalal.cli.theme import Glyphs, Palette

T = TypeVar("T")
Check = Callable[[str], str | None]
"""Returns what is wrong with an answer, or None."""

_ROWS = 10
_CASCADE = 0.02  # seconds between one row appearing and the next


class Cancelled(Exception):
    """The user pressed Esc or Ctrl+C instead of answering."""


@dataclass(frozen=True)
class Choice(Generic[T]):
    value: T
    label: str
    hint: str = ""
    key: str = ""
    """A letter that jumps to this choice."""


class Prompts(Protocol):
    async def select(
        self,
        title: str,
        choices: Sequence[Choice[T]],
        *,
        help: str = "",
        default: T | None = None,
        search: bool = False,
        other: Callable[[str], T] | None = None,
    ) -> T:
        """Pick one. With `other`, a search that is not in the list can be used as it is."""
        ...

    async def select_many(
        self, title: str, choices: Sequence[Choice[T]], *, help: str = "", chosen: Sequence[T] = ()
    ) -> list[T]: ...

    async def text(
        self,
        title: str,
        *,
        help: str = "",
        default: str = "",
        placeholder: str = "",
        hidden: bool = False,
        check: Check | None = None,
    ) -> str:
        """Type a line. An empty answer gives the default."""
        ...


async def confirm(prompts: Prompts, title: str, *, help: str = "", default: bool = True) -> bool:
    choices = [Choice(True, "Yes", key="y"), Choice(False, "No", key="n")]
    return await prompts.select(title, choices, help=help, default=default)


def split_words(text: str) -> list[str]:
    """Split like a shell, but keep the backslashes in Windows paths."""
    words = shlex.shlex(text, posix=True, punctuation_chars=False)
    words.whitespace_split = True
    words.commenters = ""
    words.escape = ""
    return list(words)


def show_heading(console: Console, palette: Palette, glyphs: Glyphs, title: str) -> None:
    line = Text("  ", no_wrap=True)
    line.append(f" {title} ", f"bold reverse {palette.primary}")
    line.append(" ")
    rule = gradient(glyphs.full * max(0, min(44, console.width - len(title) - 8)), palette)
    line.append_text(Text.assemble(*reversed([rule[i] for i in range(len(rule))])))
    console.print()
    console.print(line)
    console.print()


@dataclass
class Menu(Generic[T]):
    """What a list shows and which row is active. Knows nothing about the terminal."""

    choices: Sequence[Choice[T]]
    search: bool = False
    other: Callable[[str], T] | None = None
    index: int = 0
    query: str = ""
    marked: set[int] | None = None
    """Rows ticked so far, in a list that allows several."""
    rows: int = _ROWS
    _found: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self._found = list(range(len(self.choices)))

    @property
    def count(self) -> int:
        return len(self._found) + self.offers_query

    @property
    def offers_query(self) -> bool:
        """Whether what was typed can be used although the list does not contain it."""
        typed = self.query.strip()
        return bool(
            self.other and typed and all(self.choices[i].label != typed for i in self._found)
        )

    def move(self, step: int) -> None:
        if self.count:
            self.index = (self.index + step) % self.count

    def page(self, step: int) -> None:
        self.index = max(0, min(self.count - 1, self.index + step * self.rows))

    def type(self, text: str) -> None:
        if self.search:
            self._filter(self.query + text)
            return
        for position, choice in enumerate(self.choices):
            if text.lower() == (choice.key or choice.label[:1]).lower():
                self.index = position
                return

    def erase(self) -> None:
        self._filter(self.query[:-1])

    def _filter(self, query: str) -> None:
        self.query, self.index = query, 0
        words = query.lower().split()
        self._found = [
            number
            for number, choice in enumerate(self.choices)
            if all(word in f"{choice.label} {choice.hint}".lower() for word in words)
        ]
        # Names that start with the query are the likeliest.
        self._found.sort(key=lambda n: not self.choices[n].label.lower().startswith(query.lower()))

    def toggle(self) -> None:
        if self.marked is not None and self._found:
            self.marked ^= {self._found[self.index]}

    def value(self) -> tuple[T, str] | None:
        """The active row's value and label."""
        if self.index < len(self._found):
            choice = self.choices[self._found[self.index]]
            return choice.value, choice.label
        if self.offers_query and self.other is not None:
            return self.other(self.query.strip()), self.query.strip()
        return None

    def window(self) -> tuple[list[tuple[int | None, bool]], int, int]:
        """Visible rows (None is the typed text) and how many are hidden above and below."""
        everything: list[int | None] = [*self._found, *([None] if self.offers_query else [])]
        first = max(0, min(self.index - self.rows // 2, len(everything) - self.rows))
        shown = everything[first : first + self.rows]
        rows = [(n, first + position == self.index) for position, n in enumerate(shown)]
        return rows, first, len(everything) - first - len(shown)


class TerminalPrompts:
    def __init__(
        self,
        console: Console,
        palette: Callable[[], Palette],
        glyphs: Glyphs,
        *,
        animate: bool,
        env: Mapping[str, str] = os.environ,
    ) -> None:
        self._console = console
        self._palette = palette
        self._glyphs = glyphs
        self._animate = animate
        self._depth = ColorDepth.DEPTH_1_BIT if env.get("NO_COLOR") else None

    async def select(
        self,
        title: str,
        choices: Sequence[Choice[T]],
        *,
        help: str = "",
        default: T | None = None,
        search: bool = False,
        other: Callable[[str], T] | None = None,
    ) -> T:
        menu = Menu(choices, search=search, other=other)
        if default is not None:
            menu.index = next((n for n, c in enumerate(choices) if c.value == default), 0)
        await self._run(menu, title, help)
        found = menu.value()
        assert found is not None  # Enter does nothing while the list is empty
        self._answered(title, found[1])
        return found[0]

    async def select_many(
        self, title: str, choices: Sequence[Choice[T]], *, help: str = "", chosen: Sequence[T] = ()
    ) -> list[T]:
        menu = Menu(choices, marked={n for n, c in enumerate(choices) if c.value in chosen})
        await self._run(menu, title, help)
        picked = [choices[n] for n in sorted(menu.marked or ())]
        self._answered(title, ", ".join(c.label for c in picked) or "none")
        return [c.value for c in picked]

    async def text(
        self,
        title: str,
        *,
        help: str = "",
        default: str = "",
        placeholder: str = "",
        hidden: bool = False,
        check: Check | None = None,
    ) -> str:
        keys = KeyBindings()

        @keys.add("escape", eager=True)
        def _(event: KeyPressEvent) -> None:
            event.app.exit(exception=Cancelled())

        message: StyleAndTextTuples = [("class:title", f"\n  {title}\n")]
        if help:
            message.append(("class:muted", f"  {help}\n"))
        message.append(("class:prompt", f"  {self._glyphs.prompt} "))
        # A new session each time, so that a hidden answer never enters any history.
        session: PromptSession[str] = PromptSession(
            message,
            is_password=hidden,
            placeholder=[("class:muted", placeholder or default)],
            validator=_Checker(lambda answer: check(answer or default)) if check else None,
            validate_while_typing=False,
            key_bindings=keys,
            style=self._palette().prompt(),
            color_depth=self._depth,
            erase_when_done=True,
        )
        try:
            typed = (await session.prompt_async()).strip()
        except (KeyboardInterrupt, EOFError):
            raise Cancelled from None
        shown = "hidden" if hidden and typed else typed or default or placeholder or "none"
        self._answered(title, shown)
        return typed or default

    def _answered(self, title: str, answer: str) -> None:
        line = Text("  ", no_wrap=True, overflow="ellipsis")
        line.append(f"{self._glyphs.tick} ", "primary")
        line.append(f"{title}  ", "muted")
        line.append(safe_text(answer).replace("\n", " "))
        self._console.print(line)

    async def _run(self, menu: Menu[Any], title: str, help: str) -> None:
        began = time.monotonic()
        keys = KeyBindings()

        def on(*names: str) -> Callable[[Callable[[], object]], None]:
            def add(action: Callable[[], object]) -> None:
                for name in names:
                    keys.add(name, eager=name == "escape")(lambda event: _ignore(action()))

            return add

        on("up", "s-tab", "c-p")(lambda: menu.move(-1))
        on("down", "tab", "c-n")(lambda: menu.move(1))
        on("pageup")(lambda: menu.page(-1))
        on("pagedown")(lambda: menu.page(1))
        on("home")(lambda: menu.page(-len(menu.choices)))
        on("end")(lambda: menu.page(len(menu.choices)))
        on("backspace")(menu.erase)
        on("escape", "c-c", "c-d")(lambda: app.exit(exception=Cancelled()))
        on("enter")(lambda: app.exit() if menu.marked is not None or menu.value() else None)

        @keys.add(Keys.Any)
        def _(event: KeyPressEvent) -> None:
            if event.data == " " and menu.marked is not None:
                menu.toggle()
            elif event.data.isprintable():
                menu.type(event.data)

        @keys.add(Keys.BracketedPaste)
        def _(event: KeyPressEvent) -> None:
            if menu.search:
                menu.type("".join(c for c in event.data if c.isprintable()))

        def draw() -> StyleAndTextTuples:
            menu.rows = max(3, min(_ROWS, app.output.get_size().rows - 9))
            elapsed = time.monotonic() - began if self._animate else math.inf
            return menu_text(menu, title, help, self._palette(), self._glyphs, elapsed)

        app: Application[None] = Application(
            layout=Layout(Window(FormattedTextControl(draw, show_cursor=False))),
            key_bindings=keys,
            style=self._palette().prompt(),
            color_depth=self._depth,
            erase_when_done=True,
            refresh_interval=1 / 15 if self._animate else None,
        )
        app.ttimeoutlen = 0.05  # how long a lone Esc waits for the rest of an arrow key
        await app.run_async()


def menu_text(
    menu: Menu[Any], title: str, help: str, palette: Palette, glyphs: Glyphs, elapsed: float
) -> StyleAndTextTuples:
    text: StyleAndTextTuples = [("class:title", f"\n  {title}")]
    if menu.search:
        text.append(("class:muted", "   search: "))
        text.append(("class:prompt", menu.query + ("_" if elapsed % 1 < 0.6 else " ")))
    text.append(("", "\n"))
    if help:
        text.append(("class:muted", f"  {help}\n"))
    # The active row's bar breathes slowly between the two ends of the gradient.
    glow = 0.65 + 0.35 * math.sin(elapsed * 4) if math.isfinite(elapsed) else 1.0
    colour = mix(palette, glow).color
    bar = f"bold fg:{colour.triplet.hex}" if colour and colour.triplet else "class:prompt"

    rows, above, below = menu.window()
    if above:
        text.append(("class:muted", f"    {glyphs.up} {above} more\n"))
    for position, (number, active) in enumerate(rows):
        if elapsed < position * _CASCADE:
            text.append(("", "\n"))
            continue
        text.append((bar, f"  {glyphs.bar} " if active else "    "))
        if menu.marked is not None and number is not None:
            ticked = number in menu.marked
            mark = glyphs.on if ticked else glyphs.off
            text.append(("class:prompt" if ticked else "class:muted", f"{mark} "))
        if number is None:
            label, hint = f"Use {menu.query.strip()!r}", "not in the list"
        else:
            label, hint = menu.choices[number].label, menu.choices[number].hint
        text.append(("class:active" if active else "class:choice", safe_text(label)))
        if active and hint:
            text.append(("class:muted", f"   {safe_text(hint)}"))
        text.append(("", "\n"))
    if not rows:
        text.append(("class:muted", "    Nothing matches.\n"))
    if below:
        text.append(("class:muted", f"    {glyphs.down} {below} more\n"))
    dot = f" {glyphs.dot} "
    ways = [f"{glyphs.up}{glyphs.down} move"]
    if menu.marked is not None:
        ways.append("Space on or off")
    if menu.search:
        ways.append("type to search")
    text.append(("class:muted", f"  {dot.join([*ways, 'Enter choose', 'Esc cancel'])}"))
    return text


class _Checker(Validator):
    def __init__(self, check: Check) -> None:
        self._check = check

    def validate(self, document: Any) -> None:
        if problem := self._check(document.text.strip()):
            # Without a position the cursor would jump to the start of the line.
            raise ValidationError(len(document.text), problem)


def _ignore(_: object) -> None:
    return None
