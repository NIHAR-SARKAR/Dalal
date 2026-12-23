"""The shell tool: PowerShell on Windows, bash or zsh elsewhere."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Collection
from pathlib import Path

from pydantic import Field

from dalal.core.ports import Preview, Risk, ToolResult
from dalal.tools.process import run_process
from dalal.tools.registry import Tool, ToolArgs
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


def find_shell() -> str:
    """Path of the shell that commands run in."""
    if os.name == "nt":
        return shutil.which("pwsh") or shutil.which("powershell") or "powershell"
    preferred = os.environ.get("SHELL", "")
    if Path(preferred).name in {"bash", "zsh"} and os.access(preferred, os.X_OK):
        return preferred
    return shutil.which("bash") or shutil.which("zsh") or "/bin/sh"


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


def shell_argv(shell: str, command: str) -> list[str]:
    if Path(shell).stem.lower() in {"pwsh", "powershell"}:
        script = _POWERSHELL_SETUP + command + _POWERSHELL_EXIT
        return [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
    return [shell, "-c", command]


class ShellArgs(ToolArgs):
    command: str = Field(min_length=1)
    timeout: int = Field(default=DEFAULT_TIMEOUT, ge=1, le=MAX_TIMEOUT, description="Seconds.")


class Shell(Tool[ShellArgs]):
    name = "shell"
    risk = Risk.EXECUTE
    args_type = ShellArgs

    def __init__(
        self, workspace: Workspace, *, shell: str | None = None, hidden_env: Collection[str] = ()
    ) -> None:
        super().__init__(workspace)
        self.shell = shell or find_shell()
        self._hidden_env = hidden_env  # may grow when the chat switches to another model

    @property
    def description(self) -> str:
        return (
            f"Run a command with {Path(self.shell).stem} in the working folder and return its "
            "output and exit code. Each call starts a new shell, and there is no keyboard input. "
            "Send the output of anything left running in the background to a file."
        )

    def session_key(self, args: ShellArgs) -> str:
        return f"shell:{args.command}"

    async def preview(self, args: ShellArgs) -> Preview:
        return Preview("Run a command", args.command, "command")

    async def run(self, args: ShellArgs) -> ToolResult:
        hidden = {name.upper() for name in self._hidden_env}
        env = {k: v for k, v in clean_env().items() if k.upper() not in hidden}
        env |= {"PAGER": "cat", "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0"}
        result = await run_process(
            shell_argv(self.shell, args.command),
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
