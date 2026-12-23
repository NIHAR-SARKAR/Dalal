"""The built-in slash commands."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from rich.table import Table
from rich.text import Text

from dalal.cli.commands import CommandRegistry, Handler
from dalal.cli.commands.configure import (
    AUTO_WARNING,
    active_profile,
    configure,
    model_choices,
    switch_profile,
)
from dalal.cli.commands.doctor import Doctor
from dalal.cli.commands.scheduler import OPTIONS
from dalal.cli.commands.servers import manage_servers
from dalal.cli.prompts import Cancelled, Choice, confirm, split_words
from dalal.cli.render import safe_text
from dalal.cli.repl import Repl
from dalal.core.permissions import MODE_HELP, Mode
from dalal.core.ports import ModelInfo, ProviderError
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.plugins.loader import PluginCommand, Plugins
from dalal.recipes import Parameter, RecipeError, pick_recipe
from dalal.storage.config import read_profiles
from dalal.tools.workspace import Workspace

_REQUEST_CHARS = 60


def builtin_commands() -> CommandRegistry:
    registry = CommandRegistry()
    registry.add("help", "Show commands and keys", _help)
    registry.add("configure", "Change any setting: models, MCP servers, mode, colours", _configure)
    registry.add("profile", "Switch to a saved model: /profile [name]", _profile)
    registry.add("model", "Another model of the same service: /model [id]", _model)
    registry.add("mode", "Choose when to ask: /mode [name]", _mode)
    registry.add("tools", "List the tools", _tools)
    registry.add("mcp", "See, add, restart or switch MCP servers", _mcp)
    registry.add("skills", "List skills, or load one: /skills [name]", _skills)
    registry.add("recipe", "List recipes, or run one: /recipe [name] [key=value]", _recipe)
    registry.add("scheduler", "Plan tasks for later, and see them", _scheduler, OPTIONS)
    registry.add("compact", "Summarise the conversation to free up space", _compact)
    registry.add("undo", "Put back the files that the last request changed", _undo)
    registry.add("doctor", "Look for problems with the setup", _doctor)
    registry.add("status", "Show the current settings and token use", _status)
    registry.add("resume", "Go on with an earlier chat: /resume [id]", _resume)
    registry.add("clear", "Start a new conversation", _clear)
    registry.add("cls", "Clear the screen and keep the conversation", _cls)
    registry.add("theme", "Change colours: /theme [auto|dark|light]", _theme)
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
        ("@", "Attach a file: type part of its name, then Enter"),
        ("Alt+Enter", "New line (or Esc, then Enter)"),
        ("Esc, Ctrl+C", "Cancel the current turn"),
        ("Ctrl+D", "Leave"),
    ]
    repl.console.print(_rows(rows))


def _say(repl: Repl, text: str) -> None:
    repl.console.print(safe_text(text), style="muted", markup=False)


async def _scheduler(repl: Repl, rest: str) -> None:
    await repl.planner.command(rest)


async def _configure(repl: Repl, _: str) -> None:
    await configure(repl.setup)


async def _profile(repl: Repl, name: str) -> None:
    profiles = read_profiles(repl.setup.config_path)
    if not profiles:
        _say(repl, "No saved models yet. /configure saves each one you set up.")
    elif not name:
        await switch_profile(repl.setup)
    elif name in profiles:
        await repl.use(profiles[name].profile)
        _say(repl, f"Now using {name}: {repl.settings.model}, for this chat.")
    else:
        known = ", ".join(profiles)
        repl.console.print(
            safe_text(f"No saved model called {name}. There are: {known}."),
            style="error",
            markup=False,
        )


async def _model(repl: Repl, name: str) -> None:
    if not name:
        try:
            with repl.busy("Asking for the models"):
                models = await repl.provider.list_models()
        except ProviderError as exc:
            repl.console.print(
                f"{exc} Now using {repl.provider.model}. To change it: /model NAME",
                style="warning",
                markup=False,
            )
            return
        chosen = await repl.prompts.select(
            "Model",
            model_choices(models),
            default=next((m for m in models if m.id == repl.provider.model), None),
            search=True,
            other=ModelInfo,
        )
        await repl.setup.save(await repl.model_changes(chosen.id), f"Model: {chosen.id}")
        return
    await repl.use(await repl.model_changes(name))
    _say(repl, f"Model: {name}, for this chat.")


async def _mode(repl: Repl, name: str) -> None:
    if name:
        try:
            mode = Mode(name)
        except ValueError:
            known = ", ".join(MODE_HELP)
            repl.console.print(f"Unknown mode: {name}. Use {known}.", style="error", markup=False)
            return
        await repl.use({"mode": str(mode)})
        _say(repl, f"{mode}: {MODE_HELP[mode]}, for this chat.")
        return
    mode = await repl.prompts.select(
        "Permission mode",
        [Choice(m, str(m), text) for m, text in MODE_HELP.items()],
        default=repl.settings.mode,
    )
    if mode is Mode.AUTO:
        repl.setup.note(AUTO_WARNING, "warning")
    await repl.setup.save({"mode": str(mode)}, f"{mode}: {MODE_HELP[mode]}")


async def _tools(repl: Repl, _: str) -> None:
    with repl.busy("Starting MCP servers"):
        rows = [
            (spec.name, safe_text(f"[{spec.risk}] {spec.description}"))
            for source in repl.tools
            for spec in await source.list_tools()
            if spec.name not in (LOOK_UP, CALL)
        ]
        shown = {name for name, _ in rows}
        later = [
            (spec.name, safe_text(f"[{spec.risk}] {spec.description}"))
            for status in repl.mcp.statuses()
            for spec in await repl.mcp.tools_of(status.name)
            if spec.name not in shown
        ]
    repl.console.print(_rows(rows))
    if later:
        _say(repl, "\nThe model sees only the names of these, and looks up the rest when needed:")
        repl.console.print(_rows(later))


async def _mcp(repl: Repl, _: str) -> None:
    await manage_servers(repl.setup)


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
    except Cancelled:
        repl.console.print("Cancelled.", style="muted")
    else:
        await repl.send(text)


async def _fill_recipe(repl: Repl, rest: str) -> str:
    """The recipe's message, after asking for values that were not given."""
    try:
        name, *pairs = split_words(rest)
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
        title = safe_text(parameter.description or key)
        if parameter.choices:
            values[key] = await repl.prompts.select(
                title, [Choice(c, c) for c in parameter.choices]
            )
        else:
            values[key] = await repl.prompts.text(title, check=_value_problem(parameter))
    return recipe.render(values)


def _value_problem(parameter: Parameter) -> Callable[[str], str | None]:
    def check(answer: str) -> str | None:
        if not answer:
            return "Enter a value."
        try:
            parameter.convert(answer)
        except ValueError as exc:
            return safe_text(str(exc))
        return None

    return check


async def _undo(repl: Repl, _: str) -> None:
    turn = repl.undo.last()
    if turn is None:
        _say(repl, "Nothing to undo. This works for files that Dalal changed since it started.")
        return
    workspace = Workspace(repl.folder)
    names = {change.path: workspace.display(change.path) for change in turn.files.values()}
    request = " ".join(turn.request.split())
    _say(repl, f'Files changed by "{request[:_REQUEST_CHARS]}":')
    changed_since = []
    for change in turn.files.values():
        action = "delete, it was new" if change.before is None else "put back"
        style = "muted"
        if not change.is_as_left():
            changed_since.append(change)
            action, style = f"{action}, but it was changed again since", "warning"
        repl.console.print(Text(f"  {safe_text(names[change.path])}  {action}", style))
    if turn.other_tools:
        tools = safe_text(", ".join(turn.other_tools))
        repl.setup.note(f"It also used {tools}. What that changed is not undone.", "warning")
    as_left = [c for c in turn.files.values() if c not in changed_since]
    wanted = as_left if as_left and await confirm(repl.prompts, "Undo this?") else []
    if changed_since and (wanted or not as_left):
        which = ", ".join(safe_text(names[c.path]) for c in changed_since)
        if await confirm(
            repl.prompts,
            f"Also undo {which}?" if as_left else f"Undo {which}?",
            help="Later changes to it, by you or by a command, would be lost.",
            default=False,
        ):
            wanted = wanted + changed_since
    failed = repl.undo.undo(turn, wanted)
    for change, reason in failed:
        repl.setup.note(f"{names[change.path]}: {reason}", "error", repl.glyphs.cross)
    done = [names[c.path] for c in wanted if c not in [f for f, _ in failed]]
    if done:
        count = f"{len(done)} file{'' if len(done) == 1 else 's'}"
        repl.setup.note(f"Undid the changes to {count}.", "primary", repl.glyphs.tick)
        if turn.session == repl.session.id:
            repl.remark(
                "the user undid your changes to these files, so they are as before: "
                f"{', '.join(done)}."
            )


async def _compact(repl: Repl, _: str) -> None:
    await repl.compact()


async def _status(repl: Repl, _: str) -> None:
    total = repl.session.total_usage
    window = repl.settings.context_window
    profiles = read_profiles(repl.setup.config_path)
    repl.console.print(
        _rows(
            [
                ("saved as", active_profile(profiles, repl.settings) or "not saved"),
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


async def _resume(repl: Repl, session_id: str) -> None:
    if not session_id:
        chats = repl.saved_chats()
        if not chats:
            _say(repl, "No other saved chats for this folder.")
            return
        session_id = await repl.prompts.select(
            "Go on with which chat?",
            [
                Choice(c.id, c.title or c.id[:8], f"{_ago(time.time() - c.updated)}, {c.model}")
                for c in chats
            ],
            help="They are saved after every turn, and so is this one.",
            search=True,
        )
    repl.resume(session_id)


def _ago(seconds: float) -> str:
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {name}{'' if count == 1 else 's'} ago"
    return "just now"


async def _doctor(repl: Repl, _: str) -> None:
    await Doctor(repl.setup, repl.settings, repl.store, servers={}).run()


async def _clear(repl: Repl, _: str) -> None:
    repl.new_session()
    repl.console.print("Started a new conversation.", style="muted")


async def _cls(repl: Repl, _: str) -> None:
    repl.clear_screen()
    await repl.show_home()


async def _theme(repl: Repl, name: str) -> None:
    if not name:
        themes = [Choice(t, t) for t in ("auto", "dark", "light")]
        name = await repl.prompts.select("Colours", themes, default=repl.settings.theme)
        await repl.setup.save({"theme": name}, f"Theme: {name}")
        return
    if name not in {"auto", "dark", "light"}:
        repl.console.print("Use /theme auto, /theme dark or /theme light.", style="warning")
        return
    await repl.use({"theme": name})
    _say(repl, f"Theme: {name}, for this chat.")


async def _exit(repl: Repl, _: str) -> None:
    repl.leaving = True
