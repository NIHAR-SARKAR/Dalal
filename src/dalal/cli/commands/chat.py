"""The built-in slash commands."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from rich.table import Table
from rich.text import Text

from dalal.cli.commands import CommandRegistry, Handler
from dalal.cli.commands.about import OPTIONS as ABOUT_OPTIONS
from dalal.cli.commands.about import profile
from dalal.cli.commands.admin import OPTIONS as ADMIN_OPTIONS
from dalal.cli.commands.admin import admin, turn_on
from dalal.cli.commands.browser import OPTIONS as BROWSER_OPTIONS
from dalal.cli.commands.browser import browser
from dalal.cli.commands.configure import (
    AUTO_WARNING,
    TOKENS,
    TOOL_OPTIONS,
    TOOLS,
    active_profile,
    ask_tokens,
    choose_tools,
    model_choices,
    profile_choices,
)
from dalal.cli.commands.doctor import Doctor
from dalal.cli.commands.research import OPTIONS as RESEARCH_OPTIONS
from dalal.cli.commands.scheduler import OPTIONS
from dalal.cli.commands.security import OPTIONS as SECURITY
from dalal.cli.commands.security import level_name, security
from dalal.cli.commands.servers import manage_servers
from dalal.cli.commands.settings import configure
from dalal.cli.prompts import Cancelled, Choice, confirm, split_words
from dalal.cli.render import safe_text
from dalal.cli.repl import Repl
from dalal.core.permissions import MODE_HELP, Mode
from dalal.core.ports import ModelInfo, ProviderError
from dalal.mcp.lookup import CALL, LOOK_UP
from dalal.plugins.loader import PluginCommand, Plugins
from dalal.recipes import Parameter, RecipeError, pick_recipe
from dalal.storage.config import read_profiles
from dalal.tools.on_demand import ON_DEMAND
from dalal.tools.workspace import Workspace

_REQUEST_CHARS = 60


def builtin_commands() -> CommandRegistry:
    registry = CommandRegistry()
    registry.add("help", "Show commands and keys", _help)
    registry.add("configure", "Change any setting: models, MCP servers, mode, colours", _configure)
    registry.add("settings", "The same as /configure", _configure)
    registry.add("profile", "What Dalal knows about you, and how it talks", _profile, ABOUT_OPTIONS)
    registry.add("browser", "Search the web, sign in, or turn it off", _browser, BROWSER_OPTIONS)
    registry.add("model", "Another model, or a saved one: /model [name]", _model)
    registry.add("mode", "Choose when to ask: /mode [name]", _mode)
    registry.add("admin", "Run everything: /admin [on|off|list|forget]", admin, ADMIN_OPTIONS)
    registry.add("security", "The check for attacks: on, off, log, try", security, SECURITY)
    registry.add("tools", "List the tools, or turn built-in ones on or off", _tools, TOOL_OPTIONS)
    registry.add("mcp", "See, add, restart or switch MCP servers", _mcp)
    registry.add("skills", "List skills, or load one: /skills [name]", _skills)
    registry.add("recipe", "List recipes, or run one: /recipe [name] [key=value]", _recipe)
    registry.add("research", "Research a topic, with a report", _research, RESEARCH_OPTIONS)
    registry.add("scheduler", "Plan tasks for later, and see them", _scheduler, OPTIONS)
    registry.add("compact", "Summarise the conversation to free up space", _compact)
    registry.add("undo", "Put back the files that the last request changed", _undo)
    registry.add("doctor", "Look for problems with the setup", _doctor)
    registry.add("status", "Show the current settings and token use", _status)
    registry.add("resume", "Go on with an earlier chat: /resume [id]", _resume)
    registry.add("clear", "Start a new conversation", _clear)
    registry.add("cls", "Clear the screen and keep the conversation", _cls)
    registry.add("tokens", "Tell the model less about its tools: /tokens [low]", _tokens, TOKENS)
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
            repl.show(safe_text(message), "error")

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
    repl.show(_rows(rows))


def _say(repl: Repl, text: str) -> None:
    repl.show(safe_text(text), "muted")


async def _scheduler(repl: Repl, rest: str) -> None:
    await repl.planner.command(rest)


async def _research(repl: Repl, rest: str) -> None:
    await repl.desk.command(rest)


async def _configure(repl: Repl, _: str) -> None:
    await configure(repl.setup, repl.about, repl.browser)


async def _profile(repl: Repl, rest: str) -> None:
    if rest in read_profiles(repl.setup.config_path):
        _say(repl, f"/profile is about you now. For a saved model, use /model {rest}.")
        return
    await profile(repl.setup, repl.about, rest)


async def _browser(repl: Repl, rest: str) -> None:
    if repl.browser is not None:
        await browser(repl.setup, repl.browser, rest)


async def _model(repl: Repl, name: str) -> None:
    """A saved model, or another one of the same service."""
    profiles = read_profiles(repl.setup.config_path)
    if name in profiles:
        await repl.use(profiles[name].profile)
        _say(repl, f"Now using {name}: {repl.settings.model}, for this chat.")
        return
    if name:
        await repl.use(await repl.model_changes(name))
        _say(repl, f"Model: {name}, for this chat.")
        return
    models: list[ModelInfo] = []
    try:
        with repl.busy("Asking for the models"):
            models = await repl.provider.list_models()
    except ProviderError as exc:
        text = f"{exc} Now using {repl.provider.model}. To change it: /model NAME"
        repl.show(text, "warning")
    active = active_profile(profiles, repl.settings)
    saved = profile_choices(profiles)
    if not models and not saved:
        return
    choices: list[Choice[str | ModelInfo]] = [
        Choice(c.value, c.label, f"{'in use' if c.value == active else 'saved'}: {c.hint}")
        for c in saved
    ]
    choices += [Choice(c.value, c.label, c.hint) for c in model_choices(models)]
    chosen = await repl.prompts.select(
        "Model",
        choices,
        default=next((m for m in models if m.id == repl.provider.model), None),
        search=True,
        other=ModelInfo,
    )
    if isinstance(chosen, str):
        await repl.setup.save(profiles[chosen].profile, f"Now using {chosen}")
        return
    await repl.setup.save(await repl.model_changes(chosen.id), f"Model: {chosen.id}")


async def _mode(repl: Repl, name: str) -> None:
    if name:
        try:
            mode = Mode(name)
        except ValueError:
            known = ", ".join(MODE_HELP)
            repl.show(f"Unknown mode: {name}. Use {known}.", "error")
            return
        if mode is Mode.ADMIN:
            await turn_on(repl)
            return
        await repl.use({"mode": str(mode)})
        _say(repl, f"{mode}: {MODE_HELP[mode]}, for this chat.")
        return
    mode = await repl.prompts.select(
        "Permission mode",
        [Choice(m, str(m), text) for m, text in MODE_HELP.items()],
        default=repl.settings.mode,
    )
    if mode is Mode.ADMIN:  # never saved
        await turn_on(repl)
        return
    if mode is Mode.AUTO:
        repl.setup.note(AUTO_WARNING, "warning")
    await repl.setup.save({"mode": str(mode)}, f"{mode}: {MODE_HELP[mode]}")


async def _tools(repl: Repl, rest: str) -> None:
    word, *names = rest.replace(",", " ").split() or [""]
    if word == "choose":
        await choose_tools(repl.setup)
        return
    if word:
        await _switch_tools(repl, word, names)
        return
    with repl.busy("Starting MCP servers"):
        known = [
            (spec.name, safe_text(f"[{spec.risk}] {spec.description}"))
            for source in repl.tools
            for spec in await source.list_tools()
            if spec.name not in (LOOK_UP, CALL)
        ]
        shown = {name for name, _ in known}
        rows = [row for row in known if row[0] not in ON_DEMAND]
        later = [row for row in known if row[0] in ON_DEMAND]
        later += [
            (spec.name, safe_text(f"[{spec.risk}] {spec.description}"))
            for status in repl.mcp.statuses()
            for spec in await repl.mcp.tools_of(status.name)
            if spec.name not in shown
        ]
    repl.show(_rows(rows))
    if off := repl.settings.disabled_tools:
        _say(repl, f"\nTurned off: {', '.join(sorted(off))}. /tools on NAME turns one on.")
    if later:
        _say(repl, "\nThe model sees only the names of these, and looks up the rest when needed:")
        repl.show(_rows(later))


async def _switch_tools(repl: Repl, word: str, names: list[str]) -> None:
    unknown = [name for name in names if name not in TOOLS]
    if word not in {"on", "off"} or not names or unknown:
        what = f"There is no built-in tool {safe_text(unknown[0])}. " if unknown else ""
        known = ", ".join(TOOLS)
        repl.show(f"{what}Use /tools off NAME, /tools on NAME or /tools choose: {known}", "warning")
        return
    off: set[str] = set(repl.settings.disabled_tools)
    off = off | set(names) if word == "off" else off - set(names)
    await repl.use({"disabled_tools": sorted(off)})
    _say(repl, f"{', '.join(names)}: {word}, for this chat. /tools choose can keep it.")


async def _mcp(repl: Repl, _: str) -> None:
    await manage_servers(repl.setup)


async def _skills(repl: Repl, name: str) -> None:
    if name:
        if repl.load_skill(name):
            message, style = f"{name} goes with your next message.", "muted"
        else:
            message, style = f"No skill called {safe_text(name)}.", "error"
        repl.show(message, style)
    elif repl.skills:
        rows = [(s.name, safe_text(s.description)) for s in repl.skills.values()]
        repl.show(_rows(rows))
    else:
        repl.show("No skills found.", "muted")


async def _recipe(repl: Repl, rest: str) -> None:
    if not rest:
        rows = [(f.recipe.name, safe_text(f.recipe.description)) for f in repl.recipes]
        if rows:
            repl.show(_rows(rows))
        else:
            repl.show("No recipes found.", "muted")
        return
    try:
        text = await _fill_recipe(repl, rest)
    except RecipeError as exc:
        repl.show(safe_text(str(exc)), "error")
    except Cancelled:
        repl.show("Cancelled.", "muted")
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
        repl.show(Text(f"  {safe_text(names[change.path])}  {action}", style), style)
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
    guard = repl.agent.guard
    profiles = read_profiles(repl.setup.config_path)
    repl.show(
        _rows(
            [
                ("saved as", active_profile(profiles, repl.settings) or "not saved"),
                ("provider", str(repl.settings.provider)),
                ("server", repl.settings.effective_base_url),
                ("model", repl.provider.model),
                ("mode", str(repl.agent.policy.mode)),
                ("token use", repl.settings.tokens),
                ("tools off", ", ".join(sorted(repl.settings.disabled_tools)) or "none"),
                ("security", level_name(guard.threshold) if guard.enabled else "check is off"),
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
    await Doctor(repl.setup, repl.settings, repl.store, servers={}, web=repl.browser).run()


async def _clear(repl: Repl, _: str) -> None:
    repl.new_session()
    repl.show("Started a new conversation.", "muted")


async def _cls(repl: Repl, _: str) -> None:
    repl.clear_screen()
    await repl.show_home()


async def _tokens(repl: Repl, name: str) -> None:
    if not name:
        name = await ask_tokens(repl.setup)
        await repl.setup.save({"tokens": name}, f"Token use: {name}")
        return
    if name not in TOKENS:
        repl.show("Use /tokens normal or /tokens low.", "warning")
        return
    await repl.use({"tokens": name})
    _say(repl, f"Token use: {name}, for this chat.")


async def _theme(repl: Repl, name: str) -> None:
    if not name:
        themes = [Choice(t, t) for t in ("auto", "dark", "light")]
        name = await repl.prompts.select("Colours", themes, default=repl.settings.theme)
        await repl.setup.save({"theme": name}, f"Theme: {name}")
        return
    if name not in {"auto", "dark", "light"}:
        repl.show("Use /theme auto, /theme dark or /theme light.", "warning")
        return
    await repl.use({"theme": name})
    _say(repl, f"Theme: {name}, for this chat.")


async def _exit(repl: Repl, _: str) -> None:
    repl.leaving = True
