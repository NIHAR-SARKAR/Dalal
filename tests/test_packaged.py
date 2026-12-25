"""Behaviour that only applies inside the PyInstaller program."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dalal.cli.commands import connectors
from dalal.connect.config import NAMES
from dalal.connect.models import ConnectError
from dalal.connect.registry import is_installed
from dalal.scheduler.runner import command
from dalal.storage import config as cfg
from dalal.tools.search import WORKER_FLAG, worker_argv
from dalal.tools.shell import clean_env


def test_packaged_program_cleans_the_environment_of_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/mine")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle")
    assert clean_env()["LD_LIBRARY_PATH"] == "/bundle"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    env = clean_env()
    assert env["LD_LIBRARY_PATH"] == "/mine"
    assert "DYLD_LIBRARY_PATH" not in env and "LD_LIBRARY_PATH_ORIG" not in env


def test_packaged_program_is_its_own_search_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    assert WORKER_FLAG not in worker_argv()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker_argv() == [sys.executable, WORKER_FLAG]


def test_hidden_processes_start_the_program_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Ended:
        def poll(self) -> int:
            return 1

    def launch(argv: list[str], folder: Path) -> Ended:
        started.append(argv)
        return Ended()

    monkeypatch.setattr(connectors, "launch", launch)
    monkeypatch.setattr(cfg, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(ConnectError):
        connectors.start_hidden("irc")
    assert started == [[sys.executable, "connect", "start", "--quiet", "--only", "irc"]]
    assert command("x") == [sys.executable, "scheduler", "exec", "x"]
    assert all(is_installed(name) for name in NAMES)  # the program brings them


def test_the_program_brings_every_chat_app() -> None:
    script = Path(__file__).parents[1] / "scripts" / "build_binary.py"
    assert f"CHAT_APPS = {NAMES}".replace("'", '"') in script.read_text(encoding="utf-8")
