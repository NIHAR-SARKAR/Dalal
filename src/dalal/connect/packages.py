"""Gets the packages that a chat app needs, into the Python that runs Dalal."""

from __future__ import annotations

import importlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from importlib.util import find_spec

from dalal.connect.config import LABELS
from dalal.connect.models import SetupError

_WEB = ("fastapi>=0.130,<1", "uvicorn>=0.40,<1")
PACKAGES: Mapping[str, tuple[str, ...]] = {
    "telegram": ("python-telegram-bot>=22.5,<23",),
    "discord": ("discord.py>=2.6,<3",),
    "whatsapp": _WEB,
    "line": _WEB,
    "irc": ("pydle[sasl]>=1.2,<2", "truststore>=0.10,<1"),
}
"""The same as the extras in pyproject.toml. A linked installation does not know new extras."""
_SECONDS = 300
_SECRET = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)S?$", re.I)


def install_command(name: str) -> list[str] | None:
    """None if there is neither uv nor pip to do it, or if this is the packaged program."""
    if getattr(sys, "frozen", False):
        return None
    packages = PACKAGES[name]
    if (uv := shutil.which("uv")) is not None:
        return [uv, "pip", "install", "--python", sys.executable, *packages]
    if find_spec("pip") is not None:
        return [sys.executable, "-P", "-m", "pip", "install", *packages]
    return None


def _no_window() -> int:
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


def install(name: str) -> None:
    """Raises SetupError with what the installer said."""
    command = install_command(name)
    if command is None:
        raise SetupError("There is neither uv nor pip to install packages with.")
    # The packages may run code of their own while they are built. It gets no keys.
    secret = {n for n in os.environ if _SECRET.search(n) and not n.startswith(("UV_", "PIP_"))}
    try:
        done = subprocess.run(
            command,
            cwd=sys.prefix,  # not the working folder, whose settings for uv may be a stranger's
            env={n: v for n, v in os.environ.items() if n not in secret},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SECONDS,
            creationflags=_no_window(),
        )
    except subprocess.TimeoutExpired:
        raise SetupError(f"Getting the packages for {LABELS[name]} took too long.") from None
    except OSError as exc:
        raise SetupError(f"The installer did not start: {exc.strerror}") from exc
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip()[-600:]
        by_hand = subprocess.list2cmdline(command)
        raise SetupError(f"The packages could not be installed: {said}\nBy hand: {by_hand}")
    importlib.invalidate_caches()  # so that they are found without a new start
