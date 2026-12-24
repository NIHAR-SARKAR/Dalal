"""`dalal doctor` and `/doctor`: check the setup step by step, and say how to fix what is wrong."""

from __future__ import annotations

import asyncio
import difflib
import json
import os
import shutil
import ssl
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from rich.text import Text

from dalal import __version__
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.configure import try_model
from dalal.cli.commands.keyring import open_system_keyring
from dalal.cli.commands.services import service_name
from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, confirm
from dalal.cli.render import safe_text, short_number
from dalal.core.ports import ProviderError
from dalal.mcp.manager import McpManager, ServerStatus
from dalal.providers import ModelProvider
from dalal.storage.config import ServerConfig, Settings, StdioServer, read_security
from dalal.storage.secrets import (
    Redactor,
    SecretStoreError,
    find_api_key,
    key_account,
    key_env_name,
)
from dalal.storage.sessions import SessionError, SessionStore

_CONNECT_SECONDS = 10
_LIST_SECONDS = 30
_INSTALL = {
    "npx": "Install Node.js from https://nodejs.org, then open a new terminal.",
    "node": "Install Node.js from https://nodejs.org, then open a new terminal.",
    "uvx": "Install uv from https://docs.astral.sh/uv, then open a new terminal.",
    "uv": "Install uv from https://docs.astral.sh/uv, then open a new terminal.",
    "docker": "Install Docker and start it.",
}


@dataclass(frozen=True)
class Check:
    name: str
    state: Literal["ok", "warn", "fail"]
    text: str
    fix: str = ""


class Doctor:
    def __init__(
        self,
        setup: Setup,
        settings: Settings,
        store: SessionStore,
        *,
        servers: Mapping[str, ServerConfig],
        ask: bool = True,
        web: BrowserTools | None = None,
    ) -> None:
        """`servers` are the ones that may be started. In a chat, its own are looked at."""
        self._setup = setup
        self._settings = settings
        self._store = store
        self._servers = servers
        self._ask = ask
        self._web = web
        self._redact = Redactor()
        self._found: list[Check] = []

    async def run(self) -> bool:
        """Whether everything that Dalal needs works."""
        self._report(installation())
        self._report(self._saved_chats())
        if await self._model():
            self._report(self._window())
        self._security()
        self._browser()
        await self._mcp()
        failed = sum(c.state == "fail" for c in self._found)
        warned = sum(c.state == "warn" for c in self._found)
        if failed or warned:
            parts = [
                f"{count} {name}{'' if count == 1 else 's'}"
                for count, name in ((failed, "problem"), (warned, "warning"))
                if count
            ]
            style = "error" if failed else "warning"
            self._setup.show(Text(f"\n  {' and '.join(parts)}.", style), style)
        else:
            self._setup.show(Text("\n  Everything works.", "primary"))
        return not failed

    def _report(self, check: Check) -> None:
        self._found.append(check)
        glyphs = self._setup.glyphs
        mark, style = {
            "ok": (glyphs.tick, "primary"),
            "warn": ("!", "warning"),
            "fail": (glyphs.cross, "error"),
        }[check.state]
        line = Text("  ")
        line.append(f"{mark} ", style)
        line.append(f"{safe_text(check.name):<14}", "muted")
        line.append(self._clean(check.text), "" if check.state == "ok" else style)
        self._setup.show(line, style)
        if check.fix:
            self._setup.console.print(Text(f"{'':18}{self._clean(check.fix)}", "muted"))

    def _clean(self, text: str) -> str:
        return safe_text(self._redact(text), strip_colours=True)

    # --- the checks ---

    def _saved_chats(self) -> Check:
        try:
            count = len(self._store.list())
        except SessionError as exc:
            return Check("saved chats", "fail", str(exc), "Check that the folder is writable.")
        return Check("saved chats", "ok", f"{count} saved")

    async def _model(self) -> bool:
        """The model, its key and its server. Stops at the first thing that is wrong."""
        settings, setup = self._settings, self._setup
        if settings.provider is None or settings.model is None:
            self._report(Check("model", "fail", "none is chosen", _configure("choose one")))
            return False
        self._report(Check("model", "ok", f"{settings.model} on {service_name(settings)}"))

        name = key_env_name(settings)
        if self._ask and not (name and setup.env.get(name, "").strip()):
            await open_system_keyring(setup, settings, create=False)
        try:
            key = find_api_key(settings, setup.env, setup.store)
        except SecretStoreError as exc:
            self._report(Check("API key", "fail", str(exc), f"Set {name or 'api_key_env'}."))
            return False
        self._redact.add(key)
        if key:
            place = "the system keyring"
            if name and setup.env.get(name, "").strip():
                place = name
            elif setup.key_file.has(key_account(settings)):
                place = f"{setup.key_file.path}, which is not encrypted"
            self._report(Check("API key", "ok", f"found in {place}"))
        elif settings.key_optional:
            self._report(Check("API key", "ok", "none, so your AWS credentials are used"))
        elif name:
            fix = f"{_configure('enter one')} Or set {name}."
            self._report(Check("API key", "fail", "missing", fix))
            return False
        else:
            self._report(Check("API key", "ok", "none, which is fine if the server needs none"))

        with setup.busy("Connecting"):
            server = await reach(settings.effective_base_url)
        self._report(server)
        if server.state == "fail":
            return False

        def client() -> ModelProvider:
            return setup.make_provider(
                settings.provider,
                model=settings.model,
                api_key=key,
                base_url=settings.effective_base_url,
                max_tokens=settings.max_tokens,
                api=settings.api,
            )

        listed = await self._listed(client(), settings.model)
        if listed is not None:
            self._report(listed)
        return await self._answers(client(), key, sure=listed is None or listed.state == "ok")

    async def _listed(self, client: ModelProvider, model: str) -> Check | None:
        """Whether the server knows the model. None if it cannot say."""
        try:
            with self._setup.busy("Asking for the models"):
                async with asyncio.timeout(_LIST_SECONDS):
                    names = [m.id for m in await client.list_models()]
        except (ProviderError, TimeoutError):
            return None  # not every server has a list, and the test message tells more
        finally:
            await client.aclose()
        if not names or model in names:
            return Check("model list", "ok", f"{model} is in it") if names else None
        close = difflib.get_close_matches(model, names, n=3, cutoff=0.5)
        hint = f"Did you mean {' or '.join(close)}? " if close else ""
        return Check(
            "model list",
            "warn",
            f"{model} is not among the {len(names)} models listed",
            f"{hint}{'/model' if self._setup.chat else 'dalal configure'} shows the list.",
        )

    async def _answers(self, client: ModelProvider, key: str | None, *, sure: bool) -> bool:
        send = self._ask
        if send:
            try:
                send = await confirm(
                    self._setup.prompts, "Send a short test message?", help="It costs a few tokens."
                )
            except Cancelled:
                send = False
        if not send:
            await client.aclose()
            text = "not tested, because no message was sent"
            self._report(Check("answer", "warn", text))
            return sure
        problem = await try_model(self._setup, client, key)
        if problem:
            self._report(Check("answer", "fail", problem, _configure("change the settings")))
            return False
        self._report(Check("answer", "ok", "the model answers and accepts tools"))
        return True

    def _window(self) -> Check:
        window = self._settings.context_window
        if window:
            return Check("context", "ok", f"{short_number(window)} tokens")
        return Check(
            "context",
            "warn",
            "size not known, so Dalal cannot make room before it is full",
            _configure("enter it"),
        )

    def _security(self) -> None:
        if read_security(self._setup.config_path).enabled:
            self._report(Check("security", "ok", "the check for attacks is on"))
        else:
            fix = "Run /security on in a chat."
            self._report(Check("security", "warn", "the check for attacks is off", fix))

    def _browser(self) -> None:
        if self._web is None or not self._web.on:
            return
        program = self._web.browser.program
        if self._web.browser.available and program is not None:
            self._report(Check("browser", "ok", f"{program.stem}, for web pages"))
            return
        missing = "no browser was found" if program is None else "one part is missing"
        self._report(
            Check(
                "browser",
                "warn",
                f"not set up: {missing}",
                "Run /browser in a chat, or dalal browser. To do without: /browser off.",
            )
        )

    async def _mcp(self) -> None:
        chat = self._setup.chat
        if chat is not None:
            with self._setup.busy("Starting MCP servers"):
                await chat.mcp.wait()
            self._servers_report(chat.mcp.statuses(), chat.mcp.known)
            return
        if not self._servers:
            return
        manager = McpManager(Path.cwd(), self._setup.env, on_secret=self._redact.add)
        try:
            with self._setup.busy("Starting MCP servers"):
                statuses = await manager.start(self._servers)
        finally:
            await manager.close()
        self._servers_report(statuses, self._servers)

    def _servers_report(
        self, statuses: Sequence[ServerStatus], configs: Mapping[str, ServerConfig]
    ) -> None:
        for status in statuses:
            name = f"MCP {status.name}"
            if status.error is None:
                count = f"{status.tools} tool{'' if status.tools == 1 else 's'}"
                self._report(Check(name, "ok", count))
            else:
                fix = server_fix(status.error, configs[status.name])
                self._report(Check(name, "fail", status.error, fix))


def _configure(purpose: str) -> str:
    return f"Run /configure in a chat, or dalal configure, to {purpose}."


def installation() -> Check:
    """Which Dalal this is. A copy made from a folder does not follow changes there."""
    text = f"{__version__}, {_kind()}"
    others = _other_programs()
    if others:
        return Check(
            "dalal",
            "warn",
            f"{text}; there is more than one on PATH",
            f"The first one is used: {', '.join(others)}",
        )
    return Check("dalal", "ok", text)


def _kind() -> str:
    if getattr(sys, "frozen", False):  # it may still hold the record of the folder it was built in
        return "packaged program"
    try:
        found = metadata.distribution("dalal-agent").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return "not installed as a package"
    source = json.loads(found) if found else {}
    if "dir_info" not in source:
        return "installed package"
    folder = url2pathname(unquote(urlsplit(source["url"]).path))
    if source["dir_info"].get("editable"):
        return f"linked to {folder}"
    return f"a copy of {folder}, which does not follow changes there"


def _other_programs() -> list[str]:
    """Every `dalal` on PATH, if there are several different ones."""
    found: dict[str, str] = {}
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        program = shutil.which("dalal", path=folder) if folder else None
        if program:
            found.setdefault(os.path.normcase(os.path.realpath(program)), program)
    return list(found.values()) if len(found) > 1 else []


async def reach(address: str) -> Check:
    """Connect to the server without a key.

    Uses the library that the model clients use, so proxies and certificates count the same.
    """
    import httpx2  # loads slowly

    parts = urlsplit(address)
    host = parts.hostname or address
    fix = "Check the address and your network."
    try:
        async with httpx2.AsyncClient(timeout=_CONNECT_SECONDS) as client:
            await client.head(f"{parts.scheme}://{parts.netloc}/")
    except (httpx2.ConnectTimeout, httpx2.PoolTimeout):
        return Check("server", "fail", f"{host} did not answer in {_CONNECT_SECONDS} seconds", fix)
    except httpx2.ProxyError as exc:
        fix = "Check HTTPS_PROXY and the proxy settings of this computer."
        return Check("server", "fail", f"the proxy refused the connection: {exc}", fix)
    except httpx2.ConnectError as exc:
        causes = list(_causes(exc))
        reason = str(exc).strip("(',)")  # some systems give a list in brackets
        if any(isinstance(c, ssl.SSLError) for c in causes):
            fix = "A company proxy or a wrong clock can cause this. Ask whoever runs your network."
            return Check("server", "fail", f"no secure connection to {host}: {reason}", fix)
        if any(isinstance(c, ConnectionRefusedError) for c in causes):
            if host in {"localhost", "127.0.0.1", "::1"}:
                fix = "Start the program that runs the model, such as Ollama or LM Studio."
            return Check("server", "fail", f"nothing is running at {parts.netloc}", fix)
        return Check("server", "fail", f"cannot reach {host}: {exc}", fix)
    except httpx2.TransportError:
        pass  # connected, and any answer or none will do
    except (httpx2.InvalidURL, httpx2.HTTPError) as exc:
        return Check("server", "fail", f"{address} cannot be used: {exc}", fix)
    return Check("server", "ok", f"{host} can be reached")


def _causes(exc: BaseException | None) -> Iterator[BaseException]:
    """An error and everything that led to it."""
    while exc is not None:
        yield exc
        if isinstance(exc, BaseExceptionGroup):
            for inner in exc.exceptions:
                yield from _causes(inner)
        exc = exc.__cause__ or exc.__context__


def server_fix(error: str, config: ServerConfig) -> str:
    """What to do about an MCP server that did not start."""
    if "the variable" in error:
        return "Set it, then start dalal from that same terminal."
    if "did not start within" in error:
        return "Try again: a first start may download it. Or give it a longer timeout."
    if not isinstance(config, StdioServer):
        return f"Check the address, and that the server is running: {config.url}"
    if "command was not found" in error:
        program = Path(config.command).stem.lower()
        return _INSTALL.get(program, f"Check that {config.command} is installed and on PATH.")
    return f"To see more, run it yourself: {' '.join([config.command, *config.args])}"
