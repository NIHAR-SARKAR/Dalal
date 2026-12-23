"""MCP against real server processes."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import mcp_types as types
import pytest

from dalal.core.ports import Risk, ToolResult, ToolSource
from dalal.mcp.adapter import McpTools, convert_result, tool_name
from dalal.mcp.manager import McpManager, ServerError, config_secrets, expand
from dalal.storage.config import HttpServer, ServerConfig, StdioServer

SERVER = str(Path(__file__).with_name("mcp_server.py"))


def stdio(*code: str, **options: Any) -> StdioServer:
    args = list(code) or [SERVER, "stdio"]
    return StdioServer(type="stdio", command=sys.executable, args=args, **options)


@asynccontextmanager
async def running(folder: Path, **servers: ServerConfig) -> AsyncIterator[McpManager]:
    manager = McpManager(folder, {**os.environ, "MY_TOKEN": "token-value"})
    try:
        await manager.start(servers)
        yield manager
    finally:
        await manager.close()


async def use(source: ToolSource, name: str, /, **args: Any) -> ToolResult:
    await source.check(name, args)
    return await source.call(name, args)


async def test_stdio_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = stdio(env={"GIVEN": "${MY_TOKEN}"}, trusted=True)
    monkeypatch.setenv("DALAL_HIDDEN", "x")
    async with running(tmp_path, one=config, two=stdio(), off=stdio(enabled=False)) as manager:
        assert [(s.name, s.tools, s.error) for s in manager.statuses()] == [
            ("one", 5, None),
            ("two", 5, None),
        ]
        one, two = manager.sources()
        risks = {t.name: t.risk for t in await one.list_tools()}
        assert risks["one__add"] is Risk.READ and risks["one__env"] is Risk.EXECUTE
        assert {t.risk for t in await two.list_tools()} == {Risk.EXECUTE}

        assert (await use(one, "one__add", a=2, b=3)).content == "5"
        assert (await use(one, "one__env", name="GIVEN")).content == "token-value"
        assert (await use(one, "one__env", name="DALAL_HIDDEN")).content == "(unset)"
        bad = await use(one, "one__add", a="x")
        assert bad.is_error
        failed = await use(one, "one__fail")
        assert failed.is_error and not (await use(one, "one__add", a=1, b=1)).is_error


async def test_a_call_can_be_cancelled_and_a_dead_server_reports_it(tmp_path: Path) -> None:
    async with running(tmp_path, s=stdio()) as manager:
        (source,) = manager.sources()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                await use(source, "s__slow")
        assert (await use(source, "s__add", a=1, b=1)).content == "2"
        for _ in range(2):
            assert (await use(source, "s__die")).is_error


async def test_call_timeout(tmp_path: Path) -> None:
    async with running(tmp_path, s=stdio(timeout=6)) as manager:
        (source,) = manager.sources()
        result = await use(source, "s__slow")
        assert result.is_error and "Timed out" in result.content


async def test_failures_only_warn(tmp_path: Path) -> None:
    began = time.monotonic()
    async with running(
        tmp_path,
        crash=stdio("-c", "import sys; sys.exit('no licence')"),
        hang=stdio("-c", "import time; time.sleep(60)", timeout=2),
        missing=StdioServer(type="stdio", command="no-such-command-here"),
        novar=stdio(env={"A": "${NOT_SET_ANYWHERE}"}),
        refused=HttpServer(type="http", url="http://127.0.0.1:9/mcp", timeout=20),
        works=stdio(),
    ) as manager:
        errors = {s.name: s.error or "" for s in manager.statuses()}
        assert "no licence" in errors["crash"]
        assert "2 seconds" in errors["hang"]
        assert "not found" in errors["missing"]
        assert "NOT_SET_ANYWHERE" in errors["novar"]
        assert errors["refused"]
        assert errors["works"] == ""
        assert len(manager.sources()) == 1
    assert time.monotonic() - began < 30


@pytest.fixture
def http_url() -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, SERVER, str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        for _ in range(200):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.kill()
        process.wait()


async def test_http_server(tmp_path: Path, http_url: str) -> None:
    config = HttpServer(type="http", url=http_url, headers={"Authorization": "Bearer ${MY_TOKEN}"})
    async with running(tmp_path, web=config) as manager:
        assert manager.statuses()[0].error is None
        (source,) = manager.sources()
        assert (await use(source, "web__add", a=2, b=2)).content == "4"
        assert (await use(source, "web__die")).is_error
        assert (await use(source, "web__add", a=2, b=2)).is_error


def test_expand_and_secrets() -> None:
    assert expand("a ${X} $X ${X}", {"X": "1"}) == "a 1 $X 1"
    with pytest.raises(ServerError, match="NOPE"):
        expand("${NOPE}", {})
    http = HttpServer(type="http", url="https://x", headers={"Authorization": "Bearer abc"})
    assert config_secrets(http) == ["abc"]
    assert config_secrets(stdio(env={"API_KEY": "k", "HOME": "/h"})) == ["k"]


def test_tool_names() -> None:
    assert tool_name("s", "read-it") == "s__read-it"
    odd, other = tool_name("s", "a.b"), tool_name("s", "a/b")
    assert odd != other and odd.startswith("s__a_b_")
    assert len(tool_name("s", "x" * 200)) == 64


async def test_adapter_details() -> None:
    async def call(name: str, args: dict[str, Any]) -> types.CallToolResult:
        return types.CallToolResult(content=[types.TextContent(text=name)])

    tool = types.Tool(name="a.b", input_schema={"type": "object"})
    tools = McpTools("s", [tool, tool], call, trusted=True)
    (spec,) = await tools.list_tools()
    assert spec.risk is Risk.EXECUTE  # trusted, but the tool makes no claim
    assert (await tools.call(spec.name, {})).content == "a.b"
    check = await tools.check(spec.name, {"q": "é"})
    assert check.preview.title == "s: a.b" and "é" in check.preview.body


def test_results() -> None:
    image = types.ImageContent(data="aGk=", mime_type="image/png")
    text = types.TextContent(text="t")
    mixed = types.CallToolResult(content=[text, image], is_error=True)
    assert convert_result(mixed) == ToolResult("t\n[image not shown: image/png]", is_error=True)
    structured = types.CallToolResult(content=[], structured_content={"a": 1})
    assert convert_result(structured).content == '{"a": 1}'
    long = types.CallToolResult(content=[types.TextContent(text="x" * 60_000)])
    assert len(convert_result(long).content) < 50_100


async def test_servers_can_start_in_the_background(tmp_path: Path) -> None:
    manager = McpManager(tmp_path, {})
    missing = StdioServer(type="stdio", command="no-such-program-here")
    good = StdioServer(type="stdio", command=sys.executable, args=[SERVER, "stdio"])
    manager.begin({"calc": good, "gone": missing})
    try:
        assert manager.starting == 2
        tools = manager.tools()
        waiting = asyncio.create_task(tools.list_tools())
        await asyncio.sleep(0)
        waiting.cancel()  # giving up on the wait does not stop the servers
        assert "calc__add" in [t.name for t in await tools.list_tools()]
        assert manager.starting == 0
        assert (await tools.check("calc__add", {"a": 1, "b": 2})).risk is Risk.EXECUTE
        assert (await tools.call("calc__add", {"a": 1, "b": 2})).content == "3"
        assert [s.name for s in manager.statuses() if s.error] == ["gone"]
    finally:
        await manager.close()


async def test_closing_while_servers_start(tmp_path: Path) -> None:
    manager = McpManager(tmp_path, {})
    manager.begin({"calc": StdioServer(type="stdio", command=sys.executable, args=["-c", SLEEP])})
    await asyncio.sleep(0.2)
    await asyncio.wait_for(manager.close(), 8)
    assert manager.starting == 0


SLEEP = "import time; time.sleep(60)"
