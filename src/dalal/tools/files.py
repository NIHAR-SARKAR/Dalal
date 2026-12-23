"""read_file, write_file, edit_file and list_dir."""

from __future__ import annotations

import asyncio
import difflib
import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from pydantic import Field

from dalal.core.ports import Preview, Risk, ToolInputError, ToolResult
from dalal.tools.registry import Tool, ToolArgs
from dalal.tools.undo import UndoLog
from dalal.tools.workspace import Workspace

T = TypeVar("T")

MAX_FILE_BYTES = 10_000_000
MAX_OUTPUT_CHARS = 50_000
MAX_LINES = 2_000
MAX_ENTRIES = 500
TIMEOUT = 30.0
_BOM = b"\xef\xbb\xbf"


async def _in_thread(work: Callable[[], T]) -> T:
    try:
        async with asyncio.timeout(TIMEOUT):
            return await asyncio.to_thread(work)
    except TimeoutError as exc:
        raise ToolInputError(f"timed out after {TIMEOUT:.0f} seconds") from exc


def read_text(path: Path) -> str:
    """Decode a UTF-8 file, keeping its line endings. Drops a byte order mark."""
    if not path.exists():
        raise ToolInputError(f"no such file: {path.name}")
    if not path.is_file():
        raise ToolInputError(f"not a regular file: {path.name}")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ToolInputError(f"the file is larger than {MAX_FILE_BYTES // 1_000_000} MB")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ToolInputError("this looks like a binary file")
    try:
        return data.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolInputError("the file is not valid UTF-8 text") from exc


def _write_text(undo: UndoLog, path: Path, text: str) -> None:
    """Write UTF-8 exactly as given, keeping an existing byte order mark."""
    bom = b""
    if path.exists():
        if not path.is_file():
            raise ToolInputError(f"not a regular file: {path.name}")
        with path.open("rb") as file:
            bom = _BOM if file.read(3) == _BOM else b""
    undo.write(path, bom + text.encode("utf-8"))


def _diff(name: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        _lines(before), _lines(after), f"a/{name}", f"b/{name}", lineterm=""
    )
    return "\n".join(lines)


def _lines(text: str) -> list[str]:
    """Split on newlines only, so line numbers agree with editors and search."""
    return text.replace("\r\n", "\n").removesuffix("\n").split("\n") if text else []


def _uses_crlf(text: str) -> bool:
    return "\r\n" in text and "\n" not in text.replace("\r\n", "")


class ReadFileArgs(ToolArgs):
    path: str
    offset: int = Field(default=1, ge=1, description="First line to return, counting from 1.")
    limit: int = Field(default=MAX_LINES, ge=1, le=MAX_LINES)


class ReadFile(Tool[ReadFileArgs]):
    name = "read_file"
    risk = Risk.READ
    args_type = ReadFileArgs
    description = (
        "Read a UTF-8 text file. Each line is returned as its number, a tab, then the text. "
        "Use offset and limit to page through long files."
    )

    def paths(self, args: ReadFileArgs) -> tuple[Path, ...]:
        return (self.workspace.resolve(args.path),)

    async def preview(self, args: ReadFileArgs) -> Preview:
        return Preview(f"Read {args.path}")

    async def run(self, args: ReadFileArgs) -> ToolResult:
        path = self.workspace.resolve(args.path)
        lines = _lines(await _in_thread(lambda: read_text(path)))
        if not lines:
            return ToolResult("(the file is empty)")
        if args.offset > len(lines):
            raise ToolInputError(f"offset is past the end: the file has {len(lines)} lines")
        out: list[str] = []
        size = 0
        for number, line in enumerate(lines[args.offset - 1 :], args.offset):
            if len(line) > MAX_OUTPUT_CHARS // 2:
                line = line[: MAX_OUTPUT_CHARS // 2] + " [line cut]"
            entry = f"{number}\t{line}"
            if len(out) == args.limit or size + len(entry) > MAX_OUTPUT_CHARS:
                out.append(f"[{len(lines)} lines in total; continue with offset={number}]")
                break
            out.append(entry)
            size += len(entry) + 1
        return ToolResult("\n".join(out))


class WriteFileArgs(ToolArgs):
    path: str
    content: str


class WriteFile(Tool[WriteFileArgs]):
    name = "write_file"
    risk = Risk.WRITE
    args_type = WriteFileArgs
    description = (
        "Create a file or replace all of its content. Missing folders are created. "
        "To change part of an existing file, use edit_file."
    )

    def __init__(self, workspace: Workspace, undo: UndoLog | None = None) -> None:
        super().__init__(workspace)
        self.undo = undo or UndoLog()

    def paths(self, args: WriteFileArgs) -> tuple[Path, ...]:
        return (self.workspace.resolve(args.path),)

    async def preview(self, args: WriteFileArgs) -> Preview:
        path = self.workspace.resolve(args.path)
        name = self.workspace.display(path)
        if not await _in_thread(path.exists):
            return Preview(f"Create {name}", _diff(name, "", args.content), "diff")
        try:
            before = await _in_thread(lambda: read_text(path))
        except ToolInputError as exc:
            return Preview(f"Replace {name} ({exc})", args.content)
        return Preview(f"Replace {name}", _diff(name, before, args.content), "diff")

    async def run(self, args: WriteFileArgs) -> ToolResult:
        path = self.workspace.resolve(args.path)
        await _in_thread(lambda: _write_text(self.undo, path, args.content))
        count = len(_lines(args.content))
        return ToolResult(f"Wrote {count} lines to {self.workspace.display(path)}")


class EditFileArgs(ToolArgs):
    path: str
    old_text: str = Field(min_length=1, description="Exact text to find, without line numbers.")
    new_text: str
    replace_all: bool = False


class EditFile(Tool[EditFileArgs]):
    name = "edit_file"
    risk = Risk.WRITE
    args_type = EditFileArgs
    description = (
        "Replace exact text in a file. old_text must match once, including whitespace, "
        "so include enough surrounding lines; or set replace_all to change every match."
    )

    def __init__(self, workspace: Workspace, undo: UndoLog | None = None) -> None:
        super().__init__(workspace)
        self.undo = undo or UndoLog()

    def paths(self, args: EditFileArgs) -> tuple[Path, ...]:
        return (self.workspace.resolve(args.path),)

    def _edit(self, args: EditFileArgs) -> tuple[Path, str, str, int]:
        path = self.workspace.resolve(args.path)
        original = read_text(path)
        text, old, new = original, args.old_text, args.new_text
        crlf = _uses_crlf(original)
        if crlf:  # the model sees and writes plain newlines
            text, old, new = (s.replace("\r\n", "\n") for s in (text, old, new))
        count = text.count(old)
        if count == 0:
            raise ToolInputError("old_text was not found in the file")
        if count > 1 and not args.replace_all:
            raise ToolInputError(
                f"old_text matches {count} places; add surrounding lines or set replace_all"
            )
        if old == new:
            raise ToolInputError("old_text and new_text are the same")
        edited = text.replace(old, new)
        return path, original, edited.replace("\n", "\r\n") if crlf else edited, count

    async def preview(self, args: EditFileArgs) -> Preview:
        path, before, after, _ = await _in_thread(lambda: self._edit(args))
        name = self.workspace.display(path)
        return Preview(f"Edit {name}", _diff(name, before, after), "diff")

    async def run(self, args: EditFileArgs) -> ToolResult:
        def work() -> tuple[Path, int]:
            path, _, after, count = self._edit(args)
            _write_text(self.undo, path, after)
            return path, count

        path, count = await _in_thread(work)
        matches = "1 match" if count == 1 else f"{count} matches"
        return ToolResult(f"Replaced {matches} in {self.workspace.display(path)}")


class ListDirArgs(ToolArgs):
    path: str = "."


class ListDir(Tool[ListDirArgs]):
    name = "list_dir"
    risk = Risk.READ
    args_type = ListDirArgs
    description = "List a folder. Folders end with a slash; files show their size in bytes."

    def paths(self, args: ListDirArgs) -> tuple[Path, ...]:
        return (self.workspace.resolve(args.path),)

    async def preview(self, args: ListDirArgs) -> Preview:
        return Preview(f"List {args.path}")

    async def run(self, args: ListDirArgs) -> ToolResult:
        path = self.workspace.resolve(args.path)
        return ToolResult(await _in_thread(lambda: self._list(path)))

    @staticmethod
    def _list(path: Path) -> str:
        if not path.is_dir():
            raise ToolInputError("no such folder")
        with os.scandir(path) as scan:
            entries = sorted(scan, key=lambda e: (not e.is_dir(), e.name.lower()))
        lines = []
        for entry in entries[:MAX_ENTRIES]:
            if entry.is_symlink():
                lines.append(f"{entry.name} (link)")
            elif entry.is_dir():
                lines.append(f"{entry.name}/")
            else:
                lines.append(f"{entry.name} ({entry.stat().st_size})")
        if len(entries) > MAX_ENTRIES:
            lines.append(f"[{len(entries) - MAX_ENTRIES} more entries not shown]")
        return "\n".join(lines) or "(the folder is empty)"
