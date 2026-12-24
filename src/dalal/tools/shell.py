"""The shell tool: PowerShell or cmd on Windows, bash, zsh or sh elsewhere.

The user is asked before every command, in every mode.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Collection
from typing import ClassVar, Literal

from pydantic import Field

from dalal.core.ports import Preview, Risk, ToolInputError, ToolResult
from dalal.tools.process import run_process
from dalal.tools.registry import Tool, ToolArgs
from dalal.tools.system import (
    find_programs,
    find_shell,
    is_cmd,
    is_powershell,
    shell_label,
)
from dalal.tools.workspace import Workspace

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
MAX_OUTPUT_CHARS = 30_000

_POWERSHELL_SETUP = (
    "$ProgressPreference = 'SilentlyContinue'; "
    "[Console]::OutputEncoding = $OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
)
# -Command reports only 0 or 1, so pass on the real code of a failed program.
_POWERSHELL_EXIT = "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }"


def clean_env() -> dict[str, str]:
    """The environment as the user set it, without what PyInstaller adds to run itself."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            original = env.pop(f"{name}_ORIG", None)
            env.pop(name, None)
            if original:
                env[name] = original
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def shell_argv(shell: str, command: str) -> list[str] | str:
    """A single text is a line for cmd, which has its own rules for quotes."""
    if is_cmd(shell):
        return f"chcp 65001>nul & {command.strip()}"
    if is_powershell(shell):
        script = _POWERSHELL_SETUP + command + _POWERSHELL_EXIT
        return [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
    return [shell, "-c", command]


class ShellArgs(ToolArgs):
    command: str = Field(min_length=1)
    program: Literal["powershell", "cmd", "bash", "zsh", "sh"] | None = Field(
        default=None, description="Another shell than the usual one."
    )
    timeout: int = Field(default=DEFAULT_TIMEOUT, ge=1, le=MAX_TIMEOUT, description="Seconds.")


class Shell(Tool[ShellArgs]):
    name = "shell"
    risk = Risk.EXECUTE
    always_ask: ClassVar[bool] = True
    args_type = ShellArgs

    def __init__(
        self, workspace: Workspace, *, shell: str | None = None, hidden_env: Collection[str] = ()
    ) -> None:
        super().__init__(workspace)
        self.shell = shell or find_shell()
        self._programs = find_programs()
        self._hidden_env = hidden_env  # may grow when the chat switches to another model

    @property
    def description(self) -> str:
        usual = shell_label(self.shell)
        others = [name for name, path in self._programs.items() if shell_label(path) != usual]
        units = "[math]::Round(X / 1GB, 1)" if is_powershell(self.shell) else "options such as -h"
        return (
            f"Run a command on this computer with {usual}, in the working folder, and return its "
            "output and exit code. Use it for whatever no other tool does: look at or change the "
            "system, start programs, install something. Dalal asks the user before each command, "
            "so do not ask in words. You calculate badly, so sizes must come out of the command in "
            f"the unit you will write, with {units}. "
            + (f"`program` can also be: {', '.join(others)}. " if others else "")
            + ("It does not know && and ||: use ; or if ($?). " if usual.endswith("5.1") else "")
            + "Each call starts a new shell, and there is no keyboard input. "
            "Send the output of anything left running in the background to a file."
        )

    def session_key(self, args: ShellArgs) -> str:
        return f"shell:{args.program or ''}:{args.command}"

    async def preview(self, args: ShellArgs) -> Preview:
        label = shell_label(self._shell_for(args))
        return Preview(f"Run a command with {label}", args.command, "command")

    def _shell_for(self, args: ShellArgs) -> str:
        """Raises ToolInputError with what the model can do instead."""
        shell = self._programs.get(args.program) if args.program else self.shell
        if shell is None:
            there = ", ".join(self._programs)
            raise ToolInputError(f"{args.program} is not on this computer. There is: {there}")
        if is_cmd(shell) and "\n" in args.command.strip():
            raise ToolInputError("cmd takes one line. Join the commands with &&, or use powershell")
        return shell

    async def run(self, args: ShellArgs) -> ToolResult:
        hidden = {name.upper() for name in self._hidden_env}
        env = {k: v for k, v in clean_env().items() if k.upper() not in hidden}
        env |= {"PAGER": "cat", "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0"}
        result = await run_process(
            shell_argv(self._shell_for(args), args.command),
            cwd=self.workspace.root,
            timeout=args.timeout,
            output_limit=MAX_OUTPUT_CHARS,
            env=env,
        )
        output = result.output.replace("\r\n", "\n").strip("\n") or "(no output)"
        if result.exit_code is None:
            note = f"[stopped: timed out after {args.timeout} seconds]"
            return ToolResult(f"{output}\n{note}", is_error=True)
        if result.exit_code != 0:
            return ToolResult(f"{output}\n[exit code {result.exit_code}]", is_error=True)
        return ToolResult(output)
