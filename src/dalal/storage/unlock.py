"""Opens the GNOME keyring from a terminal, on Linux systems without a desktop such as WSL.

On a desktop, logging in opens the keyring, or a window asks for its password. Without one nobody
asks, and the keyring stays locked. So Dalal asks, and hands the password to the keyring's own
program. It is stored nowhere, and the keyring stays open until the system restarts.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import time
from enum import StrEnum
from pathlib import Path

PROGRAM = "gnome-keyring-daemon"
_SECONDS = 15
_READY_SECONDS = 4.0


class Keyring(StrEnum):
    NEW = "new"
    """Installed, but it has no password yet, so it cannot keep anything."""
    LOCKED = "locked"
    OPEN = "open"
    ELSEWHERE = "elsewhere"
    """Not opened from a terminal: another system, a desktop, or no GNOME keyring."""


def keyring_state() -> Keyring:
    """Looks only. Never makes a window or a question appear."""
    if sys.platform != "linux" or os.environ.get("XDG_CURRENT_DESKTOP"):
        return Keyring.ELSEWHERE
    if shutil.which(PROGRAM) is None:
        return Keyring.ELSEWHERE
    try:
        service = importlib.import_module("secretstorage")
        connection = service.dbus_init()
    except Exception:  # there is no session bus, so nothing can reach a keyring
        return Keyring.ELSEWHERE
    try:
        return Keyring.LOCKED if service.Collection(connection).is_locked() else Keyring.OPEN
    except Exception:  # it has no default collection, or did not start
        return Keyring.LOCKED if _login_file().exists() else Keyring.NEW
    finally:
        connection.close()


def open_keyring(password: str) -> bool:
    """Open the keyring, or create it with this password. False if the password is wrong."""
    from dalal.tools.shell import clean_env

    try:
        # "replace" because a running keyring does not take a password from here.
        subprocess.run(
            [PROGRAM, "--replace", "--unlock", "--components=secrets"],
            input=password.encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=clean_env(),
            timeout=_SECONDS,
            start_new_session=True,  # it has to outlive this terminal
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    until = time.monotonic() + _READY_SECONDS
    while (state := keyring_state()) is not Keyring.OPEN and time.monotonic() < until:
        time.sleep(0.1)
    return state is Keyring.OPEN


def how_to_install() -> str:
    """The command that installs a keyring here. Empty if Dalal does not know it."""
    if sys.platform != "linux" or shutil.which(PROGRAM):
        return ""
    for program, command in (
        ("apt", "sudo apt update && sudo apt install --no-install-recommends gnome-keyring"),
        ("dnf", "sudo dnf install gnome-keyring"),
        ("pacman", "sudo pacman -S gnome-keyring"),
        ("zypper", "sudo zypper install gnome-keyring"),
    ):
        if shutil.which(program):
            return command
    return ""


def _login_file() -> Path:
    data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data) / "keyrings" / "login.keyring"
