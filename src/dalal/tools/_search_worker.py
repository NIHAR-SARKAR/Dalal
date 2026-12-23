"""Searches files for a regular expression.

Runs as a separate process so that a pathological pattern can be killed. It uses only
the standard library, reads its options as JSON on stdin and prints matches as it goes.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from collections.abc import Iterator

SKIP_DIRS = {
    *(".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__"),
    *(".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox"),
}
MAX_FILE_BYTES = 2_000_000
MAX_LINE = 400


def main() -> None:
    options = json.loads(sys.stdin.buffer.read())
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    pattern = re.compile(options["pattern"], re.IGNORECASE if options["ignore_case"] else 0)
    root, base = options["root"], options["base"]
    left = options["max_matches"]
    private = _identity(options["private"])
    for path in _files(root):
        shown = os.path.relpath(path, base).replace(os.sep, "/")
        glob = options["glob"]
        if glob and not (
            fnmatch.fnmatch(shown, glob) or fnmatch.fnmatch(os.path.basename(path), glob)
        ):
            continue
        if private is not None and _identity(path) == private:
            continue  # the user's API keys
        for number, line in _lines(path):
            if pattern.search(line):
                if left == 0:
                    print("[more matches not shown; narrow the search]")
                    return
                left -= 1
                print(f"{shown}:{number}: {line[:MAX_LINE]}", flush=True)


def _identity(path: str) -> tuple[int, int] | None:
    """The same for every name and spelling of one file."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _files(root: str) -> Iterator[str]:
    if os.path.isfile(root):
        yield root
        return
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            path = os.path.join(folder, name)
            # Links could lead outside the folder the user approved.
            if not os.path.islink(path) and os.path.isfile(path):
                yield path


def _lines(path: str) -> list[tuple[int, str]]:
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return []
        with open(path, "rb") as file:
            data = file.read()
    except OSError:
        return []
    if b"\0" in data[:8192]:
        return []
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return list(enumerate(text.removesuffix("\n").split("\n"), 1))


if __name__ == "__main__":
    main()
