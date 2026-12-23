"""`dalal doctor` and `/doctor`. Connections stay on this computer."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx2
import pytest

from dalal.cli.commands import doctor as module
from dalal.cli.commands.doctor import Doctor, installation, reach, server_fix
from dalal.core.ports import ModelInfo
from dalal.mcp.manager import McpManager
from dalal.storage.config import HttpServer, StdioServer, merge
from dalal.storage.sessions import SessionStore
from tests.test_cli_app import dalal, home, model  # noqa: F401  (fixtures)
from tests.test_cli_repl import Rig as ChatRig
from tests.test_configure import Rig
from tests.test_storage import MemoryStore

SERVER = str(Path(__file__).with_name("mcp_server.py"))


@pytest.fixture(autouse=True)
def direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "*")


async def examine(rig: Rig, tmp_path: Path, *, ask: bool = True, **settings: Any) -> bool:
    checked = merge(settings)
    store = SessionStore(tmp_path / "s.db")
    servers = checked.extensions
    return await Doctor(rig.setup, checked, store, servers=servers, ask=ask).run()


async def listening() -> tuple[asyncio.Server, str]:
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    return server, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"


async def test_all_is_well(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_other_programs", list)  # `uv run` adds one
    server, address = await listening()
    rig = Rig(tmp_path, "Yes", models=[ModelInfo("m")], env=dict(os.environ))
    stdio = {"type": "stdio", "command": sys.executable, "args": [SERVER, "stdio"]}
    async with server:
        assert await examine(
            rig,
            tmp_path,
            provider="openai_compat",
            base_url=address,
            model="m",
            context_window=128_000,
            extensions={"calc": stdio},
        )
    text = rig.text
    assert "Everything works." in text and "128k tokens" in text and "MCP calc" in text
    assert "the model answers and accepts tools" in text and rig.tested == ["m"]


async def test_each_problem_says_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_other_programs", list)  # `uv run` adds one
    server, address = await listening()
    where: dict[str, Any] = {"provider": "openai_compat", "base_url": address}
    models = [ModelInfo("mistral-large"), ModelInfo("other")]

    async def text_of(*answers: str, ask: bool = True, works: bool, **settings: Any) -> str:
        failure = "no tools here: the-secret-key" if "Yes" in answers else ""
        store = MemoryStore(**{f"openai_compat@{address[:-3]}": "the-secret-key"})
        rig = Rig(tmp_path, *answers, models=models, store=store, failure=failure)
        assert await examine(rig, tmp_path, ask=ask, **settings) is works
        assert "the-secret-key" not in rig.text
        return rig.text

    async with server:
        assert "none is chosen" in await text_of(works=False)
        text = await text_of("Yes", works=False, model="mistral-larg", **where)
        assert "Did you mean mistral-large?" in text and "[redacted]" in text
        assert "found in the system keyring" in text and "1 problem and 1 warning" in text
        text = await text_of(ask=False, works=True, model="other", **where)
        assert "no message was sent" in text and "size not known" in text
    text = await text_of(works=False, model="other", **where)  # the server is gone now
    assert "nothing is running at" in text and "Ollama" in text
    text = await text_of(works=False, provider="anthropic", model="m")
    assert "missing" in text and "ANTHROPIC_API_KEY" in text


async def test_reach() -> None:
    server, address = await listening()
    async with server:
        assert (await reach(address)).state == "ok"
        # Not a secure server, so this never becomes a secure connection.
        assert (await reach(address.replace("http:", "https:"))).state == "fail"
    assert "nothing is running" in (await reach(address)).text


@pytest.mark.parametrize(
    ("cause", "words"),
    [
        (ssl.SSLError("bad certificate"), "no secure connection"),
        (ExceptionGroup("all", [ConnectionRefusedError()]), "nothing is running"),
        (OSError("no such name"), "cannot reach far.example"),
    ],
)
async def test_reach_explains(
    cause: Exception, words: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: Any, **__: Any) -> None:
        raise httpx2.ConnectError("it broke") from cause

    monkeypatch.setattr(httpx2.AsyncClient, "head", fail)
    check = await reach("https://far.example/v1")
    assert check.state == "fail" and words in check.text and check.fix


def test_server_advice() -> None:
    npx = StdioServer(type="stdio", command="npx", args=["-y", "thing"])
    odd = StdioServer(type="stdio", command="odd")
    web = HttpServer(type="http", url="http://localhost:1/mcp")
    assert "Node.js" in server_fix("the command was not found", npx)
    assert "odd is installed" in server_fix("the command was not found", odd)
    assert "Set it" in server_fix("the variable X is not set", web)
    assert "longer timeout" in server_fix("did not start within 5 seconds", npx)
    assert "npx -y thing" in server_fix("it crashed", npx)
    assert "http://localhost:1/mcp" in server_fix("ConnectError", web)


def test_which_dalal_this_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Found:
        def __init__(self, source: dict[str, Any] | None) -> None:
            self.source = source

        def read_text(self, _: str) -> str | None:
            return json.dumps(self.source) if self.source else None

    monkeypatch.setenv("PATH", "")
    url = tmp_path.as_uri()
    for source, words in (
        ({"url": url, "dir_info": {"editable": True}}, f"linked to {tmp_path}"),
        ({"url": url, "dir_info": {}}, "a copy of"),
        (None, "installed package"),
    ):
        monkeypatch.setattr(metadata, "distribution", lambda _, s=source: Found(s))
        assert words in installation().text and installation().state == "ok"

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert "packaged program" in installation().text

    for folder in ("one", "two"):
        program = tmp_path / folder / ("dalal.exe" if os.name == "nt" else "dalal")
        program.parent.mkdir()
        program.write_bytes(b"")
        program.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join(str(tmp_path / f) for f in ("one", "two", "one")))
    assert installation().state == "warn" and "one" in installation().fix


async def test_doctor_in_a_chat(tmp_path: Path) -> None:
    broken = {"type": "stdio", "command": "no-such-program-here"}
    manager = McpManager(tmp_path, dict(os.environ))
    await manager.start(merge({"extensions": {"x": broken}}).extensions)
    rig = ChatRig(folder=tmp_path, mcp=manager, store=SessionStore(tmp_path / "s.db"))
    text = await rig.send("/doctor")
    assert "MCP x" in text and "no-such-program-here is installed" in text
    assert "2 problems" in text  # and the key is missing


def test_the_command(home: Path) -> None:  # noqa: F811
    from dalal.cli import startup
    from dalal.storage import config as cfg

    address = "http://127.0.0.1:9/v1"
    cfg.save_user_config(
        startup.config_path(), {"provider": "openai_compat", "base_url": address, "model": "m"}
    )
    result = dalal("doctor")
    assert result.exit_code == 1 and "127.0.0.1" in result.output
