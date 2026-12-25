"""The `dalal` command."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import platform
import sys
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.text import Text

from dalal import __version__
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.about import profile as edit_profile
from dalal.cli.commands.about import show as show_profile
from dalal.cli.commands.admin import ADMIN_WARNING
from dalal.cli.commands.browser import browser as use_browser
from dalal.cli.commands.chat import add_plugin_commands, builtin_commands
from dalal.cli.commands.configure import ask_missing_key, choose_model
from dalal.cli.commands.connect_app import connect_app
from dalal.cli.commands.doctor import Doctor
from dalal.cli.commands.keyring import open_system_keyring
from dalal.cli.commands.manage import (
    mcp_app,
    parse_pairs,
    plugins_app,
    recipe_app,
    session_app,
    skills_app,
)
from dalal.cli.commands.research_app import research_app
from dalal.cli.commands.schedule_app import scheduler_app
from dalal.cli.commands.servers import add_server
from dalal.cli.commands.settings import configure as run_configure
from dalal.cli.commands.setup import Setup
from dalal.cli.headless import run_once
from dalal.cli.mentions import day_note
from dalal.cli.prompts import Cancelled, TerminalPrompts
from dalal.cli.repl import Repl
from dalal.cli.startup import (
    accept_project,
    accept_servers,
    all_recipes,
    all_skills,
    browser_tools,
    can_animate,
    config_path,
    fail,
    installed_plugins,
    make_console,
    merge_settings,
    prepare,
    project_trust,
    provider_maker,
    reports_folder,
    research_store,
    saved_keys,
    session_store,
    task_store,
)
from dalal.cli.theme import pick_glyphs, pick_palette
from dalal.connect.config import NAMES
from dalal.connect.registry import is_installed
from dalal.core.context import Session
from dalal.core.permissions import Mode
from dalal.plugins.loader import Plugins, plugins_available
from dalal.providers import prepare as prepare_provider
from dalal.recipes import RecipeError, RecipeFile, pick_recipe
from dalal.research.tool import ResearchTools
from dalal.scheduler.store import ScheduleError
from dalal.scheduler.tool import SchedulerTools
from dalal.storage import config as cfg
from dalal.storage.about import About, AboutError, workspace_folder
from dalal.storage.project import Project, read_project
from dalal.storage.secrets import (
    SecretStoreError,
    SessionKeys,
    find_api_key,
    key_env_name,
)
from dalal.storage.sessions import SessionError
from dalal.tools.memory import MemoryTools
from dalal.tools.search import WORKER_FLAG
from dalal.tools.switches import Switched
from dalal.tools.system import find_shell

app = typer.Typer(
    name="dalal",
    help="Dalal(agent): a console AI agent.",
    add_completion=False,
    no_args_is_help=False,
)
app.add_typer(session_app, name="session")
app.add_typer(mcp_app, name="mcp")
app.add_typer(skills_app, name="skills")
app.add_typer(recipe_app, name="recipe")
app.add_typer(plugins_app, name="plugins")
app.add_typer(scheduler_app, name="scheduler")
app.add_typer(research_app, name="research")
app.add_typer(connect_app, name="connect")

ProviderOption = Annotated[
    str | None, typer.Option(help="anthropic, openai_compat, azure, bedrock or a plugin's.")
]
ModelOption = Annotated[str | None, typer.Option(help="Model id.")]
ModeOption = Annotated[str | None, typer.Option(help="auto, approve, smart or chat.")]
AdminOption = Annotated[
    bool,
    typer.Option("--admin", "-admin", help="Run everything; asks once per tool."),
]
ThemeOption = Annotated[str | None, typer.Option(help="auto, dark or light.")]
NoAnimOption = Annotated[bool, typer.Option("--no-anim", help="Turn animation off.")]

_ERRORS = (cfg.ConfigError, SecretStoreError, SessionError, RecipeError, ScheduleError)


def main() -> None:
    if sys.argv[1:2] == [WORKER_FLAG]:  # only used by the packaged program
        from dalal.tools._search_worker import main as search

        search()
        return
    # Libraries log to stderr by default, which would break up the chat.
    logging.getLogger().addHandler(logging.NullHandler())
    for stream in (sys.stdout, sys.stderr):
        # Text from the model may not fit a legacy Windows code page.
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
    app()


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


@app.callback(invoke_without_command=True)
def chat(
    context: typer.Context,
    provider: ProviderOption = None,
    model: ModelOption = None,
    mode: ModeOption = None,
    theme: ThemeOption = None,
    no_anim: NoAnimOption = False,
    admin: AdminOption = False,
) -> None:
    """Start a chat in the current folder."""
    if context.invoked_subcommand is None:
        mode = _chosen_mode(mode, admin=admin)
        flags = {"provider": provider, "model": model, "mode": mode, "theme": theme}
        _start_chat(flags, animate=not no_anim)


@session_app.command("resume")
def resume(
    session_id: Annotated[str | None, typer.Argument(help="Default: the latest here.")] = None,
    provider: ProviderOption = None,
    model: ModelOption = None,
    mode: ModeOption = None,
    theme: ThemeOption = None,
    no_anim: NoAnimOption = False,
    admin: AdminOption = False,
) -> None:
    """Continue a saved chat."""
    folder = Path.cwd().resolve()
    try:
        store = session_store()
        if session_id is None:
            found = store.list(folder)
            if not found:
                raise fail("No saved chats for this folder.")
            session_id = found[0].id
        session, info = store.load(session_id)
    except SessionError as exc:
        raise fail(str(exc)) from exc
    if info.folder != str(folder):
        raise fail(f"That chat belongs to {info.folder}. Start dalal from there to resume it.")
    mode = _chosen_mode(mode, admin=admin)
    flags = {"provider": provider, "model": model, "mode": mode, "theme": theme}
    _start_chat(flags, animate=not no_anim, session=session)


def _chosen_mode(mode: str | None, *, admin: bool) -> str | None:
    if admin and mode not in (None, Mode.ADMIN):
        raise fail("Give either --admin or --mode.")
    return str(Mode.ADMIN) if admin else mode


def _start_chat(flags: dict[str, Any], *, animate: bool, session: Session | None = None) -> None:
    if not _interactive():
        raise fail("The chat needs a terminal. For scripts, use `dalal run -t TEXT`.")
    try:
        asyncio.run(_chat(flags, animate=animate, session=session))
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


@app.command()
def run(
    text: Annotated[
        str | None, typer.Option("--text", "-t", help="The request, or - to read stdin.")
    ] = None,
    recipe: Annotated[str | None, typer.Option(help="A recipe's name or .yaml file.")] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", "-p", help="NAME=VALUE for the recipe.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="One event per line as JSON.")] = False,
    provider: ProviderOption = None,
    model: ModelOption = None,
    mode: ModeOption = None,
) -> None:
    """Handle one request without asking anything, then exit.

    Tools that need approval are refused. --mode auto lets it write files and run commands.
    """
    if text == "-":
        text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if (text is None) == (recipe is None):
        raise fail("Give either --text or --recipe.")
    if text is not None and not text.strip():
        raise fail("The request is empty.")
    if param and recipe is None:
        raise fail("--param is for --recipe.")
    if mode == Mode.ADMIN:
        raise fail("Admin mode asks questions, so it is for chats. Use --mode auto here.")
    values = parse_pairs(param or [], "--param")

    def request(recipes: list[RecipeFile]) -> str:
        if text is not None:
            return text
        assert recipe is not None
        return pick_recipe(recipe, recipes, Path.cwd()).recipe.render(values)

    flags = {"provider": provider, "model": model, "mode": mode}
    try:
        done = asyncio.run(_run(request, flags, as_json=as_json, from_recipe=text is None))
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    if not done:
        raise typer.Exit(1)


async def _with_browser(use: Callable[[BrowserTools], Awaitable[None]]) -> None:
    web = browser_tools()
    try:
        await use(web)
    finally:
        await web.browser.close()


@app.command()
def configure(no_anim: NoAnimOption = False) -> None:
    """Choose a model, add MCP servers and change settings."""
    if not _interactive():
        raise fail("`dalal configure` asks questions, so it needs a terminal.")
    try:
        console = make_console()
        setup = _setup(console, installed_plugins(console), animate=not no_anim)
        asyncio.run(_with_browser(lambda web: run_configure(setup, About(workspace_folder()), web)))
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError):
        raise typer.Exit(130) from None


@app.command()
def profile(
    words: Annotated[
        list[str] | None, typer.Argument(help="show, set LABEL: VALUE, remember TEXT, forget TEXT")
    ] = None,
    no_anim: NoAnimOption = False,
) -> None:
    """What Dalal knows about you in every chat, and how it should talk."""
    console = make_console()
    setup = _setup(console, Plugins(), animate=not no_anim)
    about, rest = About(workspace_folder()), " ".join(words or [])
    try:
        if not _interactive() and rest.partition(" ")[0] not in {"set", "remember"}:
            show_profile(setup, about)
            return
        asyncio.run(edit_profile(setup, about, rest))
    except (AboutError, cfg.ConfigError) as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


@app.command()
def browser(
    words: Annotated[
        list[str] | None, typer.Argument(help="open ADDRESS, search WORDS, on, off or forget")
    ] = None,
    no_anim: NoAnimOption = False,
) -> None:
    """Set up the browser, sign in to websites, or search by hand."""
    rest = " ".join(words or [])
    if not _interactive() and rest.partition(" ")[0] not in {"search", "off"}:
        raise fail("`dalal browser` asks questions, so it needs a terminal.")

    try:
        setup = _setup(make_console(), Plugins(), animate=not no_anim)
        page = cfg.read_browser(config_path()).search_url
        if page and not _interactive() and rest != "off" and not browser_tools().browser.available:
            raise fail("The browser is not set up yet. Run `dalal browser` in a terminal.")
        asyncio.run(_with_browser(lambda web: use_browser(setup, web, rest)))
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


@app.command()
def info() -> None:
    """Show versions, paths and the settings in use."""
    folder = Path.cwd().resolve()
    try:
        plugins = installed_plugins(make_console(stderr=True))
        project = read_project(folder)
        state = f"{len(project.files)} trusted" if project else "none"
        if project and not project_trust().is_trusted(folder, project.fingerprint):
            state = f"{len(project.files)} not trusted, ignored"
            project = Project(folder)
        settings = merge_settings(project.config, {})
        settings.check_provider()
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    key = "not needed yet: run `dalal configure`"
    if settings.provider:
        try:
            found = find_api_key(settings, os.environ, saved_keys())
            if found:
                key = "found"
            elif settings.key_optional:
                key = "none, so your AWS credentials are used"
            else:
                key = f"missing (set {key_env_name(settings) or 'api_key_env'})"
        except SecretStoreError as exc:
            key = str(exc)
    rows = {
        "dalal": __version__,
        "python": platform.python_version(),
        "system": platform.platform(),
        "shell": find_shell(),
        "chat apps": ", ".join(name for name in NAMES if is_installed(name)) or "none installed",
        "config": str(config_path()),
        "sessions": str(cfg.user_data_dir() / "sessions.db"),
        "about you": str(workspace_folder()),
        "project files": state,
        "provider": settings.provider or "not set",
        "server": settings.effective_base_url if settings.provider else "not set",
        "model": settings.model or "not set",
        "mode": str(settings.mode),
        "api key": key,
        "mcp servers": ", ".join(settings.extensions) or "none",
        "skills": ", ".join(s.name for s in all_skills(project)[0]) or "none",
        "recipes": ", ".join(f.recipe.name for f in all_recipes(project)[0]) or "none",
        "plugins": ", ".join(s.name for s in plugins.statuses if s.adds) or "none"
        if plugins_available()
        else "not available in the packaged program",
    }
    console = make_console(settings.theme)
    for name, value in rows.items():
        line = Text(f"{name:<15}", "muted")
        line.append(value, "none")
        console.print(line, soft_wrap=True)


@app.command()
def doctor() -> None:
    """Look for problems with the setup, and say how to fix them."""
    try:
        works = asyncio.run(_doctor())
    except _ERRORS as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError):
        raise typer.Exit(130) from None
    if not works:
        raise typer.Exit(1)


async def _doctor() -> bool:
    console = make_console()
    folder = Path.cwd().resolve()
    setup = _setup(console, installed_plugins(console), animate=_interactive())
    project = await accept_project(console, folder, None)
    settings = merge_settings(project.config, {})
    settings.check_provider()
    from_project = set(project.config.get("extensions") or {})
    servers = await accept_servers(console, folder, settings, from_project, None)
    setup.heading("CHECKING YOUR SETUP")
    return await Doctor(
        setup,
        settings,
        session_store(),
        servers=servers,
        ask=_interactive(),
        web=browser_tools(hidden=True),
    ).run()


# --- helpers ---


def _setup(console: Console, plugins: Plugins, *, animate: bool) -> Setup:
    theme = cfg.read_config(config_path()).get("theme") or "auto"
    palette, glyphs = pick_palette(theme, os.environ), pick_glyphs(console.encoding)
    console.push_theme(palette.rich())
    animate = can_animate(console, animate)
    return Setup(
        console=console,
        palette=palette,
        glyphs=glyphs,
        prompts=TerminalPrompts(console, lambda: palette, glyphs, animate=animate),
        animate=animate,
        config_path=config_path(),
        env=os.environ,
        store=SessionKeys(saved_keys()),
        make_provider=provider_maker(plugins),
    )


def add_server_by_questions() -> None:
    """`dalal mcp add` without arguments."""
    if not _interactive():
        raise fail("Give a name and a command after --, or --url.")
    console = make_console()
    try:
        setup = _setup(console, Plugins(), animate=True)
        setup.heading("ADD AN MCP SERVER")
        asyncio.run(add_server(setup))
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None


def _write(text: str) -> None:
    """Write UTF-8 whatever the code page, so that piped output is not damaged."""
    if sys.stdout.isatty():
        sys.stdout.write(text)
        sys.stdout.flush()
    else:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
        sys.stdout.buffer.flush()


async def _run(
    request: Callable[[list[RecipeFile]], str],
    flags: dict[str, Any],
    *,
    as_json: bool,
    from_recipe: bool,
) -> bool:
    console = make_console(stderr=True)
    texts: list[str] = []
    runtime = await prepare(
        console,
        flags,
        ask=None,
        plugins=installed_plugins(console),
        on_recipes=lambda recipes: texts.append(request(recipes)),
    )
    if not from_recipe:
        runtime.browser.browser.trust_links(texts[0])  # the user typed them
    try:
        text = f"{texts[0]}\n\n{day_note(date.today())}"
        return await run_once(runtime, text, as_json=as_json, write=_write, console=console)
    finally:
        await runtime.close()


async def _chat(flags: dict[str, Any], *, animate: bool, session: Session | None) -> None:
    console = make_console(flags.get("theme") or "auto")
    animate = animate and console.is_terminal and not console.is_dumb_terminal
    plugins = installed_plugins(console)
    setup = _setup(console, plugins, animate=animate)

    async def first_setup() -> None:
        setup.heading("WELCOME TO DALAL")
        setup.note("Choose a model first. You can change it later with /configure.")
        await choose_model(setup)

    runtime = await prepare(
        console,
        flags,
        ask=setup.prompts,
        plugins=plugins,
        configure=first_setup,
        background=True,
        keys=setup.store,
        ask_key=lambda settings: ask_missing_key(setup, settings),
        unlock=lambda settings: open_system_keyring(setup, settings, create=False),
    )
    setup.layers = [
        ("This folder's .dalal/config.yaml", runtime.project_config),
        ("A DALAL_ environment variable", cfg.env_config(os.environ)),
    ]
    try:
        settings = runtime.settings
        commands = builtin_commands()
        add_plugin_commands(commands, plugins)
        scheduler, memory, research = SchedulerTools(), MemoryTools(), ResearchTools()
        repl = Repl(
            console=console,
            settings=settings,
            folder=runtime.folder,
            tools=[
                *runtime.tools,
                *(Switched(tool, runtime.tools_off) for tool in (scheduler, memory, research)),
            ],
            tools_off=runtime.tools_off,
            commands=commands,
            make_provider=runtime.make_provider,
            system=runtime.system,
            redact=runtime.redact,
            animate=animate,
            skills=runtime.skills,
            mcp=runtime.mcp,
            setup=setup,
            save=runtime.save,
            store=runtime.store,
            undo=runtime.undo,
            session=session,
            recipes=runtime.recipes,
            plugins=plugins,
            tasks=task_store(runtime.redact),
            researches=research_store(runtime.redact),
            reports=reports_folder(),
            about=runtime.about,
            browser=runtime.browser,
            guard=runtime.guard,
            security_log=runtime.security_log,
        )
        scheduler.arrange = repl.arrange
        memory.ask = repl.remember
        if runtime.browser.on:
            research.start = repl.research
        try:
            prepare_provider(repl.provider)
            await repl.show_home()
            if settings.mode is Mode.ADMIN:
                setup.note(ADMIN_WARNING, "warning")
            repl.show_resumed()
            await repl.planner.offer_missed()
            await repl.run()
        finally:
            await repl.close()
    finally:
        await runtime.close()
