"""The `dalal` command."""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
from prompt_toolkit import PromptSession
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from dalal import __version__
from dalal.cli.animations import show_wordmark
from dalal.cli.commands.chat import builtin_commands
from dalal.cli.commands.configure import configure as run_configure
from dalal.cli.render import safe_text
from dalal.cli.repl import Repl
from dalal.cli.theme import UNICODE, pick_glyphs, pick_palette
from dalal.core.context import build_system_prompt
from dalal.providers import ModelProvider, create_provider
from dalal.storage import config as cfg
from dalal.storage.secrets import (
    KeyringStore,
    Redactor,
    SecretStoreError,
    find_api_key,
    key_env_name,
    secret_env_names,
)
from dalal.tools import builtin_tools
from dalal.tools.shell import find_shell

app = typer.Typer(
    name="dalal",
    help="Dalal(agent): a console AI agent.",
    add_completion=False,
    no_args_is_help=False,
)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        # Text from the model may not fit a legacy Windows code page.
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    app()


def _config_path() -> Path:
    return cfg.user_config_dir() / "config.yaml"


def _console(theme: str, *, stderr: bool = False) -> Console:
    return Console(theme=pick_palette(theme, os.environ).rich(), highlight=False, stderr=stderr)


def _fail(message: str) -> typer.Exit:
    _console("auto", stderr=True).print(message, style="error", markup=False, soft_wrap=True)
    return typer.Exit(2)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


@app.callback(invoke_without_command=True)
def chat(
    context: typer.Context,
    provider: Annotated[str | None, typer.Option(help="anthropic or openai_compat.")] = None,
    model: Annotated[str | None, typer.Option(help="Model id.")] = None,
    mode: Annotated[str | None, typer.Option(help="auto, approve, smart or chat.")] = None,
    theme: Annotated[str | None, typer.Option(help="auto, dark or light.")] = None,
    no_anim: Annotated[bool, typer.Option("--no-anim", help="Turn animation off.")] = False,
) -> None:
    """Start a chat in the current folder."""
    if context.invoked_subcommand is not None:
        return
    if not _interactive():
        raise _fail("The chat needs a terminal for input and output.")
    flags = {"provider": provider, "model": model, "mode": mode, "theme": theme}
    try:
        asyncio.run(_chat(flags, animate=not no_anim))
    except (cfg.ConfigError, SecretStoreError) as exc:
        raise _fail(str(exc)) from exc
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


@app.command()
def configure() -> None:
    """Choose a provider and model, and store an API key."""
    if not _interactive():
        raise _fail("`dalal configure` asks questions, so it needs a terminal.")
    try:
        asyncio.run(_configure(_console("auto")))
    except cfg.ConfigError as exc:
        raise _fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError):
        raise _fail("Cancelled. Nothing was saved to the configuration.") from None


@app.command()
def info() -> None:
    """Show versions, paths and the settings in use."""
    folder = Path.cwd()
    try:
        content = _read_project(folder)
        project: dict[str, Any] = {}
        state = "none"
        if content is not None:
            trusted = _trust_store().is_trusted(folder, content)
            state = "trusted" if trusted else "not trusted, ignored"
            if trusted:
                project = cfg.parse_config(content, str(folder / cfg.PROJECT_CONFIG))
        settings = _merge(project, {})
    except cfg.ConfigError as exc:
        raise _fail(str(exc)) from exc
    key = "not needed yet: run `dalal configure`"
    if settings.provider:
        try:
            found = find_api_key(settings, os.environ, KeyringStore())
            key = "found" if found else f"missing (set {key_env_name(settings) or 'api_key_env'})"
        except SecretStoreError as exc:
            key = str(exc)
    rows = {
        "dalal": __version__,
        "python": platform.python_version(),
        "system": platform.platform(),
        "shell": find_shell(),
        "config": str(_config_path()),
        "project config": state,
        "provider": settings.provider or "not set",
        "server": settings.effective_base_url if settings.provider else "not set",
        "model": settings.model or "not set",
        "mode": str(settings.mode),
        "api key": key,
    }
    console = _console(settings.theme)
    for name, value in rows.items():
        line = Text(f"{name:<16}", "muted")
        line.append(value, "none")
        console.print(line, soft_wrap=True)


# --- helpers ---


def _merge(project: dict[str, Any], flags: dict[str, Any]) -> cfg.Settings:
    given = {k: v for k, v in flags.items() if v is not None}
    return cfg.merge(cfg.read_config(_config_path()), project, cfg.env_config(os.environ), given)


def _trust_store() -> cfg.TrustStore:
    return cfg.TrustStore(cfg.user_config_dir() / "trust.json")


def _read_project(folder: Path) -> str | None:
    try:
        return (folder / cfg.PROJECT_CONFIG).read_text(encoding="utf-8-sig")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeError) as exc:
        raise cfg.ConfigError(f"Cannot read {folder / cfg.PROJECT_CONFIG}: {exc}") from exc


async def _ask(question: str, hidden: bool = False) -> str:
    # A new session each time, so that a hidden answer never enters any history.
    session: PromptSession[str] = PromptSession()
    return await session.prompt_async(question, is_password=hidden)


async def _project_settings(console: Console, folder: Path) -> dict[str, Any]:
    """Project settings, if the user trusts them."""
    content = _read_project(folder)
    if content is None:
        return {}
    store = _trust_store()
    if not store.is_trusted(folder, content):
        path = folder / cfg.PROJECT_CONFIG
        console.print(
            Panel(
                Text(safe_text(content)), title=Text(safe_text(str(path))), border_style="warning"
            )
        )
        console.print(
            "This folder has its own settings. They can turn off approvals or send your "
            "conversation to another server. Accept them only if you trust this folder.",
            style="warning",
        )
        answer = (await _ask("Use these settings? [y/N]: ")).strip().lower()
        if answer not in {"y", "yes"}:
            console.print("Ignoring them.", style="muted")
            return {}
        store.trust(folder, content)
    # The text that was shown, not a second read of the file.
    return cfg.parse_config(content, str(folder / cfg.PROJECT_CONFIG))


async def _configure(console: Console) -> None:
    await run_configure(
        console=console,
        ask=_ask,
        config_path=_config_path(),
        env=os.environ,
        store=KeyringStore(),
        make_provider=create_provider,
    )


async def _chat(flags: dict[str, Any], *, animate: bool) -> None:
    folder = Path.cwd().resolve()
    console = _console(flags.get("theme") or "auto")
    try:
        project = await _project_settings(console, folder)
        settings = _merge(project, flags)
        if settings.provider is None or settings.model is None:
            console.print("Let's set up a model first.", style="primary")
            await _configure(console)
            settings = _merge(project, flags)
    except (KeyboardInterrupt, EOFError):
        return
    if settings.provider is None or settings.model is None:
        raise cfg.ConfigError("No provider and model are set. Run `dalal configure`.")

    api_key = find_api_key(settings, os.environ, KeyringStore())
    if api_key is None and settings.uses_default_url:
        raise cfg.ConfigError(
            f"No API key found. Run `dalal configure` or set {key_env_name(settings)}."
        )
    redact = Redactor()
    redact.add(api_key)

    def make_provider(current: cfg.Settings) -> ModelProvider:
        assert current.provider is not None and current.model is not None
        return create_provider(
            current.provider,
            model=current.model,
            api_key=api_key,
            base_url=current.effective_base_url,
            max_tokens=current.max_tokens,
        )

    animate = animate and console.is_terminal and not console.is_dumb_terminal
    palette = pick_palette(settings.theme, os.environ)
    unicode = pick_glyphs(console.encoding) is UNICODE
    show_wordmark(console, palette, unicode=unicode, animate=animate)
    console.print(f"{__version__}  /help for commands", style="muted")
    console.print()

    repl = Repl(
        console=console,
        settings=settings,
        folder=folder,
        tools=[builtin_tools(folder, hidden_env=secret_env_names(settings))],
        commands=builtin_commands(),
        make_provider=make_provider,
        system=build_system_prompt(
            folder=folder, system=platform.system(), shell=Path(find_shell()).stem
        ),
        redact=redact,
        animate=animate,
    )
    try:
        await repl.run()
    finally:
        await repl.close()
