"""search, shell and the process runner. These start real child processes."""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import sys
import time
from pathlib import Path

import pytest

from dalal.core.ports import ToolInputError, ToolResult
from dalal.tools import builtin_tools, search
from dalal.tools.process import CappedOutput, run_process
from dalal.tools.shell import Shell, ShellArgs
from dalal.tools.system import describe_system, find_programs, find_shell, shell_label
from dalal.tools.workspace import Workspace

WINDOWS = os.name == "nt"
SHELLS = [s for s in (("pwsh", "powershell") if WINDOWS else ("bash", "zsh")) if shutil.which(s)]


@pytest.fixture(params=SHELLS)
def shell(request: pytest.FixtureRequest, tmp_path: Path) -> Shell:
    path = shutil.which(request.param)
    return Shell(Workspace(tmp_path), shell=path, hidden_env=["DALAL_TEST_KEY"])


async def sh(shell: Shell, command: str, limit: int = 60) -> ToolResult:
    return await shell.run(ShellArgs(command=command, timeout=limit))


def test_capped_output() -> None:
    output = CappedOutput(10)
    for chunk in ("abc", "defgh", "ijklmnopqrstuvwxyz"):
        output.add(chunk)
    assert output.text() == "abcde\n[... 16 characters omitted ...]\nvwxyz"
    small = CappedOutput(10)
    small.add("abcdefghij")
    assert small.text() == "abcdefghij"


async def test_shell_basics(shell: Shell, tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x")
    result = await sh(shell, "ls")
    assert "marker.txt" in result.content and not result.is_error
    assert (await sh(shell, "echo 'héllo \"q\" ✓' # note")).content == 'héllo "q" ✓'


async def test_shell_exit_codes(shell: Shell) -> None:
    failed = await sh(shell, f'& "{sys.executable}" -c "exit(7)"' if WINDOWS else "exit 7")
    assert failed.is_error and "[exit code 7]" in failed.content
    missing = await sh(shell, "definitely-not-a-command")
    assert missing.is_error and "definitely-not-a-command" in missing.content


@pytest.mark.skipif(not WINDOWS, reason="cmd is part of Windows")
async def test_cmd_keeps_its_own_rules(tmp_path: Path) -> None:
    tool = Shell(Workspace(tmp_path))

    async def cmd(command: str) -> ToolResult:
        return await tool.run(ShellArgs(command=command, program="cmd"))

    (tmp_path / "with space.txt").write_text("héllo ✓", encoding="utf-8")
    assert (await cmd('type "with space.txt" && echo "a b" & echo %OS%')).content.split("\n") == [
        'héllo ✓"a b" ',
        "Windows_NT",
    ]
    assert "with space.txt" in (await cmd("dir /b")).content
    failed = await cmd("exit 7")
    assert failed.is_error and "[exit code 7]" in failed.content
    with pytest.raises(ToolInputError, match="one line"):
        await tool.preview(ShellArgs(command="echo a\necho b", program="cmd"))


async def test_the_question_names_the_shell_and_missing_ones_are_explained(tmp_path: Path) -> None:
    tools = builtin_tools(tmp_path)
    check = await tools.check("shell", {"command": "ls"})
    assert check.always_ask and check.preview.body == "ls"
    assert check.preview.title == f"Run a command with {shell_label(find_shell())}"
    other = await tools.check("shell", {"command": "ls", "program": next(iter(find_programs()))})
    assert other.session_key != check.session_key  # "always" for one shell is not for another
    missing = "zsh" if WINDOWS else "cmd"
    with pytest.raises(ToolInputError, match=f"{missing} is not on this computer. There is: "):
        await tools.check("shell", {"command": "ls", "program": missing})
    assert not (await tools.check("write_file", {"path": "a", "content": "b"})).always_ask


def test_the_model_learns_the_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    known = {"win32": "Windows 1", "darwin": "macOS ", "linux": "Linux"}
    assert known[sys.platform] in describe_system()
    description = Shell(Workspace(tmp_path)).description
    assert shell_label(find_shell()) in description and ("cmd" in description) == WINDOWS
    assert shell_label("C:/x/pwsh.exe") == "PowerShell 7" and shell_label("/bin/zsh") == "zsh"
    if not WINDOWS:
        release = {"PRETTY_NAME": "Kali GNU/Linux Rolling"}
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(platform, "freedesktop_os_release", lambda: release)
        monkeypatch.setattr(platform, "release", lambda: "6.6-microsoft-standard-WSL2")
        assert describe_system().startswith("Kali GNU/Linux Rolling, inside Windows (WSL), ")


async def test_shell_hides_api_keys(shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DALAL_TEST_KEY", "hidden-value")
    monkeypatch.setenv("DALAL_OTHER", "visible-value")
    listing = await sh(shell, "Get-ChildItem env: | Out-String -Width 300" if WINDOWS else "env")
    assert "visible-value" in listing.content
    assert "hidden-value" not in listing.content


async def _stopped_growing(file: Path) -> bool:
    before = file.stat().st_size
    await asyncio.sleep(0.6)
    return file.stat().st_size == before


GRANDCHILD = """
import subprocess, sys, time
code = "import time\\nwhile True:\\n open('beat','a').write('x'); time.sleep(.05)"
subprocess.Popen([sys.executable, '-c', code])
time.sleep(60)
"""


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_whole_process_tree_is_killed(tmp_path: Path, how: str) -> None:
    beat = tmp_path / "beat"
    task = asyncio.create_task(
        run_process(
            [sys.executable, "-c", GRANDCHILD],
            cwd=tmp_path,
            timeout=3 if how == "timeout" else 60,
            output_limit=1000,
        )
    )
    async with asyncio.timeout(15):
        while not beat.exists():
            await asyncio.sleep(0.05)
        if how == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task).exit_code is None
    assert await _stopped_growing(beat)


async def test_background_child_does_not_hang_the_call(tmp_path: Path) -> None:
    code = (
        "import subprocess,sys;print('hi',flush=True);"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(6)'])"
    )
    start = time.monotonic()
    result = await run_process(
        [sys.executable, "-c", code], cwd=tmp_path, timeout=30, output_limit=100
    )
    assert result.output.strip() == "hi"
    assert time.monotonic() - start < 5


async def test_search(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("x = 1\nNeedle = 2\n")
    (tmp_path / "b.txt").write_text("needle\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/c.js").write_text("needle")
    (tmp_path / "bin").write_bytes(b"\0needle")
    tools = builtin_tools(tmp_path)

    async def find(**args: object) -> list[str]:
        result = await tools.call("search", args)
        assert not result.is_error, result.content
        return result.content.splitlines()

    assert await find(pattern="needle") == ["b.txt:1: needle"]
    assert await find(pattern="needle", ignore_case=True) == [
        "b.txt:1: needle",
        "src/a.py:2: Needle = 2",
    ]
    assert await find(pattern="needle", ignore_case=True, glob="*.py") == ["src/a.py:2: Needle = 2"]
    assert await find(pattern="nothing-here") == ["No matches."]
    with pytest.raises(ToolInputError, match="invalid pattern"):
        await tools.call("search", {"pattern": "("})


async def test_search_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "many").write_text("hit\n" * 300)
    (tmp_path / "slow").write_text("a" * 40 + "!\n")
    tools = builtin_tools(tmp_path)
    many = await tools.call("search", {"pattern": "hit"})
    assert len(many.content.splitlines()) == 201
    monkeypatch.setattr(search, "TIMEOUT", 1.0)
    slow = await tools.call("search", {"pattern": "(a+)+$", "path": "slow"})
    assert slow.is_error and "timed out" in slow.content
