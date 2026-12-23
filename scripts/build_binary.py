"""Build the single-file program: `uv run --group release python scripts/build_binary.py`.

Writes dist/dalal-<system>-<cpu>[.exe], the name the install scripts look for.
"""

from __future__ import annotations

import platform
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
CPUS = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def main() -> None:
    name = f"dalal-{SYSTEMS[sys.platform]}-{CPUS[platform.machine().lower()]}"
    PyInstaller.__main__.run(
        [
            str(ROOT / "src" / "dalal" / "__main__.py"),
            "--onefile",
            "--console",
            "--noconfirm",
            f"--name={name}",
            f"--distpath={ROOT / 'dist'}",
            f"--workpath={ROOT / 'build'}",
            f"--specpath={ROOT / 'build'}",
            "--log-level=WARN",
        ]
    )


if __name__ == "__main__":
    main()
