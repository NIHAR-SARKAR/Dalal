"""Runs child processes with a timeout, an output cap and whole-tree termination."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_DRAIN_SECONDS = 1.0


class CappedOutput:
    """Keeps the start and end of a stream and counts what was dropped between them."""

    def __init__(self, limit: int) -> None:
        self._head_limit = limit // 2
        self._tail_limit = limit - self._head_limit
        self._head = ""
        self._tail = ""
        self._dropped = 0

    def add(self, text: str) -> None:
        room = self._head_limit - len(self._head)
        if room > 0:
            self._head += text[:room]
            text = text[room:]
        self._tail += text
        extra = len(self._tail) - self._tail_limit
        if extra > 0:
            self._tail = self._tail[extra:]
            self._dropped += extra

    def text(self) -> str:
        if self._dropped:
            return f"{self._head}\n[... {self._dropped} characters omitted ...]\n{self._tail}"
        return self._head + self._tail


@dataclass(frozen=True)
class ProcessResult:
    output: str
    exit_code: int | None
    """None when the process was stopped at the timeout."""


async def run_process(
    argv: Sequence[str] | str,
    *,
    cwd: Path,
    timeout: float,  # noqa: ASYNC109 - expiry returns a result instead of raising
    output_limit: int,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
) -> ProcessResult:
    """Run `argv`, returning combined stdout and stderr. A single text is a line for cmd.

    The process and its children are killed on timeout and on cancellation.
    """
    line = isinstance(argv, str)
    start: Callable[..., Awaitable[asyncio.subprocess.Process]] = (
        asyncio.create_subprocess_shell if line else asyncio.create_subprocess_exec
    )
    process = await start(
        *([argv] if line else argv),
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=os.name != "nt",
        creationflags=_creation_flags(),
    )
    output = CappedOutput(output_limit)
    assert process.stdout is not None
    reader = asyncio.create_task(_drain(process.stdout, output))
    try:
        async with asyncio.timeout(timeout):
            if stdin is not None:
                assert process.stdin is not None
                with contextlib.suppress(ConnectionError):
                    process.stdin.write(stdin)
                    await process.stdin.drain()
                process.stdin.close()
            exit_code: int | None = await _wait_for_exit(process)
    except TimeoutError:
        exit_code = None
    finally:
        if process.returncode is None:
            await asyncio.shield(_kill_tree(process))
        # A background child may still hold the pipe open, so do not wait for ever.
        await asyncio.wait({reader}, timeout=_DRAIN_SECONDS)
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        # There is no public way to release a pipe that a background child keeps open.
        process._transport.close()  # type: ignore[attr-defined]
    return ProcessResult(output.text(), exit_code)


async def _wait_for_exit(process: asyncio.subprocess.Process) -> int:
    """Wait for the process itself.

    `Process.wait` also waits for the pipes to close, which a background child can delay
    for as long as it runs.
    """
    delay = 0.005
    while (code := process.returncode) is None:
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, 0.05)
    return code


async def _drain(stream: asyncio.StreamReader, output: CappedOutput) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := await stream.read(65536):
        output.add(decoder.decode(chunk))
    output.add(decoder.decode(b"", final=True))


def _creation_flags() -> int:
    if sys.platform == "win32":
        # A separate group keeps Ctrl+C in our console from reaching the child.
        return subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    return 0


async def _kill_tree(process: asyncio.subprocess.Process) -> None:
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        with contextlib.suppress(OSError):
            killer = await asyncio.create_subprocess_exec(
                str(Path(root) / "System32" / "taskkill.exe"),
                *("/F", "/T", "/PID", str(process.pid)),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=_creation_flags(),
            )
            await killer.wait()
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await _wait_for_exit(process)
