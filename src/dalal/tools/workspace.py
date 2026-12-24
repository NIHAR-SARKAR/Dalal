"""Keeps file tools inside the working folder."""

from __future__ import annotations

import os
from pathlib import Path

from dalal.core.ports import ToolInputError
from dalal.storage.keyfile import is_key_file


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def resolve(self, raw: str) -> Path:
        """Turn a model-supplied path into an absolute path with symlinks followed."""
        if not raw.strip():
            raise ToolInputError("the path is empty")
        if "\0" in raw:
            raise ToolInputError("the path contains a null character")
        if os.name == "nt" and raw.replace("/", "\\").startswith("\\\\"):
            # Merely resolving \\host\share makes Windows send credentials to that host.
            raise ToolInputError("network and device paths are not supported")
        path = Path(raw)
        try:
            if raw.startswith("~"):
                path = path.expanduser()
            found = (self.root / path).resolve()
        except (OSError, RuntimeError) as exc:
            raise ToolInputError(f"cannot resolve {raw!r}: {exc}") from exc
        if is_key_file(found):
            raise ToolInputError("this file holds keys or sign-ins, so Dalal does not open it")
        return found

    def is_inside(self, path: Path) -> bool:
        return path.is_relative_to(self.root)

    def outside(self, *paths: Path) -> frozenset[Path]:
        return frozenset(p for p in paths if not self.is_inside(p))

    def display(self, path: Path) -> str:
        """Short name for paths inside the folder, full path otherwise."""
        if not self.is_inside(path):
            return str(path)
        return path.relative_to(self.root).as_posix()
