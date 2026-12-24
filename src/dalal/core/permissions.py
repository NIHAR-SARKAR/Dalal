"""Decides whether a tool call runs, needs approval, or is refused."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from dalal.core.ports import Risk, ToolRequest


class Mode(StrEnum):
    AUTO = "auto"
    APPROVE = "approve"
    SMART = "smart"
    CHAT = "chat"
    ADMIN = "admin"


MODE_HELP = {
    Mode.SMART: "reads freely, asks before writing or running commands",
    Mode.APPROVE: "asks before every tool",
    Mode.AUTO: "runs everything, but still asks about files outside the folder",
    Mode.CHAT: "no tools",
    Mode.ADMIN: "runs everything everywhere, asks about a tool until you say Always",
}


class Verdict(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class PermissionPolicy:
    def __init__(
        self, mode: Mode = Mode.SMART, *, always: Callable[[str], bool] = lambda tool: False
    ) -> None:
        """`always` knows the tools that the user never wants to be asked about in admin mode."""
        self.mode = mode
        self.everything = False
        """In admin mode, ask about nothing at all."""
        self._always = always
        self._granted: set[str] = set()
        self._remembered: set[str] = set()

    def evaluate(self, request: ToolRequest) -> Verdict:
        if self.mode is Mode.CHAT:
            return Verdict.DENY
        if self.mode is Mode.ADMIN:
            return Verdict.ALLOW if self._is_granted(request) else Verdict.ASK
        if request.check.outside_paths or request.finding is not None:
            return Verdict.ASK  # also in auto mode
        if self.mode is Mode.AUTO:
            return Verdict.ALLOW
        if self.mode is Mode.SMART and request.check.risk is Risk.READ:
            return Verdict.ALLOW
        if request.check.session_key in self._remembered:
            return Verdict.ALLOW
        return Verdict.ASK

    def remember(self, request: ToolRequest) -> None:
        """Stop asking about calls like this one. Ignored for paths outside the folder.

        In admin mode it stands for the whole tool, wherever it works.
        """
        if self.mode is Mode.ADMIN:
            self._granted.add(request.tool)
        elif request.can_remember:
            self._remembered.add(request.check.session_key)

    def _is_granted(self, request: ToolRequest) -> bool:
        harmless = request.check.risk is Risk.READ and not request.check.outside_paths
        tool = request.tool
        return harmless or self.everything or tool in self._granted or self._always(tool)

    def revoke(self, tool: str | None = None) -> None:
        """Ask again in admin mode, about one tool or about all."""
        self.everything = False
        self._granted = {t for t in self._granted if tool is not None and t != tool}

    def forget_tools(self, prefix: str) -> None:
        """Ask again about tools whose names start like this: something else may answer now."""
        self._remembered = {key for key in self._remembered if not key.startswith(prefix)}
        self._granted = {tool for tool in self._granted if not tool.startswith(prefix)}

    def forget_all(self) -> None:
        self._remembered.clear()
