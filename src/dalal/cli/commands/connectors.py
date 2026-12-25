"""The steps for chat apps, for `dalal connect` and for the tab Connectors of `/configure`.

Several can be set up. One is active, and that is the one Dalal listens to.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dalal.cli.commands.keyring import keep_secret, open_keyring_for
from dalal.cli.commands.setup import Setup
from dalal.cli.panel import OFF, Group, Row, Tab
from dalal.cli.prompts import Cancelled, Choice, confirm
from dalal.cli.render import safe_text
from dalal.connect.config import (
    LABELS,
    NAMES,
    ChannelSettings,
    ConnectSettings,
    DiscordSettings,
    IrcSettings,
    WhatsAppSettings,
)
from dalal.connect.models import ConnectError, SetupError
from dalal.connect.packages import PACKAGES, install, install_command
from dalal.connect.registry import WEBHOOKS, adapter_class, install_hint, is_installed
from dalal.connect.store import ConnectStore, GatewayState, Refused
from dalal.core.permissions import MODE_HELP, Mode
from dalal.scheduler.runner import launch
from dalal.storage import config as cfg
from dalal.storage.secrets import Redactor, SecretStore, SecretStoreError

ACTIVE = "connector"
"""The key of the row that says which one is active."""
_APP = "connector:"
_START_SECONDS = 60.0
_STOP_SECONDS = 60.0
_TEST_SECONDS = 60.0
_SEVERAL = "several"
_USUAL = "usual"
_SHARES = {
    "user_chat": "each person has their own chat in each place",
    "user": "each person has one chat, wherever they write",
    "thread": "everybody in a thread shares one",
    "chat": "everybody in a group shares one",
}

Step = Callable[[Setup], Awaitable[object]]
AppStep = Callable[[Setup, str], Awaitable[object]]


# --- what is saved ---


def saved_apps(path: Path) -> list[str]:
    """The apps that are set up, active or not."""
    saved = (cfg.read_config(path).get("connect") or {}).get("channels") or {}
    return [name for name in NAMES if name in saved]


def save_apps(path: Path, changes: Mapping[str, dict[str, Any] | None]) -> None:
    """Change the settings of some apps, and keep all others. None removes an app."""
    saved = dict(cfg.read_config(path).get("connect") or {})
    channels = dict(saved.get("channels") or {})
    for name, change in changes.items():
        if change is None:
            channels.pop(name, None)
        else:
            channels[name] = {**(channels.get(name) or {}), **change}
    cfg.save_user_config(path, {"connect": {**saved, "channels": channels}})


def activate(path: Path, name: str) -> None:
    """Make this app the only active one. Empty: none. A running gateway follows at once."""
    save_apps(path, {app: {"enabled": app == name} for app in saved_apps(path)})
    tell_gateway("reload" if name else "stop")


def forget_app(path: Path, store: SecretStore, name: str) -> None:
    """Remove the settings and tokens of an app."""
    from dalal.cli.connecting import secret_account

    settings = cfg.read_connect(path)
    was_active = settings.channel(name).enabled
    for wanted in settings.channel(name).credentials():
        store.forget(secret_account(name, wanted.name))
    save_apps(path, {name: None})
    if was_active:
        tell_gateway("reload" if cfg.read_connect(path).active() else "stop")


# --- the gateway ---


def _store() -> ConnectStore:
    from dalal.cli.connecting import connect_store

    return connect_store()


def running() -> GatewayState | None:
    """The gateway that runs now. Looks without making its file."""
    if not (cfg.user_data_dir() / "connect.db").exists():
        return None
    return _store().running()


def tell_gateway(order: str) -> None:
    if running() is not None:
        _store().order(order)


def start_hidden(only: str = "") -> dict[str, str]:
    """Start in the background, in this folder. Returns the states, or nothing if it takes long."""
    from dalal.cli.connecting import audit_log

    store = _store()
    argv = [sys.executable, "-P", "-m", "dalal", "connect", "start", "--quiet"]
    process = launch([*argv, *(["--only", only] if only else [])], Path.cwd())
    until = time.monotonic() + _START_SECONDS
    while time.monotonic() < until:
        if process.poll() is not None:
            last = audit_log().last(1)
            raise ConnectError(str(last[0].get("problem", "")) if last else "It could not start.")
        found = store.running()
        apps = dict(found.state.get("apps") or {}) if found is not None else {}
        if apps and "starting" not in apps.values():
            return apps
        time.sleep(0.3)
    return {}


def stop_running() -> bool:
    """False if nothing ran. Raises ConnectError if it does not stop."""
    if running() is None:
        return False
    store = _store()
    store.order("stop")
    until = time.monotonic() + _STOP_SECONDS
    while store.running() is not None:
        if time.monotonic() > until:
            raise ConnectError("It did not stop. See `dalal connect logs`.")
        time.sleep(0.3)
    return True


async def open_for_app(setup: Setup, name: str) -> None:
    """On Linux without a desktop, somebody has to type the keyring's password in time."""
    from dalal.cli.connecting import secret_account

    for wanted in cfg.read_connect(setup.config_path).channel(name).credentials():
        if not os.environ.get(wanted.variable):
            await open_keyring_for(setup, secret_account(name, wanted.name), create=False)
            return


# --- the tab ---


def connectors_tab(setup: Setup) -> tuple[Tab, dict[str, Step]]:
    """What the tab says, and what its rows ask."""
    settings, apps = cfg.read_connect(setup.config_path), saved_apps(setup.config_path)
    steps: dict[str, Step] = {f"{_APP}add": _add_one}
    more = Row(
        f"{_APP}add",
        "Add a connector",
        "",
        "Telegram, Discord, WhatsApp, LINE or IRC. Asks for its token and who may use it",
    )
    if not apps:
        return Tab("Connectors", (Group("Chat apps", (more,)),), "Apps"), steps

    active = [name for name in apps if settings.channel(name).enabled]
    now = OFF if not active else active[0] if len(active) == 1 else _SEVERAL
    options = {name: f"Dalal listens to {LABELS[name]}, and to no other app" for name in apps}
    options[OFF] = "Dalal listens to no chat app. Everything you set up stays"
    if now == _SEVERAL:  # written by hand
        options = {_SEVERAL: "Only one can be active. Choose it here"} | options
    found = running()
    rows = [Row(ACTIVE, "Active connector", now, "", options)]
    if active or found is not None:
        folder = str(found.state.get("folder")) if found is not None else ""
        rows.append(
            Row(
                f"{_APP}run",
                "Listening",
                _states(found) if found is not None else "no",
                f"In {folder}. Stop it, or connect again"
                if folder
                else "Start it in the background, for this folder",
            )
        )
        steps[f"{_APP}run"] = _run_or_stop
    own = []
    for name in apps:
        channel, people = settings.channel(name), len(settings.channel(name).allowed_users)
        state = "active" if channel.enabled else "ready"
        if channel.problems():
            state = "not finished"
        elif not people:
            state += ", nobody allowed yet"
        else:
            state += f", {people} user{'' if people == 1 else 's'}"
        hint = "Who may use it, its token and settings, a test, or delete it"
        own.append(Row(_APP + name, LABELS[name], state, hint))
        steps[_APP + name] = functools.partial(_change_app, name=name)
    groups = Group("In use", tuple(rows)), Group("Your connectors", (*own, more))
    return Tab("Connectors", groups, "Apps"), steps


def _states(found: GatewayState) -> str:
    states = [str(state) for state in (found.state.get("apps") or {}).values()]
    return (
        "yes"
        if states and all(s == "connected" for s in states)
        else safe_text(states[0])
        if (states)
        else "starting"
    )


def use_connector(setup: Setup, name: str) -> None:
    if name == _SEVERAL:
        return
    name = "" if name == OFF else name
    activate(setup.config_path, name)
    text = f"{LABELS[name]} is the active connector." if name else "No connector is active."
    setup.note(text, "primary", setup.glyphs.tick)
    if name and running() is None:
        setup.note("Start it with the row Listening, or with `dalal connect start`.")


async def _add_one(setup: Setup) -> None:
    have = saved_apps(setup.config_path)
    choices = [
        Choice(name, LABELS[name], "" if is_installed(name) else "gets a few packages first")
        for name in NAMES
        if name not in have
    ]
    if not choices:
        setup.note("All chat apps are set up. Choose one in the list to change it.")
        return
    name = await setup.prompts.select("Which chat app?", choices)
    await add_app(setup, name)


async def _change_app(setup: Setup, name: str) -> None:
    channel = cfg.read_connect(setup.config_path).channel(name)
    waiting = _turned_away(name, channel)
    choices: list[Choice[AppStep]] = []
    if not channel.enabled:
        choices.append(Choice(_make_active, "Make it active", "instead of any other"))
    if waiting:
        text = f"{len(waiting)} wrote and got no answer"
        choices.append(Choice(_let_in, "Let somebody in", text))
    choices.append(Choice(_ask_users, "Who may use it", ", ".join(channel.allowed_users)))
    if name != "irc":  # there, these are the channels it joins
        choices.append(Choice(_ask_groups, _places(channel)[1], "where it answers when mentioned"))
    choices += [
        Choice(_ask_behaviour, "How it behaves", "when it asks first, groups, shared chats"),
        Choice(add_app, "Token and connection"),
        Choice(_try_out, "Test it", "signs in once, sends nothing"),
        Choice(_delete, "Delete it", "with its token and list of users"),
    ]
    step = await setup.prompts.select(LABELS[name], choices)
    await step(setup, name)


async def _make_active(setup: Setup, name: str) -> None:
    use_connector(setup, name)


async def _delete(setup: Setup, name: str) -> None:
    question = f"Delete {LABELS[name]}, with its token, settings and list of users?"
    if not await confirm(setup.prompts, question, default=False):
        raise Cancelled
    forget_app(setup.config_path, setup.store, name)
    text = f"{LABELS[name]} is deleted. Its saved chats stay."
    setup.note(text, "primary", setup.glyphs.tick)
    if saved_apps(setup.config_path) and not cfg.read_connect(setup.config_path).active():
        setup.note("No connector is active now. Choose another one in the first row.")


def _turned_away(name: str, channel: ChannelSettings) -> list[Refused]:
    if not (cfg.user_data_dir() / "connect.db").exists():
        return []
    found = {r.user: r for r in _store().refused() if r.channel == name}
    return [r for user, r in found.items() if user not in channel.allowed_users]


async def _let_in(setup: Setup, name: str) -> None:
    channel = cfg.read_connect(setup.config_path).channel(name)
    choices = [
        Choice(r.user, r.user, safe_text(r.name) or "no name") for r in _turned_away(name, channel)
    ]
    help = "Names can be faked, so ask the person for the number that the bot told them."
    user = await setup.prompts.select("Who may use Dalal from now on?", choices, help=help)
    _save_app(setup, name, {"allowed_users": [*channel.allowed_users, user]}, f"{user} may use it")
    _store().forget_refused(name, user)


async def _ask_users(setup: Setup, name: str) -> None:
    channel = cfg.read_connect(setup.config_path).channel(name)
    users = await _ask_who(setup, channel)
    text = f"{len(users)} {'person' if len(users) == 1 else 'people'} may use it"
    _save_app(setup, name, {"allowed_users": users}, text)
    if len(users) > 1 and not channel.owner:
        setup.note(f"{users[0]} is the owner, who also sees the tasks of the terminal.")


def _places(channel: ChannelSettings) -> tuple[str, str]:
    if isinstance(channel, DiscordSettings):
        return "allowed_guilds", "Discord servers"
    return "allowed_groups", "Groups"


async def _ask_groups(setup: Setup, name: str) -> None:
    channel = cfg.read_connect(setup.config_path).channel(name)
    key, title = _places(channel)
    text = await setup.prompts.text(
        f"{title} it answers in",
        help="Ids, separated by commas. `dalal connect users` shows the ids of groups where "
        "somebody tried. A single - means none.",
        default=", ".join(getattr(channel, key)),
        placeholder="none",
    )
    ids = [part.strip() for part in text.split(",") if part.strip() not in ("", "-")]
    _save_app(setup, name, {key: ids}, f"{len(ids) or 'No'} {title.lower()} allowed")


async def _ask_behaviour(setup: Setup, name: str) -> None:
    settings = cfg.read_connect(setup.config_path)
    channel, ask = settings.channel(name), setup.prompts
    usual = settings.defaults
    modes = [Choice(str(m), str(m), text) for m, text in MODE_HELP.items() if m is not Mode.ADMIN]
    mode = await ask.select(
        "When should it ask first?",
        [Choice(_USUAL, f"As usual ({usual.permission_mode})"), *modes],
        default=str(channel.permission_mode or _USUAL),
    )
    shares = [Choice(scope, scope, text) for scope, text in _SHARES.items()]
    scope = await ask.select(
        "Who shares a chat?",
        [Choice(_USUAL, f"As usual ({usual.session_scope})"), *shares],
        default=channel.session_scope or _USUAL,
    )
    trigger = await ask.select(
        "What does it answer in groups?",
        [
            Choice("mention_only", "Only when mentioned"),
            Choice("all", "Everything", "that allowed people write"),
        ],
        default=channel.group_trigger,
    )
    changes = {
        "permission_mode": None if mode == _USUAL else mode,
        "session_scope": None if scope == _USUAL else scope,
        "group_trigger": trigger,
    }
    _save_app(setup, name, changes, "Saved", again=trigger != channel.group_trigger)


def _save_app(
    setup: Setup, name: str, changes: dict[str, Any], text: str, *, again: bool = False
) -> None:
    """`again`: the app has to connect again before this counts."""
    save_apps(setup.config_path, {name: changes})
    tell_gateway(f"restart {name}" if again else "reload")
    setup.note(f"{text}.", "primary", setup.glyphs.tick)


async def _run_or_stop(setup: Setup) -> None:
    if running() is None:
        for name in cfg.read_connect(setup.config_path).active():
            await get_packages(setup, name)
            await open_for_app(setup, name)
        with setup.busy("Starting"):
            apps = await asyncio.to_thread(start_hidden)
        for name, state in apps.items():
            good = state == "connected"
            style, sign = (
                ("primary", setup.glyphs.tick) if good else ("warning", setup.glyphs.cross)
            )
            setup.note(f"{LABELS[name]}: {safe_text(state)}", style, sign)
        setup.note(
            f"It goes on in {Path.cwd()} after you close Dalal, until you stop it here."
            if apps
            else "It is still starting. This row shows how it goes."
        )
        return
    what = await setup.prompts.select(
        "Dalal Connect is running", [Choice("stop", "Stop it"), Choice("again", "Connect again")]
    )
    if what == "again":
        tell_gateway("restart")
        setup.note("Connecting again.", "primary", setup.glyphs.tick)
        return
    with setup.busy("Stopping"):
        await asyncio.to_thread(stop_running)
    setup.note("Stopped.", "primary", setup.glyphs.tick)


# --- setting one up ---


async def get_packages(setup: Setup, name: str) -> None:
    """Install what the app needs, after asking. Raises Cancelled or ConnectError."""
    if is_installed(name):
        return
    if install_command(name) is None:
        raise SetupError(install_hint(name))
    names = ", ".join(re.split(r"[\[<>=]", package)[0] for package in PACKAGES[name])
    if not await confirm(
        setup.prompts,
        f"Get the packages for {LABELS[name]}?",
        help=f"{names}, once, from the Python package index. Nothing else changes.",
    ):
        raise Cancelled
    with setup.busy(f"Getting the packages for {LABELS[name]}"):
        await asyncio.to_thread(install, name)
    if not is_installed(name):
        raise SetupError("The packages were installed, but Dalal needs a new start to find them.")
    setup.note(f"The packages for {LABELS[name]} are there.", "primary", setup.glyphs.tick)


async def add_app(setup: Setup, name: str) -> None:
    from dalal.cli.connecting import secret_account

    setup.heading(f"CONNECT {LABELS[name].upper()}")
    await get_packages(setup, name)
    settings = cfg.read_connect(setup.config_path)
    is_new = name not in saved_apps(setup.config_path)
    others = [app for app in settings.active() if app != name]
    changes: dict[str, Any] = {}
    if name == "whatsapp":
        await _ask_whatsapp(setup, settings, changes)
    if name == "irc":
        await _ask_irc(setup, settings, changes)
    channel = _with(settings.channel(name), changes)
    typed: dict[str, str] = {}
    for wanted in channel.credentials():
        account = secret_account(name, wanted.name)
        if os.environ.get(wanted.variable, "").strip():
            setup.note(f"{wanted.label}: taken from {wanted.variable}")
            continue
        try:
            known = setup.store.get(account) is not None
        except SecretStoreError:
            known = False
        help = f"{wanted.help} Empty keeps the saved one." if known else wanted.help
        needed = wanted.required and not known
        answer = await setup.prompts.text(
            wanted.label,
            help=help,
            hidden=True,
            check=lambda text, needed=needed: "This is needed." if needed and not text else None,  # type: ignore[misc]
        )
        if answer:
            typed[account] = answer

    changes["allowed_users"] = await _ask_who(setup, channel)
    for account, secret in typed.items():
        if not await keep_secret(setup, account, secret):
            setup.note("Without saving it, set the variable each time you start.", "warning")
    save_apps(setup.config_path, {name: changes})
    setup.note(f"{LABELS[name]} is set up.", "primary", setup.glyphs.tick)
    if name in WEBHOOKS:
        _explain_webhook(setup, cfg.read_connect(setup.config_path), name)
    await _try_out(setup, name)
    if is_new and (not others or await _wants_it_active(setup, name, others)):
        use_connector(setup, name)
    elif cfg.read_connect(setup.config_path).channel(name).enabled:
        tell_gateway(f"restart {name}")
    else:
        setup.note(f"Make it active in /configure, or with `dalal connect use {name}`.")


async def _wants_it_active(setup: Setup, name: str, others: list[str]) -> bool:
    now = LABELS[others[0]]
    help = f"Only one is active at a time. {now} stays set up."
    question = f"Use {LABELS[name]} from now on, instead of {now}?"
    return await confirm(setup.prompts, question, help=help, default=True)


async def _ask_who(setup: Setup, channel: ChannelSettings) -> list[str]:
    def check(text: str) -> str | None:
        try:
            _read_users(channel, text)
        except ValueError as exc:
            return str(exc)
        return None

    text = await setup.prompts.text(
        "Who may use Dalal?",
        help=f"Ids, separated by commas. {channel.id_help} If you do not know yours, leave it "
        "empty and write to the bot: then you can let yourself in here. A single - means nobody.",
        default=", ".join(channel.allowed_users),
        check=check,
    )
    return _read_users(channel, text)


def _read_users(channel: ChannelSettings, text: str) -> list[str]:
    return [channel.clean_id(part) for part in text.split(",") if part.strip() not in ("", "-")]


def _with(channel: ChannelSettings, changes: dict[str, Any]) -> ChannelSettings:
    try:
        return type(channel).model_validate(channel.model_dump() | changes)
    except ValidationError as exc:
        raise SetupError("; ".join(e["msg"] for e in exc.errors(include_input=False))) from exc


def _check(channel: ChannelSettings, key: str, *, needed: bool = True) -> Any:
    def check(text: str) -> str | None:
        if not text:
            return "This is needed." if needed else None
        value = [p.strip() for p in text.split(",")] if key == "channels" else text
        try:
            _with(channel, {key: value})
        except SetupError as exc:
            return str(exc)
        return None

    return check


async def _ask_whatsapp(setup: Setup, settings: ConnectSettings, changes: dict[str, Any]) -> None:
    now = settings.channels.whatsapp
    assert isinstance(now, WhatsAppSettings)
    changes["backend"] = await setup.prompts.select(
        "How should Dalal reach WhatsApp?",
        [
            Choice("cloud_api", "WhatsApp Business Cloud API", "the official way, from Meta"),
            Choice("bridge", "A bridge of your own", "another program that speaks WhatsApp"),
        ],
        default=now.backend,
    )
    if changes["backend"] == "bridge":
        changes["bridge_url"] = await setup.prompts.text(
            "Address of the bridge", default=now.bridge_url, check=_check(now, "bridge_url")
        )


async def _ask_irc(setup: Setup, settings: ConnectSettings, changes: dict[str, Any]) -> None:
    now = settings.channels.irc
    assert isinstance(now, IrcSettings)
    ask = setup.prompts
    changes["server"] = await ask.text(
        "Server", help="Such as irc.libera.chat.", default=now.server, check=_check(now, "server")
    )
    changes["tls"] = await confirm(ask, "Use an encrypted connection?", default=now.tls)
    port = now.port if now.tls == changes["tls"] else (6697 if changes["tls"] else 6667)
    changes["port"] = int(await ask.text("Port", default=str(port), check=_check(now, "port")))
    changes["nickname"] = await ask.text(
        "Nickname of the bot", default=now.nickname, check=_check(now, "nickname")
    )
    channels = await ask.text(
        "Channels to join",
        help="Such as #team, separated by commas. Empty: only private messages.",
        default=", ".join(now.channels),
        check=_check(now, "channels", needed=False),
    )
    changes["channels"] = [part.strip() for part in channels.split(",") if part.strip()]


def _explain_webhook(setup: Setup, settings: ConnectSettings, name: str) -> None:
    path = getattr(settings.channel(name), "webhook_path", "")
    local = f"http://{settings.webhook.host}:{settings.webhook.port}"
    setup.note(
        f"{LABELS[name]} sends messages to an https address. Let a tunnel or web server pass it on "
        f"to {local}, and enter that address with {path} at the end."
    )


async def _try_out(setup: Setup, name: str) -> None:
    try:
        await get_packages(setup, name)
        with setup.busy(f"Trying {LABELS[name]}"):
            who = await probe(name, setup.config_path)
    except ConnectError as exc:
        setup.note(f"The test failed: {exc}", "warning", setup.glyphs.cross)
        setup.note(f"Try again with `dalal connect test {name}`.")
    else:
        setup.note(f"The test worked: {who}", "primary", setup.glyphs.tick)


async def probe(name: str, path: Path) -> str:
    """Sign in to a chat app once. Nothing is sent. Raises ConnectError."""
    from dalal.cli.connecting import find_secrets
    from dalal.connect.adapter import Context

    settings = cfg.read_connect(path)
    channel = settings.channel(name)
    if problems := channel.problems():
        raise SetupError(f"{'; '.join(problems)}.")
    kind = adapter_class(name)
    secrets = find_secrets(name, settings)
    redact = Redactor()
    for secret in secrets.values():
        redact.add(secret)

    async def ignore(message: object) -> None:
        return

    try:
        async with asyncio.timeout(_TEST_SECONDS):
            return safe_text(await kind(Context(channel, secrets, ignore)).probe())
    except TimeoutError:
        raise ConnectError("There was no answer in time.") from None
    except ConnectError as exc:
        raise type(exc)(redact(str(exc))) from None
