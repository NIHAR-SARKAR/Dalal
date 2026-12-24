"""Built-in tools."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from dalal.tools.files import EditFile, ListDir, ReadFile, WriteFile
from dalal.tools.registry import BuiltinTools
from dalal.tools.search import Search
from dalal.tools.shell import Shell
from dalal.tools.undo import UndoLog
from dalal.tools.workspace import Workspace

__all__ = ["BuiltinTools", "builtin_tools"]


def builtin_tools(
    root: Path, *, hidden_env: Collection[str] = (), undo: UndoLog | None = None
) -> BuiltinTools:
    """All built-in tools. Variables in `hidden_env` are kept from shell commands."""
    undo = undo or UndoLog()
    workspace = Workspace(root)
    return BuiltinTools(
        workspace,
        [
            ReadFile(workspace),
            WriteFile(workspace, undo),
            EditFile(workspace, undo),
            ListDir(workspace),
            Search(workspace),
            Shell(workspace, hidden_env=hidden_env),
        ],
    )


TOOL_NAMES = frozenset(
    {
        *("read_file", "write_file", "edit_file", "list_dir", "search", "shell"),
        *("load_skill", "mcp_tools", "mcp_call", "scheduler", "remember", "research"),
        *("web_search", "web_open", "web_look", "web_act"),
    }
)
"""Names that plugins may not take."""
UNDOABLE = TOOL_NAMES - {"shell", "mcp_call", "scheduler", "remember", "web_act", "research"}
"""Tools that change nothing, or whose changes are in the undo log."""
