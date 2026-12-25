"""Everything that happens between the command line and the first message."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from dalal.browser.search import KEY_NAME as SEARCH_KEY
from dalal.browser.session import Browser
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.chat import builtin_commands
from dalal.cli.prompts import Choice, Prompts, confirm
from dalal.cli.render import safe_text
from dalal.cli.theme import pick_palette
from dalal.core.context import (
    ADMIN_NOTE,
    MEMORY_NOTE,
    OFF_NOTE,
    SCHEDULER_NOTE,
    SCHEDULER_OFF_NOTE,
    STRANGER_NOTE,
    Session,
    build_system_prompt,
)
from dalal.core.guard import Guard
from dalal.core.permissions import Mode
from dalal.core.ports import ToolSource
from dalal.mcp.manager import McpManager
from dalal.plugins.loader import Plugins, load_plugins
from dalal.plugins.tools import PluginTools
from dalal.providers import ModelProvider, create_provider
from dalal.recipes import RecipeFile, find_recipes
from dalal.research.store import ResearchStore
from dalal.scheduler.store import TaskStore
from dalal.security.classifier import set_guard
from dalal.security.log import SecurityLog
from dalal.skills.loader import Skill, find_skills, user_folders
from dalal.skills.tool import SkillTools
from dalal.storage import config as cfg
from dalal.storage.about import About, AboutError, workspace_folder
from dalal.storage.keyfile import KeyFile, browser_folder, key_file_path
from dalal.storage.project import Project, read_project, read_user_context
from dalal.storage.secrets import (
    KeyringStore,
    Redactor,
    SavedKeys,
    SecretStore,
    SecretStoreError,
    find_api_key,
    key_env_name,
    secret_env_names,
)
from dalal.storage.sessions import SessionInfo, SessionStore
from dalal.tools import TOOL_NAMES, builtin_tools
from dalal.tools.switches import Switched
from dalal.tools.system import describe_system, find_shell, shell_label
from dalal.tools.undo import UndoLog


def config_path() -> Path:
    return cfg.user_config_dir() / "config.yaml"


def saved_keys() -> SavedKeys:
    only_file = cfg.read_config(config_path()).get("key_storage") == "file"
    return SavedKeys(KeyringStore(), KeyFile(key_file_path()), only_file=only_file)


def task_store(redact: Callable[[str], str] = lambda text: text) -> TaskStore:
    return TaskStore(cfg.user_data_dir() / "schedule.db", redact=redact)


def session_store(redact: Callable[[str], str] = lambda text: text) -> SessionStore:
    return SessionStore(cfg.user_data_dir() / "sessions.db", redact=redact)


def research_store(redact: Callable[[str], str] | None = None) -> ResearchStore:
    return ResearchStore(cfg.user_data_dir() / "research.db", redact=redact or Redactor())


def reports_folder() -> Path:
    """Next to the files about the user, where reports are easy to find."""
    return workspace_folder().with_name("research")


def security_log(redact: Callable[[str], str] = lambda text: text) -> SecurityLog:
    return SecurityLog(cfg.user_data_dir() / "security.log", redact)


def browser_tools(
    *, hidden: bool = False, unattended: bool = False, hidden_env: Collection[str] = ()
) -> BrowserTools:
    """The browser as the user set it up. Nothing starts before it is needed."""
    saved = cfg.read_browser(config_path())
    browser = Browser(
        browser_folder(),
        visible=saved.visible and not hidden,
        search_url=saved.search_url,
        hidden_env=hidden_env,
    )
    return BrowserTools(browser, on=saved.enabled, unattended=unattended)


def make_console(theme: str = "auto", *, stderr: bool = False) -> Console:
    return Console(theme=pick_palette(theme, os.environ).rich(), highlight=False, stderr=stderr)


def can_animate(console: Console, wanted: bool = True) -> bool:
    """Whether things may move here: a real terminal, and nobody said no."""
    allowed = wanted and console.is_terminal and not console.is_dumb_terminal
    return allowed and cfg.merge(cfg.read_config(config_path())).animations


def fail(message: str) -> typer.Exit:
    make_console(stderr=True).print(message, style="error", markup=False, soft_wrap=True)
    return typer.Exit(2)


def warn(console: Console, message: str) -> None:
    console.print(safe_text(message, strip_colours=True), style="warning", markup=False)


def merge_settings(project: Mapping[str, Any], flags: Mapping[str, Any]) -> cfg.Settings:
    given = {k: v for k, v in flags.items() if v is not None}
    project = {k: v for k, v in project.items() if k != "disabled_tools"}  # only the user's own
    saved = (cfg.read_config(config_path()), project, cfg.env_config(os.environ))
    if any(layer.get("mode") == Mode.ADMIN for layer in saved):
        raise cfg.ConfigError(
            "Admin mode cannot be a setting, so that no file turns it on. Use `dalal --admin`."
        )
    return cfg.merge(*saved, given)


def project_trust() -> cfg.TrustStore:
    return cfg.TrustStore(cfg.user_config_dir() / "trust.json")


def server_trust() -> cfg.TrustStore:
    return cfg.TrustStore(cfg.user_config_dir() / "mcp-trust.json")


def all_skills(project: Project) -> tuple[list[Skill], list[str]]:
    """Project skills first, then the user's own."""
    from_project, problems = project.skills()
    from_user, more = find_skills(user_folders(cfg.user_config_dir(), Path.home()))
    skills = {s.name: s for s in [*from_user, *from_project]}
    return sorted(skills.values(), key=lambda s: s.name), problems + more


def all_recipes(project: Project) -> tuple[list[RecipeFile], list[str]]:
    """Project recipes first, then the user's own."""
    from_project, problems = project.recipes()
    from_user, more = find_recipes(cfg.user_config_dir() / "recipes")
    recipes = {f.recipe.name: f for f in [*from_user, *from_project]}
    return sorted(recipes.values(), key=lambda f: f.recipe.name), problems + more


def installed_plugins(console: Console) -> Plugins:
    """Load plugins. This comes first, because they can add providers."""
    disabled = cfg.read_config(config_path()).get("disabled_plugins") or []
    reserved = {*TOOL_NAMES, *(f"/{c.name}" for c in builtin_commands())}
    plugins = load_plugins(disabled=disabled, reserved=reserved)
    for status in plugins.statuses:
        if status.error is not None:
            warn(console, f"Plugin {status.name} was skipped: {status.error}")
    return plugins


# --- trust ---


async def accept_project(console: Console, folder: Path, ask: Prompts | None) -> Project:
    """The project's files if the user trusts them, otherwise an empty project.

    Without `ask` nobody can answer, so only files accepted earlier are used.
    """
    project = read_project(folder)
    for problem in project.problems:
        warn(console, problem)
    if not project or project_trust().is_trusted(folder, project.fingerprint):
        return project
    if ask is None:
        warn(
            console,
            "Ignoring this folder's settings, instructions, skills and recipes: not trusted yet.",
        )
        return Project(folder)

    lines = Text()
    for file in project.files:
        lines.append(f"{file.kind:<13}", "muted")
        lines.append(f"{safe_text(str(file.path))}  ({len(file.text)} characters)\n")
        if file.kind == "settings":
            lines.append(safe_text(file.text).rstrip() + "\n", "warning")
    lines.rstrip()
    console.print(Panel(lines, title="This folder has its own files for Dalal", title_align="left"))
    console.print(
        "They become instructions to the model. Settings can also turn off approvals or send "
        "your conversation to another server. Accept them only if you trust this folder.",
        style="warning",
    )
    while True:
        answer = await ask.select(
            "Use them?",
            [
                Choice("no", "No", "ignore them this time", key="n"),
                Choice("yes", "Yes", "and remember, until they change", key="y"),
                Choice("view", "View them first", key="v"),
            ],
            default="no",
        )
        if answer == "view":
            for file in project.files:
                console.print(Text(f"\n{safe_text(str(file.path))}", "primary"))
                console.print(Text(safe_text(file.text)))
        elif answer == "yes":
            project_trust().trust(folder, project.fingerprint)
            return project
        else:
            return Project(folder)


async def accept_servers(
    console: Console,
    folder: Path,
    settings: cfg.Settings,
    from_project: set[str],
    ask: Prompts | None,
) -> dict[str, cfg.ServerConfig]:
    """Servers that may start. Each one a project defines needs its own approval."""
    accepted: dict[str, cfg.ServerConfig] = {}
    for name, server in settings.extensions.items():
        if not server.enabled:
            continue
        if name not in from_project:
            accepted[name] = server
            continue
        # A project may not vouch for its own server.
        server = server.model_copy(update={"trusted": False})
        definition = server.model_dump_json()
        if not server_trust().is_trusted(folder / name, definition):
            if ask is None:
                warn(console, f"MCP server {name} not started: approve it in a chat first.")
                continue
            console.print(
                Panel(
                    Text(safe_text(describe_server(server))),
                    title=Text(f" This project wants to start the MCP server {name} "),
                    title_align="left",
                    border_style="warning",
                )
            )
            if not await confirm(ask, "Start it?", default=False):
                console.print(f"Not starting {name}.", style="muted", markup=False)
                continue
            server_trust().trust(folder / name, definition)
        accepted[name] = server
    return accepted


def describe_server(server: cfg.ServerConfig) -> str:
    """The exact command or address, before variables are filled in."""
    if isinstance(server, cfg.StdioServer):
        words = [server.command, *server.args]
        command = " ".join(f'"{w}"' if " " in w or not w else w for w in words)
        return "\n".join([command, *(f"{k}={v}" for k, v in server.env.items())])
    return "\n".join([server.url, *(f"{k}: {v}" for k, v in server.headers.items())])


# --- putting it together ---

_LOCAL = {"localhost", "127.0.0.1", "::1"}
"""Servers here seldom need a key, so nobody is asked to open a keyring for them."""


_NO_BROWSER = (
    "You can search the web but not open pages. If you need to, tell the user that /browser sets "
    "it up."
)


@dataclass
class Runtime:
    """What a chat or a headless run works with."""

    settings: cfg.Settings
    folder: Path
    system: str
    tools: list[ToolSource]
    skills: list[Skill]
    recipes: list[RecipeFile]
    plugins: Plugins
    mcp: McpManager
    redact: Redactor
    store: SessionStore
    make_provider: Callable[[cfg.Settings], ModelProvider]
    """Finds the key too, and raises ConfigError if there is none."""
    project_config: Mapping[str, Any]
    undo: UndoLog
    tools_off: set[str]
    """Built-in tools that the model does not get. A chat may change it."""
    about: About
    browser: BrowserTools
    web_tools: ToolSource
    """The one of `tools` that uses `browser`."""
    new_browser: Callable[[], BrowserTools]
    """Another browser, for a conversation that must not see the pages of this one."""
    guard: Guard
    security_log: SecurityLog

    async def close(self) -> None:
        try:
            await self.browser.browser.close()
        finally:
            await self.mcp.close()

    def save(self, session: Session, provider: str, model: str) -> None:
        info = SessionInfo(session.id, str(self.folder), provider, model)
        self.store.save(session, info)


async def prepare(
    console: Console,
    flags: Mapping[str, Any],
    *,
    ask: Prompts | None,
    plugins: Plugins,
    on_recipes: Callable[[list[RecipeFile]], None] = lambda recipes: None,
    configure: Callable[[], Awaitable[None]] | None = None,
    background: bool = False,
    keys: SecretStore | None = None,
    ask_key: Callable[[cfg.Settings], Awaitable[None]] | None = None,
    unlock: Callable[[cfg.Settings], Awaitable[None]] | None = None,
    wants_server: Callable[[str], bool] = lambda name: True,
    unattended: bool = False,
    remote: bool = False,
) -> Runtime:
    """With `background`, MCP servers go on starting after this returns.

    `ask_key` asks for a missing key and puts it in `keys`. `unlock` opens the system's keyring.
    `unattended` is for a scheduled task, where nobody can answer. `remote` is for chat apps, where
    somebody can, but not in this terminal.
    """
    store = keys or saved_keys()
    folder = Path.cwd().resolve()
    project = await accept_project(console, folder, ask)
    settings = merge_settings(project.config, flags)
    if (settings.provider is None or settings.model is None) and configure is not None:
        await configure()
        settings = merge_settings(project.config, flags)
    if settings.provider is None or settings.model is None:
        raise cfg.ConfigError("No provider and model are set. Run `dalal configure`.")

    settings.check_provider()

    redact = Redactor()
    with contextlib.suppress(SecretStoreError):  # told below, if a key from it is needed
        for secret in KeyFile(key_file_path()).read().values():
            redact.add(secret)
    redact.add(os.environ.get(SEARCH_KEY))
    hidden = {SEARCH_KEY, *cfg.read_connect(config_path()).variables()}
    for profile in cfg.read_profiles(config_path()).values():
        hidden |= secret_env_names(profile)

    def key_for(current: cfg.Settings) -> str | None:
        needed = key_env_name(current) and current.is_official_server and not current.key_optional
        try:
            api_key = find_api_key(current, os.environ, store)
        except SecretStoreError:
            if needed:
                raise
            api_key = None  # a model on this computer works without the keyring
        if api_key is None and needed:
            raise cfg.ConfigError(
                f"No API key found. Run `dalal configure` or set {key_env_name(current)}."
            )
        redact.add(api_key)
        hidden.update(secret_env_names(current))
        return api_key

    variable = key_env_name(settings)
    has_variable = bool(variable and os.environ.get(variable, "").strip())
    local = urlsplit(settings.effective_base_url).hostname in _LOCAL
    if unlock is not None and not has_variable and not local:
        await unlock(settings)
    if ask_key is not None and variable and not settings.key_optional:
        try:
            found = find_api_key(settings, os.environ, store)
        except SecretStoreError as exc:
            warn(console, str(exc))
            found = None
        if not found:
            await ask_key(settings)
    key_for(settings)  # before servers start, so that a missing key shows at once

    def make_provider(current: cfg.Settings) -> ModelProvider:
        current.check_provider()
        assert current.provider is not None and current.model is not None
        api_key = key_for(current)
        return provider_maker(plugins)(
            current.provider,
            model=current.model,
            api_key=api_key,
            base_url=current.effective_base_url,
            max_tokens=current.max_tokens,
            api=current.api,
        )

    skills, problems = all_skills(project)
    recipes, more = all_recipes(project)
    for problem in problems + more:
        warn(console, problem)
    on_recipes(recipes)  # before servers start, so that a mistake shows at once
    about = About(workspace_folder(), redact)
    try:
        wishes, known = about.instructions(), about.known()
        for name in about.too_long():
            warn(console, f"{about.path(name)} is long, so the model gets only a part of it.")
    except AboutError as exc:
        warn(console, str(exc))
        wishes, known = [], ""
    nobody = unattended or (ask is None and settings.mode is not Mode.AUTO and not remote)

    def new_browser() -> BrowserTools:
        return browser_tools(hidden=ask is None, unattended=nobody, hidden_env=hidden)

    web = new_browser()
    off: set[str] = set(settings.disabled_tools)
    can_open = web.browser.available or off & {"web_search", "web_open"}
    notes = [_NO_BROWSER] if web.on and not can_open else []
    if ask is not None and "remember" not in off:  # only a chat has this tool
        notes += [MEMORY_NOTE] if known else [MEMORY_NOTE, STRANGER_NOTE]
    if ask is not None or remote:
        if off:
            notes.append(OFF_NOTE.format(tools=", ".join(sorted(off))))
        notes.append(SCHEDULER_OFF_NOTE if "scheduler" in off else SCHEDULER_NOTE)
    if settings.mode is Mode.ADMIN:
        notes.append(ADMIN_NOTE)
    system = build_system_prompt(
        folder=folder,
        system=describe_system(),
        shell="" if "shell" in off else shell_label(find_shell()),
        instructions=[*wishes, *read_user_context(cfg.user_config_dir()), *project.context],
        skills=[(s.name, s.description) for s in skills],
        about_user=known,
        notes=notes,
    )

    from_project = set(project.config.get("extensions") or {})
    servers = await accept_servers(console, folder, settings, from_project, ask)
    servers = {name: server for name, server in servers.items() if wants_server(name)}
    mcp = McpManager(folder, os.environ, on_secret=redact.add)
    try:
        if background:
            mcp.begin(servers)
        else:
            await mcp.start(servers)
    except BaseException:
        await mcp.close()
        raise
    for status in [] if background else mcp.statuses():
        if status.error is not None:
            warn(console, f"MCP server {status.name} is not available: {redact(status.error)}")

    undo = UndoLog()
    builtin = builtin_tools(folder, hidden_env=hidden, undo=undo)
    web_tools = Switched(web, off)
    return Runtime(
        settings=settings,
        folder=folder,
        system=system,
        tools=[
            Switched(builtin, off),
            SkillTools(skills),
            web_tools,
            PluginTools(plugins.tools),
            mcp.tools(),
        ],
        skills=skills,
        recipes=recipes,
        plugins=plugins,
        mcp=mcp,
        redact=redact,
        store=session_store(redact),
        make_provider=make_provider,
        project_config={k: v for k, v in project.config.items() if k != "disabled_tools"},
        undo=undo,
        tools_off=off,
        about=about,
        browser=web,
        web_tools=web_tools,
        new_browser=new_browser,
        guard=set_guard(Guard(), cfg.read_security(config_path())),
        security_log=security_log(redact),
    )


def provider_maker(plugins: Plugins) -> Callable[..., ModelProvider]:
    """Like `create_provider`, but also knows the providers that plugins add."""

    def make(kind: str, **options: Any) -> ModelProvider:
        added = plugins.providers.get(kind)
        if added is None:
            return create_provider(kind, **options)
        options.pop("api", None)
        return added.factory(**options)

    return make
