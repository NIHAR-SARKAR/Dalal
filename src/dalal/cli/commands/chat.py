"""The built-in slash commands."""

from __future__ import annotations

import shlex
from pathlib import Path

from rich.table import Table
from rich.text import Text

from dalal.cli.commands import CommandRegistry, Handler
from dalal.cli.render import safe_text
from dalal.cli.repl import Repl
from dalal.core.permissions import Mode
from dalal.core.ports import ProviderError
from dalal.plugins.loader import PluginCommand, Plugins
from dalal.recipes import RecipeError, pick_recipe

_MODES = {
    Mode.AUTO: "run everything; still ask outside the working folder",
    Mode.APPROVE: "ask before every tool",
    Mode.SMART: "read freely; ask before writing or running commands",
    Mode.CHAT: "no tools",
}


def builtin_commands() -> CommandRegistry:
    registry = CommandRegistry()
    registry.add("help", "Show commands and keys", _help)
    registry.add("model", "Show or change the model: /model [id]", _model)
    registry.add("mode", "Show or change the permission mode: /mode [name]", _mode)
    registry.add("tools", "List the tools", _tools)
    registry.add("mcp", "Show the MCP servers", _mcp)
    registry.add("skills", "List skills, or load one: /skills [name]", _skills)
    registry.add("recipe", "List recipes, or run one: /recipe [name] [key=value]", _recipe)
    registry.add("compact", "Summarise the conversation to free up space", _compact)
    registry.add("status", "Show the current settings and token use", _status)
    registry.add("clear", "Start a new conversation", _clear)
    registry.add("theme", "Change colours: /theme auto|dark|light", _theme)
    registry.add("exit", "Leave", _exit)
    return registry


class _Context:
    """Implements CommandContext, so that plugins do not depend on the REPL itself."""

    def __init__(self, repl: Repl) -> None:
        self._repl = repl

    @property
    def folder(self) -> Path:
        return self._repl.folder

    def print(self, text: str) -> None:
        self._repl.console.print(safe_text(text), markup=False)

    async def send(self, message: str) -> None:
        await self._repl.send(message)


def add_plugin_commands(registry: CommandRegistry, plugins: Plugins) -> None:
    for command in plugins.commands.values():
        registry.add(command.name, command.help, _plugin_handler(command))


def _plugin_handler(command: PluginCommand) -> Handler:
    async def run(repl: Repl, rest: str) -> None:
        try:
            await command.handler(_Context(repl), rest)
        except Exception as exc:
            message = f"Plugin {command.plugin} failed: {type(exc).__name__}: {exc}"
            repl.console.print(safe_text(message), style="error", markup=False)

    return run


def _rows(rows: list[tuple[str, str]]) -> Table:
    table = Table.grid(padding=(0, 2))
    for name, text in rows:
        table.add_row(Text(name, "primary"), Text(text))
    return table


async def _help(repl: Repl, _: str) -> None:
    rows = [(f"/{c.name}", c.help) for c in repl.commands]
    rows += [
        ("Enter", "Send"),
        ("Alt+Enter", "New line (or Esc, then Enter)"),
        ("Esc, Ctrl+C", "Cancel the current turn"),
        ("Ctrl+D", "Leave"),
    ]
    repl.console.print(_rows(rows))


async def _model(repl: Repl, name: str) -> None:
    if name:
        await repl.change_model(name)
        repl.console.print(f"Model: {name}", style="muted", markup=False)
        return
    repl.console.print(f"Model: {repl.provider.model}", markup=False)
    try:
        models = await repl.provider.list_models()
    except ProviderError as exc:
        repl.console.print(f"Could not list models: {exc}", style="warning", markup=False)
        return
    for model in models:
        repl.console.print(f"  {model.id}", style="muted", markup=False)


async def _mode(repl: Repl, name: str) -> None:
    if name:
        try:
            repl.agent.policy.mode = Mode(name)
        except ValueError:
            repl.console.print(f"Unknown mode: {name}", style="error", markup=False)
    current = repl.agent.policy.mode
    marks = {True: "*", False: " "}
    repl.console.print(_rows([(f"{marks[m is current]} {m}", text) for m, text in _MODES.items()]))


async def _tools(repl: Repl, _: str) -> None:
    rows = [
        (spec.name, safe_text(f"[{spec.risk}] {spec.description}"))
        for source in repl.tools
        for spec in await source.list_tools()
    ]
    repl.console.print(_rows(rows))


async def _mcp(repl: Repl, _: str) -> None:
    rows = [
        (s.name, s.error if s.error is not None else f"{s.tools} tools")
        for s in repl.mcp_statuses()
    ]
    if rows:
        repl.console.print(_rows([(n, safe_text(t, strip_colours=True)) for n, t in rows]))
    else:
        repl.console.print("No MCP servers. Add one with `dalal mcp add`.", style="muted")


async def _skills(repl: Repl, name: str) -> None:
    if name:
        if repl.load_skill(name):
            message, style = f"{name} goes with your next message.", "muted"
        else:
            message, style = f"No skill called {safe_text(name)}.", "error"
        repl.console.print(message, style=style, markup=False)
    elif repl.skills:
        rows = [(s.name, safe_text(s.description)) for s in repl.skills.values()]
        repl.console.print(_rows(rows))
    else:
        repl.console.print("No skills found.", style="muted")


async def _recipe(repl: Repl, rest: str) -> None:
    if not rest:
        rows = [(f.recipe.name, safe_text(f.recipe.description)) for f in repl.recipes]
        if rows:
            repl.console.print(_rows(rows))
        else:
            repl.console.print("No recipes found.", style="muted")
        return
    try:
        text = await _fill_recipe(repl, rest)
    except RecipeError as exc:
        repl.console.print(safe_text(str(exc)), style="error", markup=False)
    except (KeyboardInterrupt, EOFError):
        repl.console.print("Cancelled.", style="muted")
    else:
        await repl.send(text)


async def _fill_recipe(repl: Repl, rest: str) -> str:
    """The recipe's message, after asking for values that were not given."""
    words = shlex.shlex(rest, posix=True, punctuation_chars=False)
    words.whitespace_split = True
    words.commenters = ""
    words.escape = ""  # keep the backslashes in Windows paths
    try:
        name, *pairs = list(words)
    except ValueError as exc:
        raise RecipeError("a quote is not closed") from exc
    recipe = pick_recipe(name, repl.recipes, repl.folder).recipe
    values: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator:
            raise RecipeError(f"write parameters as name=value, not {pair}")
        values[key] = value
    for key in recipe.missing(values):
        parameter = recipe.parameters[key]
        hint = f" ({'/'.join(parameter.choices)})" if parameter.choices else ""
        question = safe_text(f"{parameter.description or key}{hint}: ")
        while key not in values:
            answer = await repl.ask_line(question)
            try:
                parameter.convert(answer)
            except ValueError as exc:
                repl.console.print(safe_text(f"{key}: {exc}"), style="warning", markup=False)
            else:
                if answer.strip():
                    values[key] = answer
    return recipe.render(values)


async def _compact(repl: Repl, _: str) -> None:
    await repl.compact()


async def _status(repl: Repl, _: str) -> None:
    total = repl.session.total_usage
    window = repl.settings.context_window
    repl.console.print(
        _rows(
            [
                ("provider", str(repl.settings.provider)),
                ("server", repl.settings.effective_base_url),
                ("model", repl.provider.model),
                ("mode", str(repl.agent.policy.mode)),
                ("folder", str(repl.folder)),
                ("context", f"{repl.context_label()} of {window or 'an unknown limit'}"),
                (
                    "tokens",
                    f"{total.input_tokens} in, {total.output_tokens} out, "
                    f"{total.cache_read_tokens} from cache",
                ),
            ]
        )
    )


async def _clear(repl: Repl, _: str) -> None:
    repl.new_session()
    repl.console.print("Started a new conversation.", style="muted")


async def _theme(repl: Repl, name: str) -> None:
    if name not in {"auto", "dark", "light"}:
        repl.console.print("Use /theme auto, /theme dark or /theme light.", style="warning")
        return
    repl.set_theme(name)
    repl.console.print(f"Theme: {name}", style="primary")


async def _exit(repl: Repl, _: str) -> None:
    repl.leaving = True
