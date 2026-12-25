"""What the user wants Dalal to know in every chat: plain files in `~/.dalal/workspace`.

USER.md holds their details, SOUL.md how Dalal should talk, AGENT.md their rules, and
memory/MEMORY.md what Dalal was asked to remember. All of it goes to the model with each request, so
every file has a limit, and nothing that looks like a password or key is saved.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

USER, SOUL, RULES, MEMORY = "USER.md", "SOUL.md", "AGENT.md", "memory/MEMORY.md"
PLACES = {"details": USER, "memory": MEMORY, "style": SOUL, "rules": RULES}
"""Where each kind of entry of the `remember` tool is kept."""
_RULES_TOO = "AGENTS.md"
LIMITS = {USER: 4_000, SOUL: 4_000, RULES: 8_000, MEMORY: 6_000}
"""Characters of each file that go to the model. A token is about four."""
MAX_FACT = 500

_HEADINGS = {USER: "# About me", SOUL: "# How Dalal talks", RULES: "# My rules", MEMORY: "# Memory"}
_DETAIL = re.compile(r"^\s*[-*]\s+(?P<label>[^:\n]{1,40}):[ \t]*(?P<value>.*)$")
_FACT = re.compile(r"^\s*[-*]\s+(?P<text>.+)$")
_SECRET = re.compile(
    r"\b(pass(word|wort|code|phrase)|pwd|pin( code)?|cvv|cvc|secret|api[ _-]?key|(access )?token)\b"
    r"\s*(is|are|:|=)",
    re.IGNORECASE,
)


class AboutError(Exception):
    """A problem with these files, or with a value, fit to show the user."""


@dataclass(frozen=True)
class Detail:
    label: str
    value: str


def workspace_folder() -> Path:
    return Path.home() / ".dalal" / "workspace"


class About:
    def __init__(self, folder: Path, redact: Callable[[str], str] = lambda text: text) -> None:
        self.folder = folder
        self._redact = redact

    def path(self, name: str) -> Path:
        path = self.folder / name
        if name == RULES and not path.exists() and (self.folder / _RULES_TOO).exists():
            return self.folder / _RULES_TOO
        return path

    def read(self, name: str) -> str:
        """The whole file, or nothing if there is none."""
        path = self.path(name)
        try:
            return path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeError) as exc:
            raise AboutError(f"Cannot read {path}: {exc}") from exc

    # --- the user's details ---

    def details(self) -> list[Detail]:
        """Lines such as `- Name: Asha`. Those without a value are left out."""
        found = (_DETAIL.match(line) for line in self.read(USER).splitlines())
        return [Detail(m["label"].strip(), m["value"].strip()) for m in found if m and m["value"]]

    def set_detail(self, label: str, value: str) -> None:
        """Add or change one line and keep the rest of the file. An empty value removes it."""
        label, value = one_line(label), self.clean(value) if value.strip() else ""
        if not label or ":" in label or len(label) > 40:
            raise AboutError("A name for a detail has up to 40 characters and no colon.")
        self.check_secret(f"{label}: {value}")
        lines = self.read(USER).splitlines() or [_HEADINGS[USER], ""]
        new = [f"- {label}: {value}"] if value else []
        for number, line in enumerate(lines):
            match = _DETAIL.match(line)
            if match and match["label"].strip().casefold() == label.casefold():
                lines[number : number + 1] = new
                break
        else:
            lines += new
        self._write(USER, lines)

    # --- memory ---

    def facts(self) -> list[str]:
        found = (_FACT.match(line) for line in self.read(MEMORY).splitlines())
        return [m["text"].strip() for m in found if m]

    def remember(self, fact: str, today: date) -> str:
        """Add a line. Returns it as saved."""
        fact = self.clean(fact)
        self.check_secret(fact)
        if any(_undated(known).casefold() == fact.casefold() for known in self.facts()):
            raise AboutError("That is already remembered.")
        line = f"{fact} ({today.isoformat()})"
        lines = self.read(MEMORY).splitlines() or [_HEADINGS[MEMORY], ""]
        self._write(MEMORY, [*lines, f"- {line}"])
        return line

    def matching(self, text: str) -> list[str]:
        """Remembered lines that contain all these words."""
        words = text.casefold().split()
        return [f for f in self.facts() if words and all(w in f.casefold() for w in words)]

    def forget(self, facts: list[str]) -> None:
        kept = [
            line
            for line in self.read(MEMORY).splitlines()
            if not ((match := _FACT.match(line)) and match["text"].strip() in facts)
        ]
        self._write(MEMORY, kept)

    # --- all files ---

    def add(self, name: str, line: str) -> str:
        """Add one entry to any of the files. Returns it as saved."""
        if name == MEMORY:
            return self.remember(line, date.today())
        line = self.clean(line)
        if name == USER:
            label, colon, value = line.partition(":")
            if not colon or not value.strip():
                raise AboutError("Write a detail with its name: `Email: me@example.com`.")
            self.set_detail(label, value)
        elif line in self.text(name).splitlines():
            raise AboutError("That is already saved.")
        else:
            self.set_text(name, f"{self.text(name)}\n{line}")
        return line

    def find(self, text: str) -> list[tuple[str, str]]:
        """The files and lines that contain all these words."""
        words = text.casefold().split()
        return [
            (name, line)
            for name in LIMITS
            for line in self.text(name).splitlines()
            if line.strip() and words and all(word in line.casefold() for word in words)
        ]

    def drop(self, found: list[tuple[str, str]]) -> None:
        for name in {name for name, _ in found}:
            gone = {line for where, line in found if where == name}
            self._write(name, [x for x in self.read(name).splitlines() if x not in gone])

    # --- SOUL.md and AGENT.md ---

    def set_text(self, name: str, text: str) -> None:
        """Replace what a file says. An empty text removes the file."""
        text = text.strip()
        self.check_secret(text)
        if text:
            self._write(name, [_HEADINGS[name], "", text])
            return
        try:
            self.path(name).unlink(missing_ok=True)
        except OSError as exc:
            raise AboutError(f"Cannot remove {self.path(name)}: {exc}") from exc

    def text(self, name: str) -> str:
        """What a file says, without its heading."""
        return self.read(name).removeprefix(_HEADINGS[name]).strip()

    # --- for the model ---

    def instructions(self) -> list[tuple[str, str]]:
        """What the user wants of Dalal, as sources and texts for the system prompt."""
        parts = ((str(self.path(name)), self._part(name)) for name in (RULES, SOUL))
        return [(source, text) for source, text in parts if text]

    def known(self) -> str:
        """What Dalal knows about the user. Empty if that is nothing."""
        return "\n\n".join(filter(None, (self._part(name) for name in (USER, MEMORY))))

    def too_long(self) -> list[str]:
        """Files of which the model gets only a part."""
        return [name for name, limit in LIMITS.items() if len(self.text(name)) > limit]

    def _part(self, name: str) -> str:
        text, limit = self._redact(self.text(name)), LIMITS[name]
        if name == USER:  # an empty line of a form tells the model nothing
            empty = (m for m in map(_DETAIL.match, text.splitlines()) if m and not m["value"])
            blank = {m.group() for m in empty}
            text = "\n".join(line for line in text.splitlines() if line not in blank).strip()
        if len(text) <= limit:
            return text
        if name == MEMORY:  # the newest lines are at the end
            return text[-limit:].partition("\n")[2]
        return text[:limit].rpartition("\n")[0] or text[:limit]

    def clean(self, value: str) -> str:
        value = one_line(value)
        if not value:
            raise AboutError("There is nothing to save.")
        if len(value) > MAX_FACT:
            raise AboutError(f"Keep it under {MAX_FACT} characters.")
        return value

    def check_secret(self, text: str) -> None:
        if _SECRET.search(text) or self._redact(text) != text:
            raise AboutError(
                "This looks like a password or key. It would go to the model with every message, "
                "so it is not saved."
            )

    def _write(self, name: str, lines: list[str]) -> None:
        path = self.path(name)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.unlink(missing_ok=True)
            # These files are personal, so other accounts of the computer cannot read them.
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open(handle, "w", encoding="utf-8", newline="\n") as file:
                file.write("\n".join(lines).rstrip() + "\n")
            temporary.replace(path)
        except OSError as exc:
            raise AboutError(f"Cannot write {path}: {exc}") from exc


def one_line(text: str) -> str:
    return " ".join(text.split())


def _undated(fact: str) -> str:
    return re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", fact)
