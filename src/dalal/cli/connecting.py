"""Prepares the same runtime as for a chat, and gives it to the gateway of the chat apps."""

from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
from pathlib import Path

from rich.console import Console

from dalal.cli.mentions import day_note, typed_part
from dalal.cli.startup import (
    Runtime,
    config_path,
    installed_plugins,
    prepare,
    saved_keys,
    task_store,
)
from dalal.connect.audit import AuditLog
from dalal.connect.config import LABELS, ConnectSettings
from dalal.connect.conversations import Backend, Tools
from dalal.connect.desk import Finished
from dalal.connect.gateway import Gateway, Outside
from dalal.connect.models import SetupError
from dalal.connect.store import ConnectStore
from dalal.core.guard import Guard
from dalal.research.tool import ResearchArgs
from dalal.security.classifier import set_guard
from dalal.storage import config as cfg
from dalal.storage.secrets import SecretStoreError
from dalal.tools.switches import Switched

_RESEARCH_SECONDS = 900.0
"""After this, a research begins no new round and writes its report."""


def connect_store() -> ConnectStore:
    return ConnectStore(cfg.user_data_dir() / "connect.db")


def audit_log(redact: Callable[[str], str] = lambda text: text) -> AuditLog:
    return AuditLog(cfg.user_data_dir() / "connect.log", redact)


def secret_account(app: str, name: str) -> str:
    """What a token is called in the keyring."""
    return f"connect:{app}:{name}"


def find_secrets(app: str, settings: ConnectSettings) -> dict[str, str]:
    """Tokens from variables, or else from where typed ones are kept. Raises SetupError."""
    store, found, missing = saved_keys(), {}, []
    for wanted in settings.channel(app).credentials():
        secret = os.environ.get(wanted.variable, "").strip()
        try:
            secret = secret or store.get(secret_account(app, wanted.name)) or ""
        except SecretStoreError as exc:
            if wanted.required:
                raise SetupError(f"{exc}.") from exc
        if secret:
            found[wanted.name] = secret
        elif wanted.required:
            missing.append(f"{wanted.label.lower()} ({wanted.variable})")
    if missing:
        raise SetupError(
            f"{LABELS[app]} needs: {', '.join(missing)}. Run `dalal connect add {app}`, or set "
            "the variables."
        )
    return found


def backend_of(runtime: Runtime) -> Backend:
    # These bring the whole research along, which only a running gateway needs.
    from dalal.cli.commands.research import as_result
    from dalal.cli.scheduled import LoneResearch

    def make_tools() -> Tools:
        web = runtime.new_browser()
        own = Switched(web, runtime.tools_off)
        sources = [own if source is runtime.web_tools else source for source in runtime.tools]
        lone = LoneResearch(time.time)

        async def research(args: ResearchArgs) -> Finished:
            until = time.time() + _RESEARCH_SECONDS
            done = await lone.desk(runtime, web).run_alone(args, until=until)
            return Finished(as_result(done), Path(done.files[-1]) if done.files else None)

        async def close() -> None:
            await lone.close()
            await web.browser.close()

        return Tools(sources, web.browser.trust_links, close, research if web.on else None)

    return Backend(
        settings=runtime.settings,
        folder=runtime.folder,
        system=runtime.system,
        redact=runtime.redact,
        skills=runtime.skills,
        mcp=runtime.mcp,
        make_tools=make_tools,
        make_provider=runtime.make_provider,
        make_guard=lambda: set_guard(Guard(), cfg.read_security(config_path())),
        save=runtime.save,
        load=lambda id: runtime.store.load(id)[0],
        profiles=lambda: cfg.read_profiles(config_path()),
        tasks=task_store(runtime.redact),
        about=runtime.about,
        security_log=runtime.security_log,
        publish=runtime.plugins.publish,
        day_note=lambda: day_note(date.today()),
        typed_part=typed_part,
    )


def only_one(settings: ConnectSettings, only: str = "") -> ConnectSettings:
    """Raises ConfigError if several are active, which only a file changed by hand can say."""
    active = settings.active()
    if len(active) > 1 and not only:
        names = ", ".join(LABELS[name] for name in active)
        raise cfg.ConfigError(
            f"Several chat apps are active: {names}. Choose one in /configure, tab Connectors, or "
            "with `dalal connect use NAME`."
        )
    return settings


async def run_gateway(
    console: Console,
    *,
    only: str = "",
    watch: Callable[[Gateway], Awaitable[None]] | None = None,
) -> None:
    """Until it is stopped. Raises SetupError or ConfigError if it cannot start."""

    def read() -> ConnectSettings:
        return only_one(cfg.read_connect(config_path()), only)

    settings = read()
    if not settings.active():
        raise SetupError("No chat app is turned on. Add one with `dalal connect add NAME`.")
    runtime = await prepare(console, {}, ask=None, plugins=installed_plugins(console), remote=True)

    def secrets(app: str, settings: ConnectSettings) -> Mapping[str, str]:
        found = find_secrets(app, settings)
        for secret in found.values():
            runtime.redact.add(secret)
        return found

    try:
        gateway = Gateway(
            Outside(read, secrets),
            backend_of(runtime),
            connect_store(),
            audit_log(runtime.redact),
            only=only,
        )
        if watch is None:
            await gateway.run()
            return
        await watch(gateway)
    finally:
        await runtime.close()
