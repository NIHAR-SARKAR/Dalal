"""The tools that the user never wants to be asked about again in admin mode."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from dalal.storage.config import digest, replace_file


class AdminTools:
    """Kept in the user's config folder. A project cannot add to it."""

    def __init__(self, path: Path, origin: Callable[[str], str]) -> None:
        """`origin` says where a tool comes from, such as the address of its MCP server.

        Another server that takes the same name is asked about again.
        """
        self._path = path
        self._origin = origin

    def allows(self, tool: str) -> bool:
        return self._load().get(tool) == digest(self._origin(tool))

    def names(self) -> list[str]:
        return sorted(self._load())

    def add(self, tool: str) -> None:
        """Raises ConfigError if it cannot be saved."""
        self._save(self._load() | {tool: digest(self._origin(tool))})

    def forget(self, tool: str | None = None) -> None:
        """One tool, or all of them."""
        kept = {k: v for k, v in self._load().items() if tool is not None and k != tool}
        self._save(kept)

    def _save(self, tools: dict[str, str]) -> None:
        replace_file(self._path, json.dumps(tools, indent=2))

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}
