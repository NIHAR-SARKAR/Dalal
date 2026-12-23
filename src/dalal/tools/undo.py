"""Remembers what files looked like before a turn changed them, so that it can be undone."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

MAX_BYTES = 100_000_000
"""Kept in memory for all turns together. The oldest are dropped first."""


@dataclass
class FileChange:
    path: Path
    before: bytes | None
    """None if the file did not exist."""
    after: bytes | None
    folders: tuple[Path, ...] = ()
    """Folders made for this file, outermost first."""

    @property
    def size(self) -> int:
        return len(self.before or b"") + len(self.after or b"")

    def is_as_left(self) -> bool:
        """Whether the file is still what the turn wrote."""
        try:
            if self.after is not None and self.path.stat().st_size != len(self.after):
                return False
            return _read(self.path) == self.after
        except OSError:
            return False


@dataclass
class Turn:
    request: str = ""
    session: str = ""
    files: dict[Path, FileChange] = field(default_factory=dict)
    other_tools: list[str] = field(default_factory=list)
    """Tools that may have changed something which is not recorded here."""


class UndoLog:
    """Lives as long as the program. Files change in worker threads, so it has a lock."""

    def __init__(self, max_bytes: int = MAX_BYTES) -> None:
        self._turns: list[Turn] = [Turn()]
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def begin(self, request: str, session: str) -> None:
        with self._lock:
            if not self._turns[-1].files:
                self._turns.pop()
            self._turns.append(Turn(request, session))

    def used(self, tool: str) -> None:
        if tool not in self._turns[-1].other_tools:
            self._turns[-1].other_tools.append(tool)

    def write(self, path: Path, data: bytes) -> None:
        """Write a file, and remember it as it was."""
        if path.exists() and path.stat().st_size > self._max_bytes:
            path.write_bytes(data)
            self.used(f"{path.name}, which was too large to remember")
            return
        before = _read(path)
        folders = tuple(reversed([p for p in path.parents if not p.exists()]))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError:
            # It may be half written, which is worth undoing too.
            now = _read(path)
            if now != before:
                self._record(FileChange(path, before, now, folders))
            raise
        self._record(FileChange(path, before, data, folders))

    def _record(self, change: FileChange) -> None:
        with self._lock:
            files = self._turns[-1].files
            earlier = files.get(change.path)
            if earlier is not None:  # what counts is how the turn found it
                change.before, change.folders = earlier.before, earlier.folders
            files[change.path] = change
            while len(self._turns) > 1 and self._size() > self._max_bytes:
                self._turns.pop(0)

    def _size(self) -> int:
        return sum(change.size for turn in self._turns for change in turn.files.values())

    def last(self) -> Turn | None:
        """The latest turn that changed files."""
        return next((turn for turn in reversed(self._turns) if turn.files), None)

    def undo(self, turn: Turn, changes: Iterable[FileChange]) -> list[tuple[FileChange, str]]:
        """Put files back. Returns those that could not be, each with the reason."""
        failed = []
        for change in changes:
            try:
                _put_back(change)
            except OSError as exc:
                failed.append((change, exc.strerror or str(exc)))
            else:
                turn.files.pop(change.path, None)
        return failed


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _put_back(change: FileChange) -> None:
    # A link put there since could lead to a file that the user never approved.
    if change.path.resolve() != change.path:
        raise OSError("it is a link now")
    if change.before is not None:
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.before)
        return
    change.path.unlink(missing_ok=True)
    for folder in reversed(change.folders):
        with contextlib.suppress(OSError):  # something else is in it
            folder.rmdir()
