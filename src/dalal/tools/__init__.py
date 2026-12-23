"""Built-in tools."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from dalal.tools.files import EditFile, ListDir, ReadFile, WriteFile
from dalal.tools.registry import BuiltinTools
from dalal.tools.search import Search
from dalal.tools.shell import Shell
from dalal.tools.workspace import Workspace

__all__ = ["BuiltinTools", "builtin_tools"]


def builtin_tools(root: Path, *, hidden_env: Iterable[str] = ()) -> BuiltinTools:
    """All built-in tools. Variables in `hidden_env` are kept from shell commands."""
    workspace = Workspace(root)
    return BuiltinTools(
        workspace,
        [
            ReadFile(workspace),
            WriteFile(workspace),
            EditFile(workspace),
            ListDir(workspace),
            Search(workspace),
            Shell(workspace, hidden_env=hidden_env),
        ],
    )


TOOL_NAMES = frozenset(
    {"read_file", "write_file", "edit_file", "list_dir", "search", "shell", "load_skill"}
)
"""Names that plugins may not take."""
