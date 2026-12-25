"""`dalal connect`: use Dalal from chat apps."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
from collections.abc import Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any

import typer
from rich.console import Console
from rich.text import Text

from dalal.cli.commands.connectors import (
    activate,
    add_app,
    forget_app,
    open_for_app,
    probe,
    save_apps,
    saved_apps,
    start_hidden,
    stop_running,
    tell_gateway,
)
from dalal.cli.commands.keyring import open_system_keyring
from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, TerminalPrompts, confirm
from dalal.cli.render import safe_text
from dalal.cli.startup import can_animate, config_path, fail, make_console, saved_keys
from dalal.cli.theme import DARK, pick_glyphs, pick_palette
from dalal.connect.config import (
    LABELS,
    NAMES,
)
from dalal.connect.models import ConnectError
from dalal.connect.packages import install_command
from dalal.connect.registry import install_hint, is_installed
from dalal.connect.store import ConnectStore
from dalal.providers import create_provider
from dalal.storage import config as cfg
from dalal.storage.secrets import Redactor, SecretStoreError, SessionKeys

if TYPE_CHECKING:
    from dalal.connect.gateway import Gateway

connect_app = typer.Typer(
    help="Use Dalal from Telegram, Discord, WhatsApp, LINE and IRC.", no_args_is_help=True
)
_START_SECONDS = 60.0
_STOP_SECONDS = 60.0
_TEST_SECONDS = 60.0
_ERRORS = (ConnectError, cfg.ConfigError, SecretStoreError)

AppName = Annotated[str, typer.Argument(help=f"{', '.join(NAMES)}.")]


def _store() -> ConnectStore:
    from dalal.cli.connecting import connect_store

    return connect_store()


def _known(name: str) -> str:
    name = name.lower()
    if name not in NAMES:
        raise fail(f"Unknown chat app: {name}. Choose {', '.join(NAMES)}.")
    return name


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _run(work: Coroutine[Any, Any, None]) -> None:
    try:
        asyncio.run(work)
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


def _setup() -> Setup:
    console = make_console()
    theme = cfg.read_config(config_path()).get("theme") or "auto"
    palette, glyphs = pick_palette(theme, os.environ), pick_glyphs(console.encoding)
    console.push_theme(palette.rich())
    animate = can_animate(console)
    return Setup(
        console=console,
        palette=palette,
        glyphs=glyphs,
        prompts=TerminalPrompts(console, lambda: palette, glyphs, animate=animate),
        animate=animate,
        config_path=config_path(),
        env=os.environ,
        store=SessionKeys(saved_keys()),
        make_provider=create_provider,
    )


# --- running ---


@connect_app.command("start")
def start(
    background: Annotated[
        bool, typer.Option("--background", "-b", help="Go on after this terminal closes.")
    ] = False,
    only: Annotated[str, typer.Option(help="Start just this chat app.")] = "",
    quiet: Annotated[bool, typer.Option("--quiet", hidden=True)] = False,
) -> None:
    """Listen to the chat apps, and work in the current folder, until Ctrl+C."""
    only = _known(only) if only else ""
    if quiet:
        _run_quietly(only)
        return
    try:
        if _store().running() is not None:
            raise fail("Dalal Connect runs already. See `dalal connect status`.")
        from dalal.cli.connecting import only_one

        if not only_one(cfg.read_connect(config_path()), only).active():
            raise fail("No chat app is turned on. Add one with `dalal connect add NAME`.")
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    if _interactive():
        _run(_open_keyring(only))
    if background:
        try:
            apps = start_hidden(only)
        except ConnectError as exc:
            raise fail(str(exc)) from exc
        console = make_console()
        if apps:
            console.print("Running in the background.", style="primary")
            _print_apps(console, apps)
        else:
            console.print("It is still starting. See `dalal connect status`.", style="warning")
    else:
        _run(_listen(only))


async def _open_keyring(only: str) -> None:
    setup = _setup()
    await open_system_keyring(setup, setup.current(), create=False)
    settings = cfg.read_connect(config_path())
    for name in [only] if only else settings.active():
        await open_for_app(setup, name)


def _run_quietly(only: str) -> None:
    """The hidden process of `--background`. Nobody sees what it prints, so the log gets it."""
    from dalal.cli.connecting import audit_log, run_gateway

    said = io.StringIO()
    console = Console(file=said, theme=DARK.rich(), width=1000)

    async def watch(gateway: Gateway) -> None:
        for line in said.getvalue().splitlines():
            if line.strip():
                gateway.audit.add("warning", problem=line.strip())
        await gateway.run()

    try:
        asyncio.run(run_gateway(console, only=only, watch=watch))
    except KeyboardInterrupt:
        return
    except Exception as exc:
        known = isinstance(exc, _ERRORS)
        problem = str(exc) if known else f"{type(exc).__name__}: {exc}"
        audit_log(Redactor()).add("could not start", problem=problem)
        raise typer.Exit(1) from None


async def _listen(only: str) -> None:
    from dalal.cli.connecting import run_gateway

    console = make_console()
    console.print("Starting. This takes a moment.", style="muted")

    async def watch(gateway: Gateway) -> None:
        printer = asyncio.create_task(_show_states(console, gateway))
        try:
            await gateway.run()
        finally:
            printer.cancel()

    try:
        await run_gateway(console, only=only, watch=watch)
    finally:
        console.print("Stopped.", style="muted")


async def _show_states(console: Console, gateway: Gateway) -> None:
    console.print(
        Text(f"Working in {gateway.backend.folder}. Ctrl+C stops.", "muted"), soft_wrap=True
    )
    shown: dict[str, str] = {}
    while True:
        for name, state in gateway.states().items():
            if state != shown.get(name) and state != "starting":
                shown[name] = state
                _print_apps(console, {name: state})
        await asyncio.sleep(0.3)


def _print_apps(console: Console, apps: dict[str, str]) -> None:
    for name, state in apps.items():
        good = state == "connected"
        line = Text(f"  {LABELS.get(name, name):<10}", "none")
        line.append(safe_text(state), "primary" if good else "warning")
        console.print(line, soft_wrap=True)


@connect_app.command("stop")
def stop() -> None:
    """Stop listening, also in the background."""
    try:
        was = stop_running()
    except ConnectError as exc:
        raise fail(str(exc)) from exc
    if not was:
        make_console().print("Dalal Connect is not running.", style="muted")
        return
    make_console().print("Stopped.", style="primary")


@connect_app.command("restart")
def restart(
    name: Annotated[str, typer.Argument(help="Only this chat app. Default: all.")] = "",
) -> None:
    """Connect again, with the settings as they are now."""
    name = _known(name) if name else ""
    try:
        if _store().running() is None:
            raise fail("Dalal Connect is not running. Start it with `dalal connect start`.")
        _store().order(f"restart {name}".strip())
    except ConnectError as exc:
        raise fail(str(exc)) from exc
    make_console().print("Restarting. `dalal connect status` shows how it goes.", style="primary")


@connect_app.command("status")
def status() -> None:
    """Show which chat apps are set up and connected."""
    console = make_console()
    try:
        settings, running = cfg.read_connect(config_path()), _store().running()
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    if running is None:
        console.print("Not running. Start it with `dalal connect start`.", style="warning")
    else:
        console.print(
            Text(f"Running in {safe_text(str(running.state.get('folder')))}", "primary"),
            soft_wrap=True,
        )
        console.print(Text(f"Working on {running.state.get('working', 0)} messages", "muted"))
    apps = running.state.get("apps") or {} if running else {}
    for name in NAMES:
        channel = settings.channel(name)
        off = "turned on" if channel.enabled else "off"
        line = Text(f"  {LABELS[name]:<10}")
        state = apps.get(name, off)
        line.append(safe_text(state), "primary" if state == "connected" else "muted")
        if channel.enabled:
            count = len(channel.allowed_users)
            line.append(f", {count} user{'' if count == 1 else 's'} allowed", "muted")
        console.print(line, soft_wrap=True)


@connect_app.command("logs")
def logs(
    count: Annotated[int, typer.Option("--lines", "-n", min=1, max=2000)] = 30,
) -> None:
    """Show who used Dalal, what was approved, and what went wrong. Never messages."""
    from dalal.cli.connecting import audit_log

    console = make_console()
    entries = audit_log().last(count)
    if not entries:
        console.print("Nothing happened yet.", style="muted")
    for entry in entries:
        when, what = str(entry.pop("time", "")), str(entry.pop("event", ""))
        with contextlib.suppress(ValueError):
            when = f"{datetime.fromisoformat(when):%Y-%m-%d %H:%M:%S}"
        details = ", ".join(f"{k}: {v}" for k, v in entry.items())
        line = Text(f"{when}  ", "muted")
        line.append(safe_text(f"{what}  {details}".rstrip()))
        console.print(line, soft_wrap=True)


# --- who may use it ---


@connect_app.command("users")
def users(
    action: Annotated[
        str, typer.Argument(help="allow, deny, allow-group or deny-group. Default: list.")
    ] = "",
    name: Annotated[str, typer.Argument(help="The chat app.")] = "",
    id: Annotated[str, typer.Argument(help="The id, as this list shows it.")] = "",
) -> None:
    """Show who may use Dalal and who was turned away, or change it."""
    try:
        if not action:
            _list_users()
            return
        if action not in _LISTS or not name or not id:
            raise fail("Use: dalal connect users allow telegram 123456789")
        _change_users(action, _known(name), id)
    except _ERRORS as exc:
        raise fail(str(exc)) from exc


_LISTS = {
    "allow": ("allowed_users", True),
    "deny": ("allowed_users", False),
    "allow-group": ("allowed_groups", True),
    "deny-group": ("allowed_groups", False),
}


def _list_users() -> None:
    console, settings = make_console(), cfg.read_connect(config_path())
    for name in NAMES:
        channel = settings.channel(name)
        for user in channel.allowed_users:
            mode = channel.user_modes.get(user)
            console.print(f"{name}  {user}{f'  {mode}' if mode else ''}", markup=False)
        for group in channel.allowed_groups:
            console.print(f"{name}  group {group}", markup=False)
    refused = [
        r
        for r in _store().refused()
        if r.user not in settings.channel(r.channel).allowed_users
        or (r.chat and not settings.channel(r.channel).allows_group(r.chat))
    ]
    if refused:
        console.print("\nTurned away. Names can be faked, so ask the person:", style="warning")
    for who in refused:
        known = who.user in settings.channel(who.channel).allowed_users
        args = (
            f"allow-group {who.channel} {who.chat}" if known else f"allow {who.channel} {who.user}"
        )
        line = Text(f"  {safe_text(who.name) or 'no name'}  ")
        line.append(f"dalal connect users {safe_text(args)}", "muted")
        console.print(line, soft_wrap=True)


def _change_users(action: str, name: str, id: str) -> None:
    key, add = _LISTS[action]
    channel = cfg.read_connect(config_path()).channel(name)
    if key == "allowed_groups" and name == "irc":
        raise fail("On IRC, Dalal answers in the channels it joins. Change them with `add irc`.")
    if key == "allowed_users":
        try:
            id = channel.clean_id(id)
        except ValueError as exc:
            raise fail(str(exc)) from exc
    ids: list[str] = list(getattr(channel, key))
    if not add and id not in ids:
        raise fail(f"{id} is not on the list.")
    save_apps(config_path(), {name: {key: [*(i for i in ids if i != id), *([id] if add else [])]}})
    if add and key == "allowed_users":
        _store().forget_refused(name, id)
    tell_gateway("reload")
    make_console().print(f"{'Added' if add else 'Removed'} {id}.", style="primary", markup=False)


# --- setting up ---


@connect_app.command("use")
def use(name: AppName) -> None:
    """Make a chat app the active one. Only one is active at a time."""
    name = _known(name)
    try:
        if name not in saved_apps(config_path()):
            raise fail(f"{LABELS[name]} is not set up. Run `dalal connect add {name}`.")
        activate(config_path(), name)
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    make_console().print(f"{LABELS[name]} is the active one now.", style="primary")


@connect_app.command("add")
def add(name: AppName) -> None:
    """Set up a chat app, or change it. Asks for everything it needs."""
    name = _known(name)
    if not is_installed(name) and install_command(name) is None:
        raise fail(install_hint(name))
    if not _interactive():
        raise fail(
            "This asks questions, so it needs a terminal. docs/connect/configuration.md shows the "
            "settings and the variables for the tokens."
        )
    _run(add_app(_setup(), name))


@connect_app.command("test")
def test(name: AppName) -> None:
    """Check the token of a chat app. Sends no message."""
    name = _known(name)

    async def work() -> None:
        who = await probe(name, config_path())
        make_console().print(f"{LABELS[name]} works: {who}", style="primary", markup=False)

    _run(work())


@connect_app.command("remove")
def remove(
    name: AppName,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Forget the settings and tokens of a chat app."""
    name = _known(name)
    if not yes:
        if not _interactive():
            raise fail("Add --yes to do this without a question.")
        _run(_sure(name))
    try:
        forget_app(config_path(), saved_keys(), name)
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    make_console().print(f"Removed {LABELS[name]}. Its saved chats stay.", style="primary")


async def _sure(name: str) -> None:
    question = f"Forget the settings, users and tokens of {LABELS[name]}?"
    if not await confirm(_setup().prompts, question, default=False):
        raise Cancelled
