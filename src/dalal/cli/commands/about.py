"""`/profile` and `dalal profile`: what Dalal knows about the user, and how it should behave."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import date

from rich.console import Group
from rich.text import Text

from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, Choice, confirm
from dalal.cli.render import safe_text
from dalal.storage.about import LIMITS, MEMORY, RULES, SOUL, USER, About, AboutError, one_line
from dalal.tools.memory import MemoryArgs

OPTIONS = {
    "show": "What Dalal knows about you",
    "set": "Such as: set Email: me@example.com",
    "remember": "Such as: remember I work in the mornings",
    "forget": "Remove something that is remembered",
}
SUGGESTED = {
    "Name": "what Dalal should call you",
    "Email": "so that a task can send something to you",
    "Language": "for answers, such as English or Hindi",
    "City and time zone": "for weather, dates and appointments",
    "Work": "what you do, and with which tools",
    "Links": "such as your website, GitHub or LinkedIn",
    "Preferences": "such as short answers, or metric units",
}
_TEXTS = {
    SOUL: ("How Dalal talks", "Such as: friendly and brief, no jargon, a little humour"),
    RULES: ("Your rules", "Such as: always run the tests after a change"),
}

_FILES = {"details": USER, "memory": MEMORY, "style": SOUL, "rules": RULES}
"""Where each kind of entry of the `remember` tool is kept."""
_REFUSED = "The user said no. Nothing was changed."
_MOST_QUESTIONS = 10


async def profile(setup: Setup, about: About, rest: str = "") -> None:
    """`/profile`, with or without words after it."""
    word, _, text = rest.partition(" ")
    text = text.strip()
    try:
        if not rest:
            await _menu(setup, about)
        elif word == "show":
            show(setup, about)
        elif word == "remember" and text:
            _remember(setup, about, text)
        elif word == "forget":
            await _forget(setup, about, text)
        elif word == "set" and ":" in text:
            label, _, value = text.partition(":")
            _set(setup, about, label, value)
        else:
            setup.note(
                "Use /profile, or add: show, set LABEL: VALUE, remember TEXT, forget TEXT.",
                "warning",
            )
    except AboutError as exc:
        setup.note(str(exc), "error", setup.glyphs.cross)


async def _menu(setup: Setup, about: About) -> None:
    setup.heading("ABOUT YOU")
    if not about.known() and not about.instructions():
        setup.note("Tell Dalal what it should know in every chat. All of it is optional.")
        setup.note("It goes to the model with each message, so leave out anything secret.")
    setup.note(f"Your files are in {about.folder}. You can also edit them yourself.")
    show(setup, about)
    while True:
        known, facts = about.details(), about.facts()
        choices: list[Choice[Callable[[Setup, About], Awaitable[None]] | None]] = [
            Choice(
                edit_details,
                "Your details",
                f"{len(known)} saved" if known else "name, email, links",
            ),
            Choice(edit_tone, *_text_row(about, SOUL)),
            Choice(edit_rules, *_text_row(about, RULES)),
            Choice(_add_fact, "Remember something", "for all later chats"),
        ]
        if facts:
            choices.append(Choice(_forget, "Forget something", f"{len(facts)} remembered"))
        choices.append(Choice(None, "Done"))
        try:
            step = await setup.prompts.select("What would you like to change?", choices)
        except Cancelled:
            return
        if step is None:
            return
        try:
            await step(setup, about)
        except Cancelled:
            continue
        except AboutError as exc:
            setup.note(str(exc), "error", setup.glyphs.cross)


def show(setup: Setup, about: About) -> None:
    """Everything that the model gets, in short."""
    rows = [(d.label, d.value) for d in about.details()]
    rows += [(_TEXTS[name][0], one_line(about.text(name))) for name in (SOUL, RULES)]
    rows += [("Remembered" if not n else "", fact) for n, fact in enumerate(about.facts())]
    rows = [(label, value) for label, value in rows if value]
    if not rows:
        setup.note("Nothing is saved yet.")
        return
    width = max(len(label) for label, _ in rows) + 2
    setup.console.print()
    lines = []
    for label, value in rows:
        line = Text("    ", overflow="fold")
        line.append(f"{safe_text(label):<{width}}", "muted")
        line.append(safe_text(value))
        lines.append(line)
    setup.show(Group(*lines))
    setup.console.print()
    for name in about.too_long():
        setup.note(
            f"{name} is long. The model gets only {LIMITS[name]:,} characters of it.", "warning"
        )


async def edit_details(setup: Setup, about: About) -> None:
    """One detail after the other, until the user is done."""
    while True:
        known = {d.label: d.value for d in about.details()}
        taken = {label.casefold() for label in known}
        choices: list[Choice[str | None]] = [Choice(n, n, v) for n, v in known.items()]
        choices += [Choice(n, n, h) for n, h in SUGGESTED.items() if n.casefold() not in taken]
        choices += [Choice("", "Something else"), Choice(None, "Done")]
        label = await setup.prompts.select("Which detail?", choices)
        if label is None:
            return
        if not label:
            label = await setup.prompts.text("What is it called?", placeholder="Birthday")
        before = known.get(label, "")
        value = await setup.prompts.text(
            label,
            help="Enter keeps it. A single - removes it." if before else SUGGESTED.get(label, ""),
            default=before,
        )
        if value and value != before:
            _set(setup, about, label, "" if value == "-" else value)


def _set(setup: Setup, about: About, label: str, value: str) -> None:
    about.set_detail(label, value)
    label, value = one_line(label), one_line(value)
    text = f"{label}: {value}" if value else f"{label} is removed"
    _done(setup, text, f"the user changed what you know about them. {text}.")


async def edit_tone(setup: Setup, about: About) -> None:
    await _change_text(setup, about, SOUL)


async def edit_rules(setup: Setup, about: About) -> None:
    await _change_text(setup, about, RULES)


async def edit_memory(setup: Setup, about: About) -> None:
    """Add something that is remembered, or take something out."""
    if not about.facts():
        await _add_fact(setup, about)
        return
    steps: list[Choice[Callable[[Setup, About], Awaitable[None]]]] = [
        Choice(_add_fact, "Remember something"),
        Choice(_forget, "Forget something"),
    ]
    await (await setup.prompts.select("Memory", steps))(setup, about)


async def _change_text(setup: Setup, about: About, name: str) -> None:
    title, example = _TEXTS[name]
    before = about.text(name)
    if "\n" in before:  # more than fits in one line, so it must not be flattened
        setup.note(f"This has several lines. Change it in {about.path(name)}")
        return
    text = await setup.prompts.text(
        title, help="A single - removes it." if before else example, default=before
    )
    if not text or text == before:
        return
    text = "" if text == "-" else text
    about.set_text(name, text)
    said = f'the user now wants this of you ("{title}"): {text}' if text else f"{title}: nothing"
    _done(setup, f"{title}: {text or 'removed'}", said)


async def _add_fact(setup: Setup, about: About, _: str = "") -> None:
    fact = await setup.prompts.text("Remember what?", placeholder="My standup is at 10")
    if fact:
        _remember(setup, about, fact)


def _remember(setup: Setup, about: About, fact: str) -> None:
    line = about.remember(fact, date.today())
    _done(setup, f"Remembered: {line}", f"remember this about the user: {line}")


async def _forget(setup: Setup, about: About, text: str = "") -> None:
    facts = about.matching(text) if text else about.facts()
    if not facts:
        setup.note(f"Nothing about {text} is remembered." if text else "Nothing is remembered.")
        return
    gone = await setup.prompts.select_many(
        "Forget which?", [Choice(f, safe_text(f)) for f in facts], help="Space ticks, Enter forgets"
    )
    if gone:
        about.forget(gone)
        _done(setup, "Forgotten", f"the user wants you to forget this: {'; '.join(gone)}")


def _done(setup: Setup, text: str, remark: str) -> None:
    """Tell the user, and the model with the next message: its system prompt is fixed for a chat."""
    setup.note(text, "primary", setup.glyphs.tick)
    if setup.chat is not None:
        setup.chat.remark(remark)


def _text_row(about: About, name: str) -> tuple[str, str]:
    title, example = _TEXTS[name]
    text = one_line(about.text(name))
    return title, f"{text[:60]}..." if len(text) > 60 else text or example.lower()


async def confirm_memory(setup: Setup, about: About, args: MemoryArgs) -> str:
    """The model wants to keep, ask or forget something. Returns what the model is told."""
    try:
        if args.action == "ask":
            return await _interview(setup, about, args.text.splitlines())
        if args.action == "forget":
            found = about.find(args.text)
            if not found:
                known = about.known() or "nothing"
                return f"Nothing like that is saved. All that is known: {known}"
            if not await _agree(setup, "Forget this?", [line for _, line in found]):
                return _REFUSED
            about.drop(found)
            return "Forgotten."
        lines = [about.clean(line) for line in args.text.splitlines() if line.strip()]
        lines = [line.removeprefix("- ") for line in lines]
        name = _FILES[args.where]
        for line in lines:  # before the question, which should not be asked in vain
            about.check_secret(line)
            if name == USER and not line.partition(":")[2].strip():
                raise AboutError("write each detail with its name, such as 'Name: Asha'.")
        if not await _agree(setup, "Remember this for all chats?", lines):
            return _REFUSED
        return _save(setup, about, name, lines)
    except AboutError as exc:
        return f"Not saved: {exc}"


async def _agree(setup: Setup, question: str, lines: Sequence[str]) -> bool:
    setup.show(Text("\n".join(f"  {safe_text(line)}" for line in lines), "primary"))
    try:
        return await confirm(setup.prompts, question, default=False)
    except Cancelled:
        return False


def _save(setup: Setup, about: About, name: str, lines: Sequence[str]) -> str:
    saved, problems = [], []
    for line in lines:
        try:
            saved.append(about.add(name, line))
        except AboutError as exc:
            problems.append(f"Not saved: {line}. {exc}")
    if saved:
        setup.note(f"Saved in {about.path(name)}", "primary", setup.glyphs.tick)
    return "\n".join([*(f"Saved for all later chats: {line}" for line in saved), *problems])


async def _interview(setup: Setup, about: About, wanted: Sequence[str]) -> str:
    """Asks the user about themselves. They type the answers, so there is nothing to confirm."""
    known = {d.label.casefold(): d.value for d in about.details()}
    labels = [one_line(w).strip("-?*. ").replace(":", "")[:40] for w in wanted]
    labels = list(dict.fromkeys(filter(None, labels)))[:_MOST_QUESTIONS]
    if not labels:
        labels = [label for label in SUGGESTED if label.casefold() not in known]
    if not labels:
        return f"All of the usual details are known already: {about.known()}"
    setup.note("Your answers are kept for all chats, and the model sees them.")
    setup.note("Enter skips a question, Esc ends. Leave out anything secret.")
    saved = []
    for label in labels:
        before = known.get(label.casefold(), "")
        try:
            value = await setup.prompts.text(
                safe_text(label), help=SUGGESTED.get(label, ""), default=before
            )
        except Cancelled:
            break
        if not value.strip() or value == before:
            continue
        try:
            about.set_detail(label, value)
            saved.append(f"{label}: {one_line(value)}")
        except AboutError as exc:
            setup.note(str(exc), "error", setup.glyphs.cross)
    if not saved:
        return "The user answered nothing, so nothing was saved. Do not ask again now."
    setup.note(f"Saved in {about.path(USER)}", "primary", setup.glyphs.tick)
    return "The user answered, and this is saved for all later chats:\n" + "\n".join(saved)


__all__ = ["MEMORY", "OPTIONS", "USER", "confirm_memory", "profile", "show"]
