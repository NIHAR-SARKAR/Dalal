"""Adding, switching and removing MCP servers, in `dalal configure` and in a chat."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from dalal.cli.commands.setup import Chat, Setup
from dalal.cli.prompts import Cancelled, Choice, confirm, split_words
from dalal.mcp.manager import McpManager, ServerStatus, on_demand
from dalal.storage.config import ConfigError, ServerConfig, merge, read_config, save_user_config
from dalal.storage.secrets import Redactor

_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TOOLS_SHOWN = 12


async def add_server(setup: Setup) -> None:
    ask = setup.prompts
    raw = read_config(setup.config_path).get("extensions") or {}
    remote = await ask.select(
        "Kind of MCP server",
        [
            Choice(False, "A command on this computer", "such as npx, uvx, docker or python"),
            Choice(True, "A remote address", "Streamable HTTP, such as https://example.com/mcp"),
        ],
    )

    taken = {*raw, *setup.project_servers}

    def name_problem(name: str) -> str | None:
        if name in taken:
            return f"{name} already exists."
        try:
            merge({"extensions": {name: {"type": "http", "url": "https://x"}}})
        except ConfigError:
            return "Use up to 31 letters, digits, dashes and single underscores."
        return None

    name = await ask.text("Name", help="Its tools will be called name__tool.", check=name_problem)
    while True:
        server = await (_remote_server(setup) if remote else _local_server(setup))
        timeout = await ask.text(
            "Timeout in seconds",
            help="For starting it, and for each call.",
            default="60",
            check=_timeout_problem,
        )
        server["timeout"] = float(timeout)
        server["trusted"] = await confirm(
            ask,
            "Trust it to say which tools only read?",
            help="Yes lets those run without asking. All others still ask.",
            default=False,
        )
        if await _try_server(setup, name, server):
            break
        after = await ask.select(
            "What now?",
            [
                Choice("edit", "Change the settings"),
                Choice("save", "Save it anyway"),
                Choice("drop", "Forget it"),
            ],
        )
        if after == "drop":
            raise Cancelled
        if after == "save":
            break
    save_user_config(setup.config_path, {"extensions": {**raw, name: server}})
    if setup.chat is not None and await confirm(
        ask, "Use it in this chat too?", help=_history_note(setup.chat)
    ):
        await _start(
            setup, setup.chat, name, merge({"extensions": {name: server}}).extensions[name]
        )
        return
    setup.note(f"Saved. {name} starts with your next chat.", "primary", setup.glyphs.tick)


def _timeout_problem(answer: str) -> str | None:
    try:
        return None if 0 < float(answer) <= 3600 else "Enter 1 to 3600."
    except ValueError:
        return "Enter a number."


async def _local_server(setup: Setup) -> dict[str, Any]:
    def command_problem(answer: str) -> str | None:
        try:
            return None if split_words(answer) else "Enter a command."
        except ValueError:
            return "A quote is not closed."

    command = await setup.prompts.text(
        "Command",
        help="Exactly as you would type it, with its arguments.",
        placeholder="npx -y @modelcontextprotocol/server-memory",
        check=command_problem,
    )
    names = await setup.prompts.text(
        "Environment variables it needs",
        help="Names only, separated by spaces. Their values are read when it starts, not stored.",
        placeholder="none",
        check=lambda a: (
            None
            if all(_VARIABLE.fullmatch(n) for n in a.split())
            else "Names only, such as GITHUB_TOKEN."
        ),
    )
    _warn_unset(setup, names.split())
    program, *args = split_words(command)
    env = {name: f"${{{name}}}" for name in names.split()}
    return {"type": "stdio", "command": program, "args": args, "env": env}


async def _remote_server(setup: Setup) -> dict[str, Any]:
    def url_problem(answer: str) -> str | None:
        parts = urlsplit(answer)
        good = parts.scheme in {"http", "https"} and parts.hostname
        return None if good else "Enter an address that starts with http:// or https://."

    url = await setup.prompts.text(
        "Address", placeholder="http://127.0.0.1:9000/mcp", check=url_problem
    )
    header = await setup.prompts.select(
        "Does it need a key?",
        [
            Choice("", "No"),
            Choice("Authorization", "Yes, a bearer token", "sent as Authorization: Bearer ..."),
            Choice("X-API-Key", "Yes, an API key header", "sent as X-API-Key: ..."),
        ],
    )
    headers = {}
    if header:
        name = await setup.prompts.text(
            "Environment variable that holds the key",
            help="Only the name is stored, so the key stays out of your settings.",
            placeholder="DOCS_TOKEN",
            check=lambda a: None if _VARIABLE.fullmatch(a) else "A name, such as DOCS_TOKEN.",
        )
        _warn_unset(setup, [name])
        prefix = "Bearer " if header == "Authorization" else ""
        headers[header] = f"{prefix}${{{name}}}"
    return {"type": "http", "url": url, "headers": headers}


def _warn_unset(setup: Setup, names: list[str]) -> None:
    for name in names:
        if name not in setup.env:
            setup.note(f"{name} is not set in this terminal, so the test will fail.", "warning")


async def _try_server(setup: Setup, name: str, server: dict[str, Any]) -> bool:
    redact = Redactor()
    settings = merge({"extensions": {name: server}})
    manager = McpManager(Path.cwd(), setup.env, on_secret=redact.add)
    try:
        with setup.busy(f"Starting {name}"):
            (status,) = await manager.start(settings.extensions)
            tools = await manager.tools_of(name)
    finally:
        await manager.close()
    if status.error is not None:
        setup.note(f"{name}: {redact(status.error)}", "error", setup.glyphs.cross)
        return False
    names = [tool.name.partition("__")[2] for tool in tools]
    more = f" and {len(names) - _TOOLS_SHOWN} more" if len(names) > _TOOLS_SHOWN else ""
    count = f"{len(names)} tool{'' if len(names) == 1 else 's'}"
    setup.note(f"{name} works. It has {count}.", "primary", setup.glyphs.tick)
    if names:
        setup.note(", ".join(names[:_TOOLS_SHOWN]) + more)
    return True


async def toggle_servers(setup: Setup) -> None:
    raw, own = _own_servers(setup)
    if setup.chat is None:
        on = [name for name, server in own.items() if server.enabled]
    else:
        on = [s.name for s in setup.chat.mcp.statuses() if s.name in own]
    chosen = await setup.prompts.select_many(
        "MCP servers",
        [Choice(name, name, _where(raw[name])) for name in own],
        help="Which ones should run?" if setup.chat else "Which ones should start with a chat?",
        chosen=on,
    )
    await _switch(setup, {name: name in chosen for name in own}, set(on))


async def _switch(setup: Setup, wanted: Mapping[str, bool], on: set[str]) -> None:
    """Turn servers on or off, in the open chat and, if the user wants, in new ones."""
    raw, own = _own_servers(setup)
    chat = setup.chat
    always = False
    if wanted.keys() <= own.keys():  # a project's servers are not the user's to change
        always = await setup.ask_scope(_history_note(chat) if chat else "")
    if always:
        changed = {n: {**raw[n], "enabled": state} for n, state in wanted.items()}
        save_user_config(setup.config_path, {"extensions": {**raw, **changed}})
    if chat is not None:
        for name, state in wanted.items():
            if state and name not in on:
                config = chat.mcp.known.get(name) or own[name]
                await _start(setup, chat, name, config)
            elif not state and name in on:
                await chat.stop_server(name)
                setup.note(f"{name} is off.", "primary", setup.glyphs.tick)
    if always:
        setup.note("Saved for new chats.", "primary", setup.glyphs.tick)


async def remove_server(setup: Setup) -> None:
    raw = dict(read_config(setup.config_path).get("extensions") or {})
    name = await setup.prompts.select(
        "Remove which MCP server?", [Choice(n, n, _where(s)) for n, s in raw.items()]
    )
    if await confirm(setup.prompts, f"Remove {name}?", default=False):
        del raw[name]
        save_user_config(setup.config_path, {"extensions": raw or None})
        if setup.chat is not None and name not in setup.project_servers:
            await setup.chat.stop_server(name, forget=True)
        setup.note(f"Removed {name}.", "primary", setup.glyphs.tick)


def _own_servers(setup: Setup) -> tuple[dict[str, Any], dict[str, ServerConfig]]:
    """The user's servers as written and as read, without those a project defines itself."""
    raw = dict(read_config(setup.config_path).get("extensions") or {})
    own = merge({"extensions": raw}).extensions
    return raw, {n: s for n, s in own.items() if n not in setup.project_servers}


def _where(server: Mapping[str, Any]) -> str:
    if server.get("type") == "http":
        return str(server.get("url", ""))
    return " ".join(map(str, [server.get("command", ""), *(server.get("args") or [])]))


# --- in a chat ---


def _history_note(chat: Chat) -> str:
    if not chat.has_history:
        return ""
    return (
        "The conversation stays. But with other tools the next message costs a little more, "
        "and the model loses its private notes so far."
    )


async def _start(setup: Setup, chat: Chat, name: str, config: ServerConfig) -> None:
    with setup.busy(f"Starting {name}"):
        status = await chat.start_server(name, config)
    if status.error is None:
        setup.note(f"{name} is on, with {_count(status.tools)}.", "primary", setup.glyphs.tick)
    else:
        setup.note(f"{name}: {status.error}", "error", setup.glyphs.cross)


def _count(tools: int) -> str:
    return f"{tools} tool{'' if tools == 1 else 's'}"


async def manage_servers(setup: Setup) -> None:
    """`/mcp`: every server of the chat, and what can be done with it."""
    chat = setup.chat
    assert chat is not None
    while True:
        with setup.busy("Starting MCP servers"):
            await chat.mcp.wait()
        statuses = {s.name: s for s in chat.mcp.statuses()}
        names = list(dict.fromkeys([*chat.mcp.known, *statuses, *_own_servers(setup)[1]]))
        choices = [Choice(name, name, _state(statuses.get(name))) for name in names]
        choices += [Choice("+", "Add an MCP server"), Choice("", "Done")]
        try:
            name = await setup.prompts.select("MCP servers", choices)
        except Cancelled:
            return
        if not name:
            return
        with contextlib.suppress(Cancelled):
            if name == "+":
                await add_server(setup)
            else:
                await _manage(setup, chat, name, statuses.get(name))


def _state(status: ServerStatus | None) -> str:
    if status is None:
        return "off"
    if status.error is not None:
        return f"failed: {status.error.splitlines()[0]}"
    return _count(status.tools)


async def _manage(setup: Setup, chat: Chat, name: str, status: ServerStatus | None) -> None:
    actions = [Choice("on", "Turn it on")]
    now = False
    if status is not None:
        actions = [Choice("restart", "Restart it"), Choice("off", "Turn it off")]
        if status.error is None:
            now = on_demand(chat.mcp.known[name], await chat.mcp.tools_of(name))
            actions = [
                Choice("tools", "Show its tools"),
                *actions,
                Choice(
                    "details",
                    "Send tool details every time" if now else "Send tool details on demand",
                    "costs more tokens; for models that do not find them"
                    if now
                    else "costs fewer tokens; the model looks them up",
                ),
            ]
        else:
            setup.note(f"{name}: {status.error}", "error", setup.glyphs.cross)
    action = await setup.prompts.select(name, [*actions, Choice("", "Back")])
    if action == "tools":
        for tool in await chat.mcp.tools_of(name):
            first, *_ = [*tool.description.strip().splitlines(), ""]
            setup.note(f"{tool.name.partition('__')[2]}  {first}")
    elif action == "details":
        await _set_details(setup, chat, name, "always" if now else "on_demand")
    elif action == "restart":
        await _start(setup, chat, name, chat.mcp.known[name])
    elif action:
        await _switch(setup, {name: action == "on"}, {name} if status else set())


async def _set_details(
    setup: Setup, chat: Chat, name: str, when: Literal["always", "on_demand"]
) -> None:
    raw, own = _own_servers(setup)
    if name in own and await setup.ask_scope(_history_note(chat)):
        changed = {**raw[name], "tool_details": when}
        save_user_config(setup.config_path, {"extensions": {**raw, name: changed}})
    chat.mcp.set_details(name, when)
    how = "with every message" if when == "always" else "when it needs them"
    setup.note(f"The model gets the details of {name}'s tools {how}.", "primary", setup.glyphs.tick)
