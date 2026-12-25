"""Finds the adapter for a chat app, and says what to install if its library is missing."""

from __future__ import annotations

import logging
import sys
from importlib import import_module
from importlib.util import find_spec

from dalal.connect.adapter import BaseChannelAdapter
from dalal.connect.config import LABELS, NAMES
from dalal.connect.models import SetupError

_LIBRARIES = {
    "telegram": ("telegram",),
    "discord": ("discord",),
    "whatsapp": ("fastapi", "uvicorn"),
    "line": ("fastapi", "uvicorn"),
    "irc": ("pydle",),
}
WEBHOOKS = frozenset({"whatsapp", "line"})
_SOURCE = "git+https://github.com/NIHAR-SARKAR/Dalal"


def install_hint(name: str) -> str:
    if getattr(sys, "frozen", False):
        command = f'uv tool install --force "dalal-agent[{name}] @ {_SOURCE}"'
        return f"The downloaded program has no chat apps. Install Dalal with uv: {command}"
    return (
        f"{LABELS[name]} needs more packages. Dalal gets them when you run "
        f"`dalal connect add {name}`, or add it in /settings, tab Connectors."
    )


def is_installed(name: str) -> bool:
    if getattr(sys, "frozen", False):
        return False
    return all(find_spec(library) is not None for library in _LIBRARIES[name])


def adapter_class(name: str) -> type[BaseChannelAdapter]:
    if name not in NAMES:
        raise SetupError(f"Unknown chat app: {name}. Choose {', '.join(NAMES)}.")
    if not is_installed(name):
        raise SetupError(install_hint(name))
    # Their logs hold addresses and texts, and would land in the terminal. Dalal has its own.
    for library in ("telegram", "discord", "pydle", "_Bot", "uvicorn", "httpx", "httpcore"):
        logger = logging.getLogger(library)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
    # By name, so that the packaged program does not take in every library.
    found: type[BaseChannelAdapter] = import_module(f"dalal.connect.channels.{name}").ADAPTER
    return found
