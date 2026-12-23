"""Decides whether a tool call runs, needs approval, or is refused."""

from __future__ import annotations

from enum import StrEnum

from dalal.core.ports import Risk, ToolRequest


class Mode(StrEnum):
    AUTO = "auto"
    APPROVE = "approve"
    SMART = "smart"
    CHAT = "chat"


MODE_HELP = {
    Mode.SMART: "reads freely, asks before writing or running commands",
    Mode.APPROVE: "asks before every tool",
    Mode.AUTO: "runs everything, but still asks about files outside the folder",
    Mode.CHAT: "no tools",
}


class Verdict(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class PermissionPolicy:
    def __init__(self, mode: Mode = Mode.SMART) -> None:
        self.mode = mode
        self._remembered: set[str] = set()

    def evaluate(self, request: ToolRequest) -> Verdict:
        if self.mode is Mode.CHAT:
            return Verdict.DENY
        if request.check.outside_paths:
            return Verdict.ASK  # in every mode, including auto
        if self.mode is Mode.AUTO:
            return Verdict.ALLOW
        if self.mode is Mode.SMART and request.check.risk is Risk.READ:
            return Verdict.ALLOW
        if request.check.session_key in self._remembered:
            return Verdict.ALLOW
        return Verdict.ASK

    def remember(self, request: ToolRequest) -> None:
        """Stop asking about calls like this one. Ignored for paths outside the folder."""
        if request.can_remember:
            self._remembered.add(request.check.session_key)

    def forget_tools(self, prefix: str) -> None:
        """Ask again about tools whose names start like this: something else may answer now."""
        self._remembered = {key for key in self._remembered if not key.startswith(prefix)}

    def forget_all(self) -> None:
        self._remembered.clear()
