"""Who did what through a chat app, one JSON object in each line. It holds no messages."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from dalal.connect.models import Address

_KEPT = 2_000
_DETAIL = 300


class AuditLog:
    def __init__(self, path: Path, redact: Callable[[str], str] = lambda text: text) -> None:
        self.path = path
        self._redact = redact

    def add(self, what: str, who: Address | None = None, **details: object) -> None:
        """A log that cannot be written must not stop the work."""
        entry: dict[str, object] = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": what,
        }
        if who is not None:
            entry |= {"channel": who.channel, "user": who.user_id, "chat": who.chat_id}
        entry |= {k: str(v)[:_DETAIL] for k, v in details.items() if v not in (None, "")}
        line = self._redact(json.dumps(entry, ensure_ascii=False))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > 1_000_000:
                lines = self._lines()[-_KEPT:]
                self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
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
