"""Asks for the inputs of any tool, one question for each, of the kind that fits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dalal.cli.prompts import Check, Choice, Prompts
from dalal.cli.render import safe_text
from dalal.core.inputs import Input, read_input, show_value, tool_inputs

_HELP_CHARS = 200
_EXAMPLES = {
    "whole number": "a whole number",
    "number": "a number",
    "list": "one, two, three",
    "data": '{"name": "value"}',
}


async def fill_in(
    prompts: Prompts, schema: Mapping[str, Any], current: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """`current` holds the values of an earlier time, which Enter keeps."""
    return await _fill(prompts, tool_inputs(schema), current or {}, "")


async def _fill(
    prompts: Prompts, inputs: Sequence[Input], current: Mapping[str, Any], path: str
) -> dict[str, Any]:
    wanted = [i for i in inputs if i.required]
    optional = [i for i in inputs if not i.required]
    values = {i.name: await _ask(prompts, i, current.get(i.name), path) for i in wanted}
    if optional:
        what = f" of {path.rstrip('.')}" if path else ""
        chosen = await prompts.select_many(
            f"Set anything else{what}?",
            [Choice(i.name, safe_text(i.name), _hint(i)) for i in optional],
            help="These can be left out. Space marks one, Enter goes on.",
            chosen=[i.name for i in optional if i.name in current],
        )
        for each in optional:
            if each.name in chosen:
                values[each.name] = await _ask(prompts, each, current.get(each.name), path)
    return values


async def _ask(prompts: Prompts, wanted: Input, now: Any, path: str) -> Any:
    title = safe_text(f"{path}{wanted.name}")
    help = _short(wanted.help)
    known = wanted.default if now is None else now
    if wanted.kind == "group":
        inside = now if isinstance(now, dict) else {}
        return await _fill(prompts, wanted.inside, inside, f"{path}{wanted.name}.")
    if wanted.kind == "yes or no":
        choices = [Choice(True, "Yes", key="y"), Choice(False, "No", key="n")]
        return await prompts.select(title, choices, help=help, default=bool(known))
    if wanted.kind == "choice":
        if len(wanted.choices) == 1:
            return wanted.choices[0]  # there is nothing to ask
        return await prompts.select(
            title, [Choice(c, show_value(c)) for c in wanted.choices], help=help, default=known
        )
    if wanted.kind == "several":
        return await prompts.select_many(
            title,
            [Choice(c, show_value(c)) for c in wanted.choices],
            help=help,
            chosen=known if isinstance(known, list) else [],
        )
    text = await prompts.text(
        title,
        help=help,
        default="" if known is None else show_value(known),
        placeholder="" if known is not None else _EXAMPLES.get(wanted.kind, ""),
        check=_problem_of(wanted),
    )
    return read_input(wanted, text)


def _problem_of(wanted: Input) -> Check:
    def check(answer: str) -> str | None:
        try:
            read_input(wanted, answer)
        except ValueError as exc:
            return str(exc)
        return None

    return check


def _hint(wanted: Input) -> str:
    default = f"usually {show_value(wanted.default)}" if wanted.default not in (None, "") else ""
    return ". ".join(filter(None, [_short(wanted.help).rstrip("."), default]))


def _short(text: str) -> str:
    text = safe_text(text)
    return text if len(text) <= _HELP_CHARS else f"{text[:_HELP_CHARS]}..."
