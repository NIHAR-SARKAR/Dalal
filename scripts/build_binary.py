"""Build the single-file program: `uv run --group release python scripts/build_binary.py`.

Writes dist/dalal-<system>-<cpu>[.exe], the name the install scripts look for.
"""

from __future__ import annotations

import platform
import struct
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
CPUS = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def write_icon(logo: bytes) -> Path:
    """The logo as an .ico, which holds a PNG as it is. Only Windows shows it."""
    width, height = struct.unpack(">II", logo[16:24])
    if (width, height) != (256, 256):
        raise SystemExit(f"the logo must be 256 by 256 pixels, not {width} by {height}")
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(logo), 22)  # a size of 0 means 256
    path = ROOT / "build" / "dalal.ico"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(header + entry + logo)
    return path


def main() -> None:
    icon = write_icon((ROOT / "assets" / "dalal-logo.png").read_bytes())
    name = f"dalal-{SYSTEMS[sys.platform]}-{CPUS[platform.machine().lower()]}"
    PyInstaller.__main__.run(
        [
            str(ROOT / "src" / "dalal" / "__main__.py"),
            "--onefile",
            "--console",
            "--noconfirm",
            f"--name={name}",
            f"--icon={icon}",
            f"--distpath={ROOT / 'dist'}",
            f"--workpath={ROOT / 'build'}",
            f"--specpath={ROOT / 'build'}",
            "--log-level=WARN",
        ]
    )


if __name__ == "__main__":
    main()
