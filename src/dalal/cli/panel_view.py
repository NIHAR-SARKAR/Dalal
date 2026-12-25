"""Draws the settings: tabs like folders, rows in columns, and what moves between them.

A picture depends only on the panel, the size of the window and the time, so it can be drawn for
any window and tested. `Motion` remembers when something changed.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field

from prompt_toolkit.formatted_text import StyleAndTextTuples
from rich.cells import cell_len

from dalal.cli.animations import blend, light, meter, noise, scrambled, sign
from dalal.cli.panel import OFF, ON, Line, Panel, Row
from dalal.cli.render import safe_text
from dalal.cli.theme import Glyphs, Palette

WIDTH, HEIGHT = 78, 24
"""The most that it takes. In a smaller window it takes what there is."""
_SMALL = 60  # columns. Below that, texts are shorter and there are no bars
_LOW = 20  # rows. Below that, there are fewer blank ones
_OPEN_SECONDS = 0.55
_TURN_SECONDS = 0.5
_CHANGE_SECONDS = 0.45
_GLOW_SECONDS = 1.4
_UNFOLD_SECONDS = 0.3
_NEVER = -math.inf


@dataclass
class Motion:
    """When things changed. Everything that moves is a function of the time since then."""

    still: bool = False
    opened: float = _NEVER
    turned: float = _NEVER
    moved: float = _NEVER
    changed: dict[str, float] = field(default_factory=dict)
    unfolded: dict[str, float] = field(default_factory=dict)
    _now: float = 0.0
    _came_from: float = 0.0
    """Where the folder was when the tab changed, counted in tabs."""
    _spent: float = 0.0
    _spent_since: float = _NEVER
    _seen: tuple[int, int, str] | None = None
    _values: dict[str, str] = field(default_factory=dict)
    _tokens: int = 0
    _unfolded: set[str] = field(default_factory=set)

    def watch(self, panel: Panel, now: float) -> None:
        """Compare with the picture before. Call it before each new one."""
        place = panel.tab, panel.index, panel.query
        values = {row.key: panel.value(row) for row in _everything(panel)}
        tokens = panel.tokens()
        if self._seen is None:
            self.moved = now
            if panel.visits <= 1:
                self.opened = now
            self.changed = dict.fromkeys(panel.fresh, now)
            self._came_from, self._spent = panel.tab, tokens
        else:
            tab, index, query = self._seen
            if tab != panel.tab:
                self._came_from = self.folder(tab, now)
                self.turned = now
            if (tab, index, query) != place:
                self.moved = now
            self.changed |= {k: now for k, v in values.items() if self._values.get(k, v) != v}
            self.unfolded |= dict.fromkeys(panel.opened - self._unfolded, now)
            if tokens != self._tokens:
                self._spent, self._spent_since = self.tokens(self._tokens, now), now
        self._now, self._seen, self._values = now, place, values
        self._tokens, self._unfolded = tokens, set(panel.opened)

    def since(self, moment: float) -> float:
        return math.inf if self.still else self._now - moment

    def elapsed(self) -> float:
        """For what goes on without an end."""
        return math.inf if self.still else self._now

    def folder(self, tab: int, now: float | None = None) -> float:
        """Where the folder is on its way to this tab, counted in tabs."""
        since = math.inf if self.still else (self._now if now is None else now) - self.turned
        return tab + (self._came_from - tab) * math.exp(-7 * since)

    def tokens(self, goal: int, now: float | None = None) -> float:
        """The number on the meter, on its way to this one."""
        since = math.inf if self.still else (self._now if now is None else now) - self._spent_since
        return goal + (self._spent - goal) * math.exp(-3.7 * since)


def _everything(panel: Panel) -> list[Row]:
    rows = [row for tab in panel.tabs for group in tab.groups for row in group.rows]
    return [*rows, *(inner for row in rows for inner in row.inside)]


Cell = tuple[str, str, bool]
"""A character, its colour ("" is that of the terminal) and whether it is bold."""
_BLANK: Cell = (" ", "", False)


class Canvas:
    """A picture of characters. What does not fit is left out."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.rows: list[list[Cell]] = [[_BLANK] * width for _ in range(height)]

    def put(self, row: int, column: int, text: str, colour: str = "", *, bold: bool = False) -> int:
        """Returns the column behind the text."""
        for char in text:
            size = cell_len(char)
            if size and 0 <= row < self.height and column >= 0 and column + size <= self.width:
                self.rows[row][column] = (char, colour, bold)
                if size == 2:  # nothing else may be drawn on its second half
                    self.rows[row][column + 1] = ("", colour, bold)
            column += size
        return column

    def text(self) -> StyleAndTextTuples:
        result: StyleAndTextTuples = []
        for number, row in enumerate(self.rows):
            if number:
                result.append(("", "\n"))
            start = 0
            for end in range(1, self.width + 1):
                if end == self.width or row[end][1:] != row[start][1:]:
                    _, colour, bold = row[start]
                    style = " ".join(
                        [*(["bold"] if bold else []), *([f"fg:{colour}"] * (colour != ""))]
                    )
                    result.append((style, "".join(cell[0] for cell in row[start:end])))
                    start = end
        return result


@dataclass
class PanelView:
    palette: Palette
    glyphs: Glyphs

    def draw(self, panel: Panel, motion: Motion, columns: int, rows: int) -> StyleAndTextTuples:
        """`columns` and `rows` are those of the window."""
        self.panel, self.motion = panel, motion
        # The last column stays free, because some terminals begin a new line after it.
        self.canvas = Canvas(max(20, min(WIDTH, columns - 1)), max(9, min(HEIGHT, rows - 1)))
        self.width, self.height = self.canvas.width, self.canvas.height
        self.small, self.low = self.width < _SMALL, self.height < _LOW
        self._tabs()
        left, right = (1, self.width - 2) if self.small else (2, self.width - 3)
        self._search(3 if self.small or self.low else 4, left + 2)
        top = 5 if self.small or self.low else 6
        bottom = self.height - (4 if self.low else 5)
        self._body(top, bottom, left, right)
        if not panel.query:
            self._decipher(top, bottom, left, right)
        self._foot(left + 2)
        self._unfold()
        return self.canvas.text()

    # --- tabs and search ---

    def _tabs(self) -> None:
        put, primary, glyphs = self.canvas.put, self.palette.primary, self.glyphs
        column, gap = (3, 3) if self.small else (5, 5)
        places: list[tuple[int, int]] = []
        names = [tab.name for tab in self.panel.tabs]
        if column + sum(len(name) + gap for name in names) > self.width:
            names = [tab.short or tab.name for tab in self.panel.tabs]
        for name in names:
            places.append((column, len(name)))
            column += len(name) + gap
        put(2, 0, glyphs.empty * self.width, primary)
        searching = bool(self.panel.query)
        if not searching:
            at = self.motion.folder(self.panel.tab)
            before, after = places[math.floor(at)], places[math.ceil(at)]
            start, size = (
                round(a + (b - a) * (at % 1)) for a, b in zip(before, after, strict=True)
            )
            left, right = start - 2, start + size + 1
            put(0, left + 1, glyphs.empty * (size + 2), primary)
            put(2, left + 1, " " * (size + 2))
            top_left, top_right, turn_left, turn_right = glyphs.corners
            for row, one, other in (
                (0, top_left, top_right),
                (1, glyphs.side, glyphs.side),
                (2, turn_left, turn_right),
            ):
                put(row, left, one, primary)
                put(row, right, other, primary)
        for number, (name, (place, _)) in enumerate(zip(names, places, strict=True)):
            active = number == self.panel.tab and not searching
            put(1, place, name, "" if active else self.palette.muted, bold=active)

    def _search(self, row: int, column: int) -> None:
        prompt, query = f"{self.glyphs.prompt} ", self.panel.query
        if not query:
            self.canvas.put(row, column, f"{prompt}type to search all settings", self.palette.muted)
            return
        column = self.canvas.put(row, column, prompt, self.palette.primary, bold=True)
        elapsed = self.motion.elapsed()
        cursor = "_" if not math.isfinite(elapsed) or elapsed % 1 < 0.6 else ""
        self.canvas.put(row, column, query + cursor)

    # --- the rows ---

    def _body(self, top: int, bottom: int, left: int, right: int) -> None:
        panel, muted = self.panel, self.palette.muted
        shown = panel.meter
        rows = bottom - top + 1
        if shown and shown.tab == panel.tabs[panel.tab].name and not panel.query and rows >= 7:
            note = shown.note if rows >= 12 else ""
            self._meter(top, left + 2, note=note)
            top += 4 if note else 3
        lines: list[Line | None] = list(panel.lines())
        if not lines:
            self.canvas.put(top, left + 2, "Nothing matches.", muted)
            return
        space = bottom - top + 1
        groups = sum(bool(line and line.heading) for line in lines)
        if len(lines) + groups - 1 <= space:  # then there is room for a blank line between them
            lines = [
                part
                for n, line in enumerate(lines)
                for part in ([None, line] if n and line and line.heading else [line])
            ]
        active = panel.active
        at = next((n for n, x in enumerate(lines) if x and x.row and x.row is active), 0)
        first = 0
        if len(lines) > space:
            space -= 1
            first = max(0, min(at - space // 2, len(lines) - space))
        for row, line in enumerate(lines[first : first + space], start=top):
            if line is None:
                continue
            if line.heading:
                self._heading(row, left + 2, right, line.heading)
            elif line.row is not None:
                self._row(row, left, right, line.row, line.parent, active=line.row is active)
        if len(lines) > space:
            rest = len(lines) - first - space
            more = f"{self.glyphs.down} {rest} more" if rest else f"{self.glyphs.up} {first} more"
            self.canvas.put(bottom, left + 2, more, muted)

    def _heading(self, row: int, column: int, right: int, title: str) -> None:
        column = self.canvas.put(row, column, title, self.palette.primary, bold=True) + 1
        length = right - column
        for n in range(length):
            if n < length * 0.75 or n % 2 == 0:  # it breaks up towards its end
                self.canvas.put(row, column + n, self.glyphs.empty, self.palette.faint)

    def _row(
        self, row: int, left: int, right: int, item: Row, parent: Row | None, *, active: bool
    ) -> None:
        put, palette, motion, glyphs = self.canvas.put, self.palette, self.motion, self.glyphs
        appears = 1.0
        if parent is not None:
            late = parent.inside.index(item) * 0.05
            since = motion.since(motion.unfolded.get(parent.key, _NEVER)) - late
            appears = since / _UNFOLD_SECONDS
            if appears <= 0:
                return
        if active:
            elapsed = motion.elapsed()
            glow = 0.65 + 0.35 * math.sin(elapsed * 4) if math.isfinite(elapsed) else 1.0
            put(row, left, glyphs.bar, blend(*palette.gradient, glow), bold=True)
        indent = 2 if parent is None else 4
        second = left + (22 if self.small else 32)
        opens = bool(item.inside) and not self.panel.query
        room = second - left - indent - (3 if opens else 1)
        label = scrambled(self._fit(item.label, room), appears, row=row)
        start = left + indent
        behind = put(row, start, label, "" if active else palette.muted, bold=active)
        if active:
            one, other = light(len(label), motion.since(motion.moved), every=2.6)
            put(row, start + cell_len(label[:one]), label[one:other], palette.shine, bold=True)
        if opens:
            mark = glyphs.opened if item.key in self.panel.opened else glyphs.closed
            put(row, behind + 1, mark, palette.gradient[1] if active else palette.primary)
        self._value(row, second, right, item, active=active)

    def _value(self, row: int, column: int, right: int, item: Row, *, active: bool) -> None:
        put, palette, motion = self.canvas.put, self.palette, self.motion
        value = safe_text(self.panel.value(item)).replace("\n", " ")
        since = motion.since(motion.changed.get(item.key, _NEVER))
        usual = palette.muted if value == OFF or (item.asks and not active) else ""
        colour = usual
        if since < _GLOW_SECONDS:  # it lights up, and then takes its own colour
            colour = blend(palette.shine, usual or palette.gradient[1], since / _GLOW_SECONDS)
        if item.is_switch:
            self._switch(row, column, value, since)
            put(row, column + 4, scrambled(value, since / _CHANGE_SECONDS, row=row), colour)
            if item.costs or item.inside:
                self._cost(row, column + (10 if self.small else 12), right, item)
            return
        if item.asks:
            arrow = f" {self.glyphs.right}" if value else self.glyphs.right
            value = self._fit(value, right - column - len(arrow)) + arrow
        else:
            value = self._fit(value, right - column)
        column = put(row, column, scrambled(value, since / _CHANGE_SECONDS, row=row), colour)
        if active and item.options:
            place = list(item.options).index(self.panel.value(item)) + 1
            where = f"{place} of {len(item.options)}"
            if column + 2 + len(where) <= right:
                put(row, column + 2, where, palette.muted)

    def _switch(self, row: int, column: int, value: str, since: float) -> None:
        """A knob on a line. It stands in the middle if only some are on."""
        put, palette, glyphs = self.canvas.put, self.palette, self.glyphs
        slid = min(2.0, 2 * (1 - (1 - min(1.0, since / _CHANGE_SECONDS * 1.6)) ** 3))
        knob = round(slid) if value == ON else 2 - round(slid) if value == OFF else 1
        bright = palette.gradient[1] if value != OFF else palette.muted
        for n in range(3):
            if n == knob:
                put(row, column + n, glyphs.on, bright)
            elif n < knob:
                put(row, column + n, glyphs.full, bright)
            else:
                put(row, column + n, glyphs.empty, palette.faint)

    def _cost(self, row: int, column: int, right: int, item: Row) -> None:
        put, palette, glyphs = self.canvas.put, self.palette, self.glyphs
        cost = self.panel.cost(item)
        behind = put(row, column, f"{cost:>4}", palette.muted if cost else palette.faint)
        width = 14
        if self.small or behind + 2 + width > right:
            return
        most = max((self.panel.cost(r) for r in _everything(self.panel)), default=0)
        full, empty = meter(cost / max(1, most), glyphs, width)
        for n, char in enumerate(full):
            put(row, behind + 2 + n, char, blend(*palette.gradient, 0.2 + n / width))
        put(row, behind + 2 + len(full), empty, palette.faint)

    def _meter(self, row: int, column: int, *, note: str) -> None:
        """What every request costs with these settings. The bar runs to the new length."""
        put, palette, glyphs = self.canvas.put, self.palette, self.glyphs
        goal, most = self.panel.tokens(), max(1, self.panel.most_tokens())
        now = self.motion.tokens(goal)
        if round(abs(goal - now)) < 3:
            now = goal
        says = "Each request: about " if self.small else "Every request sends about "
        end = put(row, column, says, palette.muted)
        number = f"{round(now, -1):,.0f}"
        end = put(row, end, number, "" if now == goal else palette.shine, bold=True)
        put(row, end + 1, "tokens", palette.muted)
        width = 22 if self.small else 38
        full, empty = meter(now / most, glyphs, width)
        for n, char in enumerate(full):
            put(row + 1, column + n, char, blend(*palette.gradient, n / width))
        put(row + 1, column + len(full), empty, palette.faint)
        saved = round(100 * (1 - goal / most))
        if saved:
            put(row + 1, column + width + 2, f"{saved}% less", palette.gradient[1])
        put(row + 2, column, self._fit(note, self.width - column), palette.muted)

    # --- the lines below ---

    def _foot(self, column: int) -> None:
        panel, muted = self.panel, self.palette.muted
        row = panel.active
        if row is not None:
            hint = safe_text(panel.hint(row)).replace("\n", " ")
            wrapped = textwrap.wrap(hint, self.width - column - 1) or [""]
            most = 1 if self.low else 2
            if len(wrapped) > most:
                wrapped[most - 1] = self._fit(
                    " ".join(wrapped[most - 1 :]), self.width - column - 1
                )
            for n, line in enumerate(wrapped[:most]):
                self.canvas.put(self.height - (2 if self.low else 3) + n, column, line, muted)
        self.canvas.put(self.height - 1, 1 if self.small else 2, self._keys(row), muted)

    def _keys(self, row: Row | None) -> str:
        glyphs, searching = self.glyphs, bool(self.panel.query)
        leave = "Esc clear" if searching else "Esc save" if self.panel.changes() else "Esc close"
        does = ["Enter change"]
        if row is None:
            does = []
        elif row.asks:
            does = ["Enter open"]
        elif row.inside and not searching:
            does = ["Space on/off" if self.small else "Space on or off", "Enter open"]
        ways = [] if searching else [f"{glyphs.sides} tab"]
        if not self.small:
            ways.append(f"{glyphs.up}{glyphs.down} move")
        if self.small and len(does) > 1:
            leave = ""
        return f" {glyphs.dot} ".join(filter(None, [*ways, *does, leave]))

    # --- effects on the finished picture ---

    def _decipher(self, top: int, bottom: int, left: int, right: int) -> None:
        """After a change of the tab, signs turn into text, row by row and from left to right."""
        done = self.motion.since(self.motion.turned) / _TURN_SECONDS
        if done >= 1:
            return
        rows, width = bottom - top + 1, right - left
        glow = self.palette.gradient[1]

        def effect(cell: Cell, row: int, column: int) -> Cell:
            shown = (done - 0.45 * row / rows) / 0.55
            chance = noise(row, column)
            settles = 0.12 + 0.5 * column / width + 0.18 * chance
            if shown >= settles + 0.2 or (cell[0] == " " and shown >= settles):
                return cell
            if shown >= settles:
                return cell[0], glow, True
            if cell[0] == " " or shown < settles - 0.3:
                return _BLANK
            char = sign(cell[0], row, column, done, ascii_only=True)
            return char, blend(*self.palette.gradient, chance), False

        self._paint(effect, range(top, bottom + 1), range(left, right))

    def _unfold(self) -> None:
        """When it opens, it unfolds from a line of light in the middle."""
        done = self.motion.since(self.motion.opened) / _OPEN_SECONDS
        if done >= 1:
            return
        half = (1 - (1 - done) ** 3) * self.height / 2
        middle, centre = (self.height - 1) / 2, self.width / 2

        def effect(cell: Cell, row: int, column: int) -> Cell:
            away, aside = abs(row - middle), abs(column - centre)
            if away > half:
                return _BLANK
            if half - away >= 1:
                return cell
            if aside >= done * 3 * centre:
                return _BLANK
            return self.glyphs.full, blend(*self.palette.gradient, 1 - aside / centre * 0.8), False

        self._paint(effect, range(self.height), range(self.width))

    def _paint(self, effect: Callable[[Cell, int, int], Cell], rows: range, columns: range) -> None:
        for number in rows:
            row = self.canvas.rows[number]
            for column in columns:
                cell = row[column]
                if not cell[0]:  # the second half of a wide character follows the first
                    if cell_len(row[column - 1][0]) != 2:
                        row[column] = _BLANK
                    continue
                shown = effect(cell, number - rows.start, column - columns.start)
                wide = cell_len(cell[0]) == 2
                row[column] = _BLANK if wide and shown[0] != cell[0] else shown

    def _fit(self, text: str, room: int) -> str:
        text = safe_text(text).replace("\n", " ")
        if cell_len(text) <= room:
            return text
        while text and cell_len(text) > max(0, room - 1):
            text = text[:-1]
        return text.rstrip() + self.glyphs.cut
