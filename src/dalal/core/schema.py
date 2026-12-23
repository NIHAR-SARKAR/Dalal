"""Makes tool descriptions shorter without changing what they mean. They go with every request."""

from __future__ import annotations

from typing import Any

_NAMED = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SINGLE = ("items", "additionalProperties", "not", "if", "then", "else", "contains")
_NULL = {"type": "null"}


def slim(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy without generated titles, empty defaults, and null as a way to leave something out."""
    result = {
        key: value
        for key, value in schema.items()
        if not (key == "title" and isinstance(value, str))
        and not (key == "default" and value is None)
        and key != "$schema"
    }
    for key in _NAMED:
        if isinstance(named := result.get(key), dict):
            result[key] = {n: slim(s) if isinstance(s, dict) else s for n, s in named.items()}
    for key in _LISTS:
        if isinstance(several := result.get(key), list):
            result[key] = [slim(s) if isinstance(s, dict) else s for s in several]
    for key in _SINGLE:
        if isinstance(one := result.get(key), dict):
            result[key] = slim(one)

    required = result.get("required")
    if isinstance(properties := result.get("properties"), dict):
        needed = required if isinstance(required, list) else []
        result["properties"] = {
            n: s if n in needed or not isinstance(s, dict) else _without_null(s)
            for n, s in properties.items()
        }
    return result


def _without_null(schema: dict[str, Any]) -> dict[str, Any]:
    """`X or null` becomes `X`, for an argument that can be left out anyway."""
    choices = schema.get("anyOf")
    if not isinstance(choices, list) or len(choices) != 2 or _NULL not in choices:
        return schema
    other = next((c for c in choices if c != _NULL), None)
    rest = {k: v for k, v in schema.items() if k != "anyOf"}
    if not isinstance(other, dict) or other.keys() & rest.keys():
        return schema
    return other | rest
