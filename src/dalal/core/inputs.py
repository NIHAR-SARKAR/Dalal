"""What a tool needs to run, worked out from the JSON schema that every tool has.

So a person can fill in the inputs of any tool, also of one that nobody knew when this was written.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

Kind = Literal[
    "text", "whole number", "number", "yes or no", "choice", "several", "list", "group", "data"
]
_SIMPLE: dict[object, Kind] = {
    "string": "text",
    "integer": "whole number",
    "number": "number",
    "boolean": "yes or no",
}
_DEEPEST = 4  # objects inside objects; a schema can also contain itself


@dataclass(frozen=True)
class Input:
    name: str
    kind: Kind
    help: str = ""
    required: bool = False
    default: Any = None
    choices: tuple[Any, ...] = ()
    """For `choice`, and for `several`, which is a list of some of them."""
    item: Input | None = None
    """What a `list` is made of."""
    inside: tuple[Input, ...] = ()
    """The parts of a `group`."""
    plain: bool = False
    """`data` that may also be ordinary text."""
    limits: Mapping[str, Any] = field(default_factory=dict)


def tool_inputs(schema: Mapping[str, Any]) -> list[Input]:
    """The inputs in the order of the schema, those that are required first."""
    return sorted(_parts(schema, schema, 0), key=lambda i: not i.required)


def missing_inputs(schema: Mapping[str, Any], values: Mapping[str, Any]) -> list[str]:
    return [i.name for i in tool_inputs(schema) if i.required and i.name not in values]


def read_input(wanted: Input, text: str) -> Any:
    """The value that was typed. Raises ValueError with what is wrong."""
    text = text.strip()
    if not text:
        raise ValueError("Enter a value.")
    match wanted.kind:
        case "whole number":
            try:
                value: Any = int(text)
            except ValueError:
                raise ValueError("Enter a whole number.") from None
        case "number":
            try:
                value = float(text)
            except ValueError:
                value = math.nan
            if not math.isfinite(value):
                raise ValueError("Enter a number.")
            value = int(value) if value.is_integer() and "." not in text else value
        case "list":
            value = _read_list(wanted, text)
        case "data":
            value = _read_data(wanted, text)
        case _:
            value = text
    _check_limits(wanted.limits, value)
    return value


def show_value(value: Any) -> str:
    """A value the way `read_input` takes it."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(_is_plain(v) for v in value):
        return ", ".join(show_value(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return json.dumps(value, ensure_ascii=False)


def _is_plain(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip()) and not set(value) & set(",[]\n")
    return isinstance(value, int | float) and not isinstance(value, bool)


def _read_list(wanted: Input, text: str) -> list[Any]:
    if text.startswith("["):
        try:
            values = json.loads(text)
        except ValueError:
            raise ValueError('Separate them with commas, or write ["a", "b"].') from None
        return values if isinstance(values, list) else [values]
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        raise ValueError("Enter at least one.")
    return [read_input(wanted.item, part) if wanted.item else part for part in parts]


def _read_data(wanted: Input, text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        if wanted.plain:
            return text
        raise ValueError('Write it as JSON, such as {"name": "value"} or ["a", "b"].') from None


def _check_limits(limits: Mapping[str, Any], value: Any) -> None:
    def limit(name: str) -> float | None:
        found = limits.get(name)
        is_number = isinstance(found, int | float) and not isinstance(found, bool)
        return found if is_number else None

    if isinstance(value, int | float) and not isinstance(value, bool):
        least, most = limit("minimum"), limit("maximum")
        above, below = limit("exclusiveMinimum"), limit("exclusiveMaximum")
        if least is not None and value < least:
            raise ValueError(f"It must be at least {least:g}.")
        if most is not None and value > most:
            raise ValueError(f"It must be at most {most:g}.")
        if above is not None and value <= above:
            raise ValueError(f"It must be more than {above:g}.")
        if below is not None and value >= below:
            raise ValueError(f"It must be less than {below:g}.")
    elif isinstance(value, str | list):
        kind, unit = ("Length", "characters") if isinstance(value, str) else ("Items", "entries")
        if (least := limit(f"min{kind}")) is not None and len(value) < least:
            raise ValueError(f"It needs at least {least:g} {unit}.")
        if (most := limit(f"max{kind}")) is not None and len(value) > most:
            raise ValueError(f"It can have at most {most:g} {unit}.")


# --- reading the schema ---


def _parts(schema: Mapping[str, Any], root: Mapping[str, Any], depth: int) -> list[Input]:
    properties = schema.get("properties")
    needed = schema.get("required")
    if not isinstance(properties, dict):
        return []
    required = needed if isinstance(needed, list) else []
    return [_input(name, part, root, name in required, depth) for name, part in properties.items()]


def _input(name: str, schema: Any, root: Mapping[str, Any], required: bool, depth: int) -> Input:
    schema = _resolved(schema, root)
    help = " ".join(str(schema.get("description") or "").split())

    def made(kind: Kind, **more: Any) -> Input:
        return Input(name, kind, help, required, schema.get("default"), limits=schema, **more)

    if (choices := _choices(schema)) is not None:
        return made("choice", choices=choices)
    kind = schema.get("type")
    if isinstance(kind, str) and kind in _SIMPLE:
        return made(_SIMPLE[kind])
    if kind == "array":
        item = _input(name, schema.get("items") or {}, root, True, depth + 1)
        if item.kind == "choice":
            return made("several", choices=item.choices)
        if item.kind in ("text", "whole number", "number"):
            return made("list", item=item)
        return made("data")
    if kind == "object" or "properties" in schema:
        inside = _parts(schema, root, depth + 1) if depth < _DEEPEST else []
        return made("group", inside=tuple(inside)) if inside else made("data")
    # Nothing is said about it, or it can be of several kinds.
    kinds = kind if isinstance(kind, list) else [_kind(s, root) for s in _several(schema)]
    return made("data", plain=not kinds or "string" in kinds)


def _choices(schema: Mapping[str, Any]) -> tuple[Any, ...] | None:
    """The values, if there are only certain ones."""
    if "const" in schema:
        return (schema["const"],)
    if isinstance(values := schema.get("enum"), list) and values:
        return tuple(v for v in values if v is not None) or None
    several = _several(schema)
    if several and all(isinstance(s, dict) and "const" in s for s in several):
        return tuple(s["const"] for s in several)
    return None


def _several(schema: Mapping[str, Any]) -> Sequence[Any]:
    found = schema.get("anyOf") or schema.get("oneOf")
    return found if isinstance(found, list) else ()


def _kind(schema: Any, root: Mapping[str, Any]) -> object:
    return _resolved(schema, root).get("type")


def _resolved(schema: Any, root: Mapping[str, Any]) -> dict[str, Any]:
    """Follow links, and leave out null: an input that is not needed is left out instead."""
    result: dict[str, Any] = dict(schema) if isinstance(schema, dict) else {}
    for _ in range(10):  # links can go round in circles
        if isinstance(link := result.get("$ref"), str):
            rest = {k: v for k, v in result.items() if k != "$ref"}
            result = _linked(link, root) | rest
            continue
        several = [s for s in _several(result) if s != {"type": "null"}]
        single = result.get("allOf") if not several else None
        if isinstance(single, list) and len(single) == 1:
            several = single
        if len(several) == 1 and isinstance(several[0], dict):
            rest = {k: v for k, v in result.items() if k not in ("anyOf", "oneOf", "allOf")}
            result = several[0] | rest
            continue
        break
    kinds = result.get("type")
    if isinstance(kinds, list):
        kinds = [k for k in kinds if k != "null"]
        result["type"] = kinds[0] if len(kinds) == 1 else kinds
    return result


def _linked(link: str, root: Mapping[str, Any]) -> dict[str, Any]:
    found: Any = root
    for part in link.removeprefix("#").strip("/").split("/"):
        found = found.get(part) if isinstance(found, dict) else None
    return dict(found) if isinstance(found, dict) else {}
