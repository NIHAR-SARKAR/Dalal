"""`dalal research`: researches without a chat."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Literal

import typer

from dalal.cli.commands.research import Engine, ResearchDesk, research_web
from dalal.cli.prompts import Cancelled, TerminalPrompts
from dalal.cli.startup import (
    Runtime,
    config_path,
    fail,
    installed_plugins,
    make_console,
    prepare,
    reports_folder,
    research_store,
)
from dalal.cli.theme import pick_glyphs, pick_palette
from dalal.providers import ModelProvider
from dalal.research.model import MAX_ROUNDS, MAX_WORDS, MIN_WORDS, ResearchError
from dalal.storage import config as cfg
from dalal.storage.secrets import Redactor, SecretStoreError

research_app = typer.Typer(help="Research a topic on the web, with a report and its sources.")

Name = Annotated[str, typer.Argument(help="Its id, or a part of its topic.")]
Rounds = Annotated[int | None, typer.Option("--rounds", "-r", min=1, max=MAX_ROUNDS)]
Words = Annotated[int | None, typer.Option("--words", "-w", min=MIN_WORDS, max=MAX_WORDS)]
FormatOption = Annotated[Literal["md", "txt"] | None, typer.Option("--format", "-f")]
NoAnim = Annotated[bool, typer.Option("--no-anim", help="Turn animation off.")]


@research_app.callback(invoke_without_command=True)
def research(context: typer.Context, no_anim: NoAnim = False) -> None:
    """Without a command: a menu to start, read and manage researches."""
    if context.invoked_subcommand is None:
        _need_terminal()
        _with_desk(lambda desk: desk.menu(), animate=not no_anim)


@research_app.command("start")
def start(
    topic: Annotated[list[str], typer.Argument(help="What to research.")],
    about: Annotated[
        str, typer.Option("--about", "-a", help="What exactly you want to know.")
    ] = "",
    rounds: Rounds = None,
    words: Words = None,
    format: FormatOption = None,
    no_anim: NoAnim = False,
) -> None:
    """Research a topic at once, without questions. Good for scripts too."""

    async def work(desk: ResearchDesk) -> None:
        changes = {"rounds": rounds, "words": words, "format": format}
        await _finish(desk, desk.add(" ".join(topic), about, changes).id)

    _with_desk(work, animate=not no_anim)


@research_app.command("resume")
def resume(name: Name, no_anim: NoAnim = False) -> None:
    """Go on with one that was stopped or failed."""

    async def work(desk: ResearchDesk) -> None:
        await _finish(desk, research_store().find(name).id)

    _with_desk(work, animate=not no_anim)


@research_app.command("list")
def list_researches(
    archived: Annotated[bool, typer.Option("--archived", help="Show the archive.")] = False,
) -> None:
    """List your researches."""
    _with_desk(_quiet(lambda desk: desk.show_list(archived=archived)), animate=False)


@research_app.command("show")
def show(name: Name) -> None:
    """Read the report of one."""
    _with_desk(_quiet(lambda d: d.show_report(research_store().find(name))), animate=False)


@research_app.command("log")
def log(name: Name) -> None:
    """Every search, page and check of one."""
    _with_desk(_quiet(lambda d: d.show_log(research_store().find(name))), animate=False)


@research_app.command("export")
def export(
    name: Name,
    format: FormatOption = None,
    words: Words = None,
    to: Annotated[Path | None, typer.Option("--to", help="A folder, or a new file.")] = None,
) -> None:
    """Save the report again, in another format or shorter. Needs no model."""

    def work(desk: ResearchDesk) -> None:
        found = research_store().find(name)
        path = desk.write(found, format or found.plan.format, words=words, to=to)
        typer.echo(str(path))

    _with_desk(_quiet(work), animate=False)


@research_app.command("archive")
def archive(
    name: Name,
    back: Annotated[bool, typer.Option("--undo", help="Take it out again.")] = False,
) -> None:
    """Put one in the archive."""

    def work(desk: ResearchDesk) -> None:
        store = research_store()
        store.archive(store.find(name).id, not back)
        typer.echo("Out of the archive." if back else "Archived.")

    _with_desk(_quiet(work), animate=False)


@research_app.command("delete")
def delete(
    name: Name,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete one for good, with the reports in Dalal's folder."""

    def work(desk: ResearchDesk) -> None:
        found = research_store().find(name)
        files = desk.own_files(found)
        if not yes:
            _need_terminal()
            typer.echo("\n".join([found.topic, *map(str, files)]))
            typer.confirm("Delete this for good?", abort=True)
        desk.delete(found, files)
        typer.echo("Deleted.")

    _with_desk(_quiet(work), animate=False)


@research_app.command("settings")
def settings() -> None:
    """Format, rounds and length for new researches."""
    _need_terminal()
    _with_desk(lambda desk: desk.settings(), animate=True)


def _need_terminal() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise fail("This asks questions, so it needs a terminal. See `dalal research --help`.")


def _quiet(work: Callable[[ResearchDesk], None]) -> Callable[[ResearchDesk], Awaitable[None]]:
    async def later(desk: ResearchDesk) -> None:
        work(desk)

    return later


async def _finish(desk: ResearchDesk, research_id: str) -> None:
    if await desk.run(research_store().get(research_id)) is None:
        raise typer.Exit(1)


def _with_desk(work: Callable[[ResearchDesk], Awaitable[None]], *, animate: bool) -> None:
    try:
        theme = cfg.read_config(config_path()).get("theme") or "auto"
    except cfg.ConfigError as exc:
        raise fail(str(exc)) from exc
    console = make_console(theme)
    palette, glyphs = pick_palette(theme, os.environ), pick_glyphs(console.encoding)
    console.push_theme(palette.rich())
    animate = animate and console.is_terminal and not console.is_dumb_terminal
    asks = sys.stdin.isatty() and console.is_terminal
    prompts = TerminalPrompts(console, lambda: palette, glyphs, animate=animate)
    opened: list[tuple[Runtime, ModelProvider]] = []

    async def engine() -> Engine:
        """Only when a research starts, so that lists and exports need no key."""
        if not opened:
            runtime = await prepare(
                console,
                {},
                ask=prompts if asks else None,
                plugins=installed_plugins(console),
                wants_server=lambda name: False,
            )
            opened.append((runtime, runtime.make_provider(runtime.settings)))
        runtime, provider = opened[0]
        web = research_web(runtime.browser)
        return Engine(provider, web, runtime.guard, runtime.security_log.add)

    common = Redactor()

    def redact(text: str) -> str:
        """The key of the model is known once a research has started."""
        return opened[0][0].redact(text) if opened else common(text)

    async def start() -> None:
        desk = ResearchDesk(
            *(console, prompts, research_store(redact), reports_folder(), config_path()),
            look=lambda: (palette, glyphs),
            engine=engine,
            animate=animate,
            name="dalal research",
        )
        try:
            await work(desk)
        finally:
            for runtime, provider in opened:
                await provider.aclose()
                await runtime.close()

    try:
        asyncio.run(start())
    except (ResearchError, cfg.ConfigError, SecretStoreError) as exc:
        raise fail(str(exc)) from exc
    except (KeyboardInterrupt, EOFError, Cancelled):
        raise typer.Exit(130) from None
