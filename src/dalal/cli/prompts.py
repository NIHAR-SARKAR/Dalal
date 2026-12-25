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

from dalal.cli.animations import gradient, light, mix, scrambled
from dalal.cli.effects import reveal
from dalal.cli.panel import Panel, Row
from dalal.cli.panel_view import Motion, PanelView
from dalal.cli.render import safe_text
from dalal.cli.theme import Glyphs, Palette

T = TypeVar("T")
Check = Callable[[str], str | None]
"""Returns what is wrong with an answer, or None."""

_ROWS = 10
_CASCADE = 0.02  # seconds between one row appearing and the next
_DECIPHER = 0.25  # seconds until a line can be read


class Cancelled(Exception):
    """The user pressed Esc or Ctrl+C instead of answering."""


@dataclass(frozen=True)
class Choice(Generic[T]):
    value: T
    label: str
    hint: str = ""
    key: str = ""
    """A letter that jumps to this choice."""
    inside: tuple[Choice[T], ...] = ()
    """Choices that are shown when this one is opened. Marking it means all of them."""
    whole: bool = True
    """With `inside`: its own value stands for all of them. Otherwise theirs are returned."""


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

    async def browse(
        self,
        panel: Panel,
        *,
        palette: Callable[[], Palette] | None = None,
        moves: Callable[[], bool] = lambda: True,
    ) -> Row | None:
        """Let the user move in the settings and change them, until they leave or save.

        Returns the row whose questions are to be asked, or None at the end. `palette` and `moves`
        are asked for each picture, so that a change of the look shows at once.
        """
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


def show_heading(
    console: Console, palette: Palette, glyphs: Glyphs, title: str, *, animate: bool = False
) -> None:
    line = Text("  ", no_wrap=True)
    line.append(f" {title} ", f"bold reverse {palette.primary}")
    line.append(" ")
    rule = gradient(glyphs.full * max(0, min(44, console.width - len(title) - 8)), palette)
    line.append_text(Text.assemble(*reversed([rule[i] for i in range(len(rule))])))
    console.print()
    reveal(console, line, palette, glyphs, animate=animate, seconds=0.35)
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

    def fold(self, opened: bool) -> None:
        """Open or close the active row, if it has something inside."""

    def enter(self) -> bool:
        """Whether Enter ends the question."""
        return self.marked is not None or self.value() is not None

    def is_marked(self, number: int) -> bool:
        return self.marked is not None and number in self.marked

    def picked(self) -> list[Choice[T]]:
        """The marked rows of a list that allows several."""
        return [self.choices[n] for n in sorted(self.marked or ())]

    def lead(self, number: int, glyphs: Glyphs) -> str:
        """What stands before the label."""
        return ""

    def hint(self, number: int, active: bool) -> str:
        return self.choices[number].hint if active else ""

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


class Tree(Menu[T]):
    """A list in which some rows open and show more. Typing searches in all of them."""

    def __init__(self, choices: Sequence[Choice[T]], chosen: Sequence[T]) -> None:
        rows: list[Choice[T]] = []
        self._parent: list[int | None] = []
        for choice in choices:
            top = len(rows)
            rows += [choice, *choice.inside]
            self._parent += [None, *(top for _ in choice.inside)]
        super().__init__(rows, search=True, marked=set())
        self._opened: set[int] = set()
        self.marked = {
            n for n, c in enumerate(rows) if c.value in chosen and (c.whole or not c.inside)
        }
        for top in range(len(rows)):
            self._join(top)
        self._filter("")

    def _within(self, top: int) -> list[int]:
        return [n for n, parent in enumerate(self._parent) if parent == top]

    def _join(self, top: int) -> None:
        """For a row without a value of its own, all of its parts are the same as the whole."""
        within = self._within(top)
        assert self.marked is not None
        if within and not self.choices[top].whole and set(within) <= self.marked:
            self.marked = self.marked - set(within) | {top}

    def _filter(self, query: str) -> None:
        self.query, self.index = query, 0
        self._show()

    def _show(self) -> None:
        words = self.query.lower().split()

        def fits(number: int) -> bool:
            parent = self._parent[number]
            if not words:
                return parent is None or parent in self._opened
            above = self.choices[parent].label if parent is not None else ""
            text = f"{above} {self.choices[number].label} {self.choices[number].hint}".lower()
            return all(word in text for word in words)

        rows = range(len(self.choices))
        found = {n for n in rows if fits(n)}
        above = {parent for n in found if (parent := self._parent[n]) is not None}
        self._found = sorted(found | above)
        if words and found:  # not on the row above, where Space would mark everything
            self.index = self._found.index(min(found))

    def fold(self, opened: bool) -> None:
        if self.query or not self._found:
            return
        row = self._found[self.index]
        parent = self._parent[row]
        top = row if parent is None else parent
        if opened and self._within(top):
            self._opened.add(top)
        elif not opened:
            self._opened.discard(top)
        self._show()
        self.index = self._found.index(row if row in self._found else top)

    def enter(self) -> bool:
        """On a closed row with nothing chosen in it, Enter opens it: people try that first."""
        if self.query or not self._found:
            return True
        row = self._found[self.index]
        within = self._within(row)
        if within and row not in self._opened and not self._count(row):
            self.fold(True)
            return False
        return True

    def toggle(self) -> None:
        if not self._found or self.marked is None:
            return
        row = self._found[self.index]
        parent = self._parent[row]
        within = set(self._within(row))
        if parent is not None and parent in self.marked:  # all of them but this one
            self.marked = (self.marked - {parent} | set(self._within(parent))) - {row}
        elif within:
            marked = row in self.marked
            self.marked = self.marked - within - {row} | (set() if marked else {row})
        else:
            self.marked ^= {row}
            if parent is not None:
                self._join(parent)

    def is_marked(self, number: int) -> bool:
        parent = self._parent[number]
        return super().is_marked(number) or (parent is not None and super().is_marked(parent))

    def picked(self) -> list[Choice[T]]:
        result: list[Choice[T]] = []
        for choice in super().picked():
            result += choice.inside if choice.inside and not choice.whole else [choice]
        return result

    def _count(self, top: int) -> int:
        return sum(self.is_marked(n) for n in self._within(top))

    def lead(self, number: int, glyphs: Glyphs) -> str:
        if self._parent[number] is not None:
            return "    "
        if not self._within(number):
            return "  "
        shown = number in self._opened or bool(self.query)
        return f"{glyphs.opened if shown else glyphs.closed} "

    def hint(self, number: int, active: bool) -> str:
        count = len(self._within(number))
        if not count:
            return super().hint(number, active)
        if super().is_marked(number):
            return f"all {count}"
        some = self._count(number)
        return f"{some} of {count}" if some else self.choices[number].hint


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
        self.animate = animate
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
        menu: Menu[T]
        if any(c.inside for c in choices):
            menu = Tree(choices, chosen)
        else:
            menu = Menu(choices, marked={n for n, c in enumerate(choices) if c.value in chosen})
        await self._run(menu, title, help)
        picked = menu.picked()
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

        began = time.monotonic()

        def message() -> StyleAndTextTuples:
            shown = (time.monotonic() - began) / _DECIPHER if self.animate else 1.0
            text: StyleAndTextTuples = [("class:title", f"\n  {scrambled(title, shown)}\n")]
            if help:
                text.append(("class:muted", f"  {_scrambled_lines(help, shown)}\n"))
            text.append(("class:prompt", f"  {self._glyphs.prompt} "))
            return text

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
            refresh_interval=1 / 15 if self.animate else 0,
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
        reveal(self._console, line, self._palette(), self._glyphs, animate=self.animate)

    async def _run(self, menu: Menu[Any], title: str, help: str) -> None:
        began = moved = time.monotonic()
        place = menu.index, menu.query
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
        on("right")(lambda: menu.fold(True))
        on("left")(lambda: menu.fold(False))
        on("enter")(lambda: app.exit() if menu.enter() else None)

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
            nonlocal moved, place
            now = time.monotonic()
            if place != (menu.index, menu.query):
                place, moved = (menu.index, menu.query), now
            elapsed, since = (now - began, now - moved) if self.animate else (math.inf, math.inf)
            return menu_text(menu, title, help, self._palette(), self._glyphs, elapsed, since)

        app: Application[None] = self._app(draw, keys)
        await app.run_async()

    async def browse(
        self,
        panel: Panel,
        *,
        palette: Callable[[], Palette] | None = None,
        moves: Callable[[], bool] = lambda: True,
    ) -> Row | None:
        panel.visits += 1
        motion = Motion()
        keys = KeyBindings()

        def on(*names: str) -> Callable[[Callable[[], object]], None]:
            def add(action: Callable[[], object]) -> None:
                for name in names:
                    keys.add(name, eager=name == "escape")(lambda event: _ignore(action()))

            return add

        def enter() -> None:
            if (row := panel.enter()) is not None:
                app.exit(result=row)

        on("left", "s-tab")(lambda: panel.turn(-1))
        on("right", "tab")(lambda: panel.turn(1))
        on("up", "c-p")(lambda: panel.move(-1))
        on("down", "c-n")(lambda: panel.move(1))
        on("pageup")(lambda: panel.page(-_ROWS))
        on("pagedown")(lambda: panel.page(_ROWS))
        on("home")(lambda: panel.page(-len(panel.rows())))
        on("end")(lambda: panel.page(len(panel.rows())))
        on("backspace")(panel.erase)
        on("enter")(enter)
        on("escape")(lambda: app.exit(result=None) if panel.escape() else None)
        on("c-c", "c-d")(lambda: app.exit(exception=Cancelled()))

        @keys.add(Keys.Any)
        def _(event: KeyPressEvent) -> None:
            if event.data == " ":
                panel.space()
            elif event.data.isprintable():
                panel.type(event.data)

        @keys.add(Keys.BracketedPaste)
        def _(event: KeyPressEvent) -> None:
            panel.type("".join(c for c in event.data if c.isprintable()))

        def draw() -> StyleAndTextTuples:
            motion.still = not (self.animate and moves())
            motion.watch(panel, time.monotonic())
            size = app.output.get_size()
            view = PanelView((palette or self._palette)(), self._glyphs)
            return view.draw(panel, motion, size.columns, size.rows)

        app: Application[Row | None] = self._app(draw, keys)
        return await app.run_async()

    def _app(self, draw: Callable[[], StyleAndTextTuples], keys: KeyBindings) -> Application[Any]:
        """Something below the transcript that is gone when it is done."""
        app: Application[Any] = Application(
            layout=Layout(Window(FormattedTextControl(draw, show_cursor=False))),
            key_bindings=keys,
            style=self._palette().prompt(),
            color_depth=self._depth,
            erase_when_done=True,
            refresh_interval=1 / 15 if self.animate else None,
        )
        app.ttimeoutlen = 0.05  # how long a lone Esc waits for the rest of an arrow key
        return app


def menu_text(
    menu: Menu[Any],
    title: str,
    help: str,
    palette: Palette,
    glyphs: Glyphs,
    elapsed: float,
    since: float = math.inf,
) -> StyleAndTextTuples:
    """`elapsed` is the time since the list opened, `since` the time since the last move."""
    text: StyleAndTextTuples = [("class:title", f"\n  {scrambled(title, elapsed / _DECIPHER)}")]
    if menu.search:
        text.append(("class:muted", "   search: "))
        text.append(("class:prompt", menu.query + ("_" if elapsed % 1 < 0.6 else " ")))
    text.append(("", "\n"))
    if help:
        text.append(("class:muted", f"  {_scrambled_lines(help, elapsed / _DECIPHER)}\n"))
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
        if number is not None:
            text.append(("class:muted", menu.lead(number, glyphs)))
        if menu.marked is not None and number is not None:
            ticked = menu.is_marked(number)
            mark = glyphs.on if ticked else glyphs.off
            text.append(("class:prompt" if ticked else "class:muted", f"{mark} "))
        if number is None:
            label, hint = f"Use {menu.query.strip()!r}", "not in the list"
        else:
            label, hint = menu.choices[number].label, menu.hint(number, active)
        shown = (elapsed - position * _CASCADE) / _DECIPHER
        label = scrambled(safe_text(label), shown, row=position)
        if active:
            first, last = light(len(label), since, every=2.6)
            text.append(("class:active", label[:first]))
            text.append((f"bold fg:{palette.shine}", label[first:last]))
            text.append(("class:active", label[last:]))
        else:
            text.append(("class:choice", label))
        if hint:
            hint = scrambled(safe_text(hint), min(shown, since / _DECIPHER) if active else shown)
            text.append(("class:muted", f"   {hint}"))
        text.append(("", "\n"))
    if not rows:
        text.append(("class:muted", "    Nothing matches.\n"))
    if below:
        text.append(("class:muted", f"    {glyphs.down} {below} more\n"))
    dot = f" {glyphs.dot} "
    ways = [f"{glyphs.up}{glyphs.down} move"]
    if menu.marked is not None:
        ways.append("Space on or off")
    if isinstance(menu, Tree):
        ways.append(f"{glyphs.right} open")
    if menu.search:
        ways.append("type to search")
    done = "Enter done" if menu.marked is not None else "Enter choose"
    text.append(("class:muted", f"  {dot.join([*ways, done, 'Esc cancel'])}"))
    return text


class _Checker(Validator):
    def __init__(self, check: Check) -> None:
        self._check = check

    def validate(self, document: Any) -> None:
        if problem := self._check(document.text.strip()):
            # Without a position the cursor would jump to the start of the line.
            raise ValidationError(len(document.text), problem)


def _scrambled_lines(text: str, shown: float) -> str:
    return "\n".join(scrambled(line, shown, row=n) for n, line in enumerate(text.split("\n")))


def _ignore(_: object) -> None:
    return None
