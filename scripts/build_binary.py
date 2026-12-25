"""Build the single-file program: `uv run --group release python scripts/build_binary.py`.

Writes dist/dalal-<system>-<cpu>[.exe], the name the install scripts look for.
"""

from __future__ import annotations

import json
import os
import platform
import struct
import sys
import tomllib
from pathlib import Path

import PyInstaller.__main__
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = {"win32": "windows", "linux": "linux"}
CHAT_APPS = ("telegram", "discord", "whatsapp", "line", "irc")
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


def write_driver_source() -> Path:
    """Where the program gets the browser driver: the package that uv.lock names for this system."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    (package,) = (p for p in lock["package"] if p["name"] == "playwright")
    wheels = {
        tag: wheel
        for wheel in package["wheels"]
        for tag in parse_wheel_filename(wheel["url"].rpartition("/")[2])[3]
    }
    wheel = next(wheels[tag] for tag in sys_tags() if tag in wheels)
    path = ROOT / "build" / "driver.json"
    source = {
        "version": package["version"],
        "url": wheel["url"],
        "sha256": wheel["hash"].removeprefix("sha256:"),
    }
    path.write_text(json.dumps(source), encoding="utf-8")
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
            f"--additional-hooks-dir={ROOT / 'scripts' / 'hooks'}",
            f"--add-data={write_driver_source()}{os.pathsep}dalal/browser",
            f"--distpath={ROOT / 'dist'}",
            f"--workpath={ROOT / 'build'}",
            f"--specpath={ROOT / 'build'}",
            # The chat apps are imported by name, so PyInstaller does not see them by itself.
            *(f"--hidden-import=dalal.connect.channels.{app}" for app in CHAT_APPS),
            "--copy-metadata=pydle",  # it looks up its own version
            "--log-level=WARN",
        ]
    )


if __name__ == "__main__":
    main()
