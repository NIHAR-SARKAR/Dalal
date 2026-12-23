"""The `mcp`, `skills`, `recipe` and `plugins` commands, and `session list` and `export`."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from dalal.cli.render import safe_text
from dalal.cli.startup import (
    all_recipes,
    all_skills,
    config_path,
    describe_server,
    fail,
    installed_plugins,
    make_console,
    project_trust,
    session_store,
    warn,
)
from dalal.plugins.loader import plugins_available
from dalal.recipes import RecipeError, pick_recipe
from dalal.storage import config as cfg
from dalal.storage.project import Project, read_project
from dalal.storage.sessions import SessionError, export_markdown

mcp_app = typer.Typer(help="Manage MCP servers in your own configuration.", no_args_is_help=True)
skills_app = typer.Typer(help="Work with skills.", no_args_is_help=True)
recipe_app = typer.Typer(help="Work with recipes: saved requests.", no_args_is_help=True)
plugins_app = typer.Typer(help="Work with plugins.", no_args_is_help=True)
session_app = typer.Typer(help="List, resume or export saved chats.", no_args_is_help=True)


def _table(*rows: tuple[str, ...]) -> Table:
    table = Table.grid(padding=(0, 2))
    for first, *rest in rows:
        table.add_row(Text(safe_text(first), "primary"), *(Text(safe_text(c)) for c in rest))
    return table


# --- mcp ---


def parse_pairs(values: list[str], option: str) -> dict[str, str]:
    pairs = {}
    for value in values:
        name, separator, text = value.partition("=")
        if not separator or not name:
            raise fail(f"{option} needs NAME=VALUE, not {value.partition('=')[0]!r}")
        pairs[name] = text
    return pairs


@mcp_app.command("add")
def mcp_add(
    name: Annotated[str | None, typer.Argument(help="Leave everything out to be asked.")] = None,
    command: Annotated[
        list[str] | None, typer.Argument(help="After --, the command and its arguments.")
    ] = None,
    url: Annotated[str | None, typer.Option(help="Address of an HTTP server.")] = None,
    env: Annotated[list[str] | None, typer.Option(help="NAME=VALUE for the command.")] = None,
    header: Annotated[list[str] | None, typer.Option(help="NAME=VALUE for the address.")] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to start, and per call.")] = 60,
    trusted: Annotated[
        bool, typer.Option("--trusted", help="Run tools it marks read-only without asking.")
    ] = False,
) -> None:
    """Add a server: `dalal mcp add NAME -- COMMAND ARGS` or `--url ADDRESS`."""
    if name is None:
        from dalal.cli.app import add_server_by_questions

        add_server_by_questions()
        return
    if bool(command) == bool(url):
        raise fail("Give either a command after -- or --url.")
    server: dict[str, Any]
    if command:
        if header:
            raise fail("--header is for servers with --url.")
        variables = parse_pairs(env or [], "--env")
        server = {"type": "stdio", "command": command[0], "args": command[1:], "env": variables}
    else:
        if env:
            raise fail("--env is for servers with a command.")
        variables = parse_pairs(header or [], "--header")
        server = {"type": "http", "url": url, "headers": variables}
    server |= {"timeout": timeout, "trusted": trusted}
    try:
        servers = cfg.read_config(config_path()).get("extensions") or {}
        if name in servers:
            raise fail(f"{name} already exists. Remove it first: dalal mcp remove {name}")
        cfg.save_user_config(config_path(), {"extensions": {**servers, name: server}})
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    console = make_console()
    console.print(f"Added {name}. It starts with the next chat.", style="primary", markup=False)
    if any(value and "${" not in value for value in variables.values()):
        warn(
            console,
            f"Its values are stored as plain text in {config_path()}. For secrets, store "
            "${NAME} instead and set that environment variable.",
        )


@mcp_app.command("remove")
def mcp_remove(name: str) -> None:
    """Remove a server from your configuration."""
    try:
        servers = dict(cfg.read_config(config_path()).get("extensions") or {})
        if servers.pop(name, None) is None:
            raise fail(f"There is no server called {name} in {config_path()}")
        cfg.save_user_config(config_path(), {"extensions": servers or None})
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    make_console().print(f"Removed {name}.", style="primary", markup=False)


@mcp_app.command("list")
def mcp_list() -> None:
    """List configured servers without starting them."""
    try:
        mine = cfg.merge(cfg.read_config(config_path())).extensions
        theirs = cfg.merge(_trusted_project().config).extensions
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    rows = []
    for source, servers in (("user", mine), ("project", theirs)):
        for name, server in servers.items():
            state = "on" if server.enabled else "off"
            # Values may be secrets, so show only the first line: the command or address.
            rows.append((name, source, state, describe_server(server).split("\n")[0]))
    console = make_console()
    console.print(_table(*rows) if rows else "No MCP servers. Add one with `dalal mcp add`.")


def _trusted_project() -> Project:
    folder = Path.cwd().resolve()
    project = read_project(folder)
    if project and not project_trust().is_trusted(folder, project.fingerprint):
        warn(
            make_console(stderr=True), "This folder is not trusted yet, so its files are left out."
        )
        return Project(folder)
    return project


# --- skills ---


@skills_app.command("list")
def skills_list() -> None:
    """List the skills available in this folder."""
    try:
        skills, problems = all_skills(_trusted_project())
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    console = make_console()
    rows = [(s.name, s.description, str(s.folder)) for s in skills]
    console.print(_table(*rows) if rows else "No skills found.")
    for problem in problems:
        warn(console, problem)


# --- recipes ---


@recipe_app.command("list")
def recipe_list() -> None:
    """List the recipes available in this folder."""
    try:
        recipes, problems = all_recipes(_trusted_project())
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    console = make_console()
    rows = [(f.recipe.name, f.recipe.description, str(f.path)) for f in recipes]
    console.print(_table(*rows) if rows else "No recipes found.")
    for problem in problems:
        warn(console, problem)


@recipe_app.command("show")
def recipe_show(name: Annotated[str, typer.Argument(help="Name or .yaml file.")]) -> None:
    """Print a recipe, to read it before you run it."""
    try:
        recipes, _ = all_recipes(_trusted_project())
        file = pick_recipe(name, recipes, Path.cwd())
    except (cfg.ConfigError, RecipeError) as exc:
        raise fail(str(exc)) from exc
    typer.echo(safe_text(file.text))


# --- plugins ---


@plugins_app.command("list")
def plugins_list() -> None:
    """List installed plugins and what they add."""
    console = make_console()
    if not plugins_available():
        console.print(
            "This packaged program cannot use plugins. For plugins, install dalal with "
            "`uv tool install dalal-agent --with PLUGIN`."
        )
        return
    try:
        statuses = installed_plugins(make_console(stderr=True)).statuses
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    rows = []
    for status in statuses:
        state = "off" if status.disabled else "failed" if status.error is not None else "on"
        rows.append((status.name, state, status.package, ", ".join(status.adds)))
    console.print(_table(*rows) if rows else "No plugins installed.")


# --- sessions ---


@session_app.command("list")
def session_list(
    everywhere: Annotated[bool, typer.Option("--all", help="Include other folders.")] = False,
) -> None:
    """List saved chats, newest first."""
    folder = Path.cwd().resolve()
    try:
        found = session_store().list(None if everywhere else folder)
    except SessionError as exc:
        raise fail(str(exc)) from exc
    rows = []
    for info in found:
        when = datetime.fromtimestamp(info.updated).strftime("%Y-%m-%d %H:%M")
        rows.append((info.id[:8], when, info.title, *([info.folder] if everywhere else [])))
    make_console().print(_table(*rows) if rows else "No saved chats for this folder.")


@session_app.command("export")
def session_export(
    session_id: str,
    as_json: Annotated[bool, typer.Option("--json", help="JSON instead of Markdown.")] = False,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="File to create.")] = None,
) -> None:
    """Write a saved chat as Markdown."""
    try:
        session, info = session_store().load(session_id)
    except SessionError as exc:
        raise fail(str(exc)) from exc
    if as_json:
        messages = [m.model_dump_json() for m in session.messages]
        text = "[\n" + ",\n".join(messages) + "\n]\n"
    else:
        text = export_markdown(session, info)
    if output is None:
        if sys.stdout.isatty():
            text = safe_text(text)
        typer.echo(text, nl=False)
        return
    try:
        with output.open("x", encoding="utf-8") as file:
            file.write(text)
    except FileExistsError as exc:
        raise fail(f"{output} already exists.") from exc
    except OSError as exc:
        raise fail(f"Cannot write {output}: {exc}") from exc
