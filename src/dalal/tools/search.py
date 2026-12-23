"""The search tool."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pydantic import Field

from dalal.core.ports import Preview, Risk, ToolInputError, ToolResult
from dalal.storage.keyfile import key_file_path
from dalal.tools.process import run_process
from dalal.tools.registry import Tool, ToolArgs

WORKER_FLAG = "__search-worker"
"""Makes the packaged program act as the search worker: it has no Python to start."""
TIMEOUT = 30.0
MAX_MATCHES = 200
MAX_OUTPUT_CHARS = 50_000


def worker_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_FLAG]
    return [sys.executable, "-I", str(Path(__file__).with_name("_search_worker.py"))]


class SearchArgs(ToolArgs):
    pattern: str = Field(min_length=1, description="Python regular expression, matched per line.")
    path: str = Field(default=".", description="Folder or file to search.")
    glob: str | None = Field(default=None, description="Only files matching this, such as *.py")
    ignore_case: bool = False


class Search(Tool[SearchArgs]):
    name = "search"
    risk = Risk.READ
    args_type = SearchArgs
    description = (
        "Search file contents. Returns path:line: text for each matching line. "
        "Skips binary files, links, and folders such as .git and node_modules."
    )

    def paths(self, args: SearchArgs) -> tuple[Path, ...]:
        return (self.workspace.resolve(args.path),)

    async def preview(self, args: SearchArgs) -> Preview:
        return Preview(f"Search {args.path} for {args.pattern}")

    async def run(self, args: SearchArgs) -> ToolResult:
        root = self.workspace.resolve(args.path)
        if not root.exists():
            raise ToolInputError(f"no such path: {args.path}")
        try:
            re.compile(args.pattern)
        except re.error as exc:
            raise ToolInputError(f"invalid pattern: {exc}") from exc
        options = {
            "pattern": args.pattern,
            "ignore_case": args.ignore_case,
            "glob": args.glob,
            "root": str(root),
            "base": str(self.workspace.root if self.workspace.is_inside(root) else root),
            "max_matches": MAX_MATCHES,
            "private": str(key_file_path()),
        }
        result = await run_process(
            worker_argv(),
            cwd=self.workspace.root,
            timeout=TIMEOUT,
            output_limit=MAX_OUTPUT_CHARS,
            stdin=json.dumps(options).encode(),
        )
        if result.exit_code is None:
            return ToolResult(
                f"{result.output}\n[timed out after {TIMEOUT:.0f} seconds]", is_error=True
            )
        if result.exit_code != 0:
            return ToolResult(f"The search failed.\n{result.output}", is_error=True)
        return ToolResult(result.output.rstrip().replace("\r\n", "\n") or "No matches.")
