"""The settings as tabs with rows: what is shown, which row is active, and what was changed.

It knows nothing about the terminal. `panel_view.py` draws it, and `TerminalPrompts.browse` lets
the user move in it. Changes stay here until whoever opened the panel saves them.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

ON, OFF = "on", "off"
SWITCH: Mapping[str, str] = {ON: "", OFF: ""}


@dataclass(frozen=True)
class Row:
    """One setting. Without `options` and `inside`, Enter leaves the panel to ask questions."""

    key: str
    label: str
    value: str = ""
    hint: str = ""
    options: Mapping[str, str] = field(default_factory=dict)
    """What it can be, in the order that Enter goes through, each with a hint of its own."""
    inside: tuple[Row, ...] = ()
    """Switches that are shown when this one is opened. Switching it switches all of them."""
    costs: Mapping[str, int] = field(default_factory=dict)
    """Tokens in every request while it is on, for each value of the row that `Meter` names."""

    @property
    def asks(self) -> bool:
        return not self.options and not self.inside

    @property
    def is_switch(self) -> bool:
        return bool(self.inside) or self.options.keys() == SWITCH.keys()


@dataclass(frozen=True)
class Group:
    title: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Tab:
    name: str
    groups: tuple[Group, ...]
    short: str = ""
    """Its name in a small window, if the other one is long."""


@dataclass(frozen=True)
class Meter:
    """How many tokens go with every request, shown at the top of one tab."""

    tab: str
    level: str
    """The key of the row whose value says which of the `costs` count."""
    rest: int
    """What is sent whatever is switched on."""
    note: str = ""


@dataclass(frozen=True)
class Line:
    """A heading, or a row, which may belong to the one above it."""

    heading: str = ""
    row: Row | None = None
    parent: Row | None = None


class Panel:
    def __init__(self, tabs: Sequence[Tab], meter: Meter | None = None) -> None:
        self.tabs = tuple(tabs)
        self.meter = meter
        self.tab = 0
        self.index = 0
        self.query = ""
        self.opened: set[str] = set()
        self.saved = {row.key: row.value for row in self._all() if row.options}
        self.values = dict(self.saved)
        self.fresh: set[str] = set()
        """Rows that say something else than before `show`."""
        self.visits = 0
        """How often the user has come here. The first time it opens with an effect."""
        self._before_search = 0

    def show(self, tabs: Sequence[Tab], meter: Meter | None = None) -> None:
        """The settings as they are now. What the user changed here and did not save stays."""
        before = {row.key: row.value for row in self._all()}
        changed = self.changes()
        self.tabs, self.meter = tuple(tabs), meter
        rows = {row.key: row for row in self._all()}
        self.saved = {key: row.value for key, row in rows.items() if row.options}
        self.values = self.saved | {
            key: value
            for key, value in changed.items()
            if key in rows and value in rows[key].options
        }
        self.fresh = {key for key, row in rows.items() if before.get(key, row.value) != row.value}
        self.tab = min(self.tab, len(self.tabs) - 1)
        self.move(0)

    def changes(self) -> dict[str, str]:
        """What the user changed and did not save, by the key of the row."""
        return {k: v for k, v in self.values.items() if v != self.saved[k]}

    # --- what is shown ---

    def _all(self) -> Iterator[Row]:
        for tab in self.tabs:
            yield from _rows_of(tab)

    def lines(self) -> list[Line]:
        """Every line of this tab, or what the search found in all of them."""
        lines: list[Line] = []
        if not self.query:
            for group in self.tabs[self.tab].groups:
                lines.append(Line(group.title))
                for row in group.rows:
                    lines.append(Line(row=row))
                    if row.key in self.opened:
                        lines += [Line(row=inner, parent=row) for inner in row.inside]
            return lines
        words = self.query.lower().split()
        for tab in self.tabs:
            found = [r for r in _rows_of(tab) if all(word in self._text(r) for word in words)]
            if found:
                lines += [Line(tab.name), *(Line(row=row) for row in found)]
        return lines

    def _text(self, row: Row) -> str:
        """What the search looks at."""
        return " ".join([row.label, self.value(row), row.hint, *row.options.values()]).lower()

    def rows(self) -> list[Row]:
        return [line.row for line in self.lines() if line.row is not None]

    @property
    def active(self) -> Row | None:
        rows = self.rows()
        return rows[self.index] if self.index < len(rows) else None

    def value(self, row: Row) -> str:
        if not row.inside:
            return self.values.get(row.key, row.value)
        on = sum(self.value(inner) == ON for inner in row.inside)
        return OFF if not on else ON if on == len(row.inside) else f"{on} of {len(row.inside)}"

    def hint(self, row: Row) -> str:
        """About the value that is chosen now, if there is something to say about it."""
        return row.options.get(self.value(row)) or row.hint

    # --- moving ---

    def turn(self, step: int) -> None:
        if not self.query:
            self.tab = (self.tab + step) % len(self.tabs)
            self.index = 0

    def move(self, step: int) -> None:
        """One row up or down, from the last to the first."""
        self.index = (self.index + step) % max(1, len(self.rows()))

    def page(self, step: int) -> None:
        self.index = max(0, min(len(self.rows()) - 1, self.index + step))

    def type(self, text: str) -> None:
        self._search(self.query + text)

    def erase(self) -> None:
        self._search(self.query[:-1])

    def escape(self) -> bool:
        """Clears the search. Whether there was none, so that the panel closes."""
        if not self.query:
            return True
        self._search("")
        return False

    def _search(self, query: str) -> None:
        query = query.lstrip()
        if query and not self.query:
            self._before_search = self.index
        was, self.query = self.query, query
        if not query:
            self.index = self._before_search if was else self.index
            return
        # What starts with the words is the likeliest, although it stays where it belongs.
        labels = [row.label.lower() for row in self.rows()]
        self.index = next((n for n, s in enumerate(labels) if s.startswith(query.lower())), 0)

    # --- changing ---

    def enter(self) -> Row | None:
        """Change the active row, or open it. Returns a row that has questions to ask."""
        row = self.active
        if row is None:
            return None
        if row.asks:
            return row
        if row.inside and not self.query:
            self.opened ^= {row.key}
        else:
            self._change(row)
        return None

    def space(self) -> None:
        """On or off, or the next value. While searching it is a part of the words."""
        if self.query:
            self.type(" ")
        elif self.active is not None:
            self._change(self.active)

    def _change(self, row: Row) -> None:
        if row.inside:
            wanted = OFF if self.value(row) == ON else ON
            self.values |= {inner.key: wanted for inner in row.inside}
        elif row.options:
            options = list(row.options)
            now = self.value(row)
            at = options.index(now) if now in options else -1
            self.values[row.key] = options[(at + 1) % len(options)]

    # --- tokens ---

    def cost(self, row: Row) -> int:
        """Tokens that this row adds to every request as it is set now."""
        if row.inside:
            return sum(self.cost(inner) for inner in row.inside)
        if self.meter is None or self.value(row) != ON:
            return 0
        return row.costs.get(self.values.get(self.meter.level, ""), 0)

    def tokens(self) -> int:
        """What goes with every request, by what is set here."""
        rest = self.meter.rest if self.meter else 0
        return rest + sum(self.cost(row) for row in self._all() if not row.inside)

    def most_tokens(self) -> int:
        """The same with everything on, at the most expensive level."""
        rest = self.meter.rest if self.meter else 0
        return rest + sum(max(row.costs.values(), default=0) for row in self._all())


def _rows_of(tab: Tab) -> Iterator[Row]:
    for group in tab.groups:
        for row in group.rows:
            yield row
            yield from row.inside
