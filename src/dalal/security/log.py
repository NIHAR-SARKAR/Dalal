"""What the security check found, one JSON object in each line."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from dalal.core.events import SecurityAlert

_KEPT = 500


class SecurityLog:
    def __init__(self, path: Path, redact: Callable[[str], str] = lambda text: text) -> None:
        self.path = path
        self._redact = redact
        self.added: list[SecurityAlert] = []
        """Those since the program started."""

    def add(self, alert: SecurityAlert) -> None:
        """A log that cannot be written must not stop the work."""
        self.added.append(alert)
        entry = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            **alert.model_dump(exclude={"type", "call_id"}),
        }
        line = self._redact(json.dumps(entry, ensure_ascii=False))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lines = self._lines()
            if len(lines) >= _KEPT * 2:
                self.path.write_text("\n".join(lines[-_KEPT:]) + "\n", encoding="utf-8")
            with self.path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(line + "\n")
        except OSError:
            return

    def last(self, count: int) -> list[dict[str, object]]:
        """The newest at the end. Lines that make no sense are left out."""
        found: list[dict[str, object]] = []
        for line in self._lines()[-count:]:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                found.append(entry)
        return found

    def _lines(self) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
