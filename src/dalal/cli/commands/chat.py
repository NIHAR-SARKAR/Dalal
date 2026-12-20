"""The built-in slash commands."""

from __future__ import annotations

from rich.table import Table
from rich.text import Text

from dalal.cli.commands import CommandRegistry
from dalal.cli.repl import Repl
from dalal.core.permissions import Mode
from dalal.core.ports import ProviderError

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
    registry.add("status", "Show the current settings and token use", _status)
    registry.add("clear", "Start a new conversation", _clear)
    registry.add("theme", "Change colours: /theme auto|dark|light", _theme)
    registry.add("exit", "Leave", _exit)
    return registry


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
        (spec.name, f"[{spec.risk}] {spec.description}")
        for source in repl.tools
        for spec in await source.list_tools()
    ]
    repl.console.print(_rows(rows))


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
