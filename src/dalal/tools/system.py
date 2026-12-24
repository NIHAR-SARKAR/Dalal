"""What the model must know about this computer to write commands that work on it."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

WINDOWS_11 = 22_000
"""The first build of Windows 11, which calls itself version 10."""
_INSTALLERS = ("winget", "brew", "apt", "dnf", "pacman", "zypper", "apk")


def describe_system() -> str:
    """Such as `Windows 11 (build 26200), AMD64. Programs are installed with winget`."""
    text = f"{_name()}, {platform.machine() or 'unknown processor'}"
    installers = [name for name in _INSTALLERS if shutil.which(name)]
    return f"{text}. Programs are installed with {installers[0]}" if installers else text


def _name() -> str:
    if sys.platform == "win32":
        build = sys.getwindowsversion().build
        return f"Windows {11 if build >= WINDOWS_11 else 10} (build {build})"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    try:
        name = platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError):
        name = f"{platform.system()} {platform.release()}"
    linux = name if "linux" in name.lower() else f"{name} (Linux)"
    return f"{linux}, inside Windows (WSL)" if "microsoft" in platform.release().lower() else linux


def find_shell() -> str:
    """Path of the shell that commands run in, unless another one is asked for."""
    if os.name == "nt":
        return shutil.which("pwsh") or shutil.which("powershell") or "powershell"
    preferred = os.environ.get("SHELL", "")
    if Path(preferred).name in {"bash", "zsh"} and os.access(preferred, os.X_OK):
        return preferred
    return shutil.which("bash") or shutil.which("zsh") or "/bin/sh"


def find_programs() -> dict[str, str]:
    """The shells of this computer by name, with their paths."""
    if os.name == "nt":
        cmd = os.environ.get("COMSPEC") or shutil.which("cmd")
        found = {"powershell": find_shell(), "cmd": cmd}
    else:
        found = {name: shutil.which(name) for name in ("bash", "zsh", "sh")}
        found["powershell"] = shutil.which("pwsh")
    return {name: path for name, path in found.items() if path}


def is_powershell(shell: str) -> bool:
    return Path(shell).stem.lower() in {"pwsh", "powershell"}


def is_cmd(shell: str) -> bool:
    return Path(shell).stem.lower() == "cmd"


def shell_label(shell: str) -> str:
    """The version matters: the PowerShell that comes with Windows does not know `&&`."""
    name = Path(shell).stem.lower()
    return {"pwsh": "PowerShell 7", "powershell": "Windows PowerShell 5.1"}.get(name, name)
