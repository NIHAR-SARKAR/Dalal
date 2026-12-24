"""Questions made from the schema of a tool, whatever tool it is."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from dalal.cli.form import fill_in
from dalal.core.inputs import missing_inputs, read_input, show_value, tool_inputs
from tests.fakes import ScriptedPrompts

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "note": {"type": ["string", "null"], "description": "Free\n text"},
        "target": {"type": "string", "minLength": 3},
        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "ratio": {"type": "number", "exclusiveMinimum": 0},
        "deep": {"type": "boolean", "default": True},
        "level": {"enum": ["low", "high"]},
        "kinds": {"type": "array", "items": {"$ref": "#/$defs/Kind"}},
        "hosts": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
        "ports": {"type": "array", "items": {"type": "integer"}},
        "login": {"$ref": "#/$defs/Login"},
        "extra": {"type": "object", "additionalProperties": True},
        "either": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        "maybe": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
        "always": {"const": "v1"},
        "unknown": {},
        "rows": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["target", "level"],
    "$defs": {
        "Kind": {"type": "string", "enum": ["web", "mail"]},
        "Login": {
            "type": "object",
            "properties": {"user": {"type": "string"}, "again": {"$ref": "#/$defs/Login"}},
            "required": ["user"],
        },
    },
}
INPUTS = {i.name: i for i in tool_inputs(SCHEMA)}


def test_every_kind_of_input_is_known() -> None:
    assert {name: i.kind for name, i in INPUTS.items()} == {
        **{"target": "text", "level": "choice", "note": "text", "port": "whole number"},
        **{"ratio": "number", "deep": "yes or no", "kinds": "several", "hosts": "list"},
        **{"ports": "list", "login": "group", "extra": "data", "either": "data"},
        **{"maybe": "whole number", "always": "choice", "unknown": "data", "rows": "data"},
    }
    assert list(INPUTS)[:2] == ["target", "level"]  # what is required comes first
    assert INPUTS["note"].help == "Free text"
    assert INPUTS["kinds"].choices == ("web", "mail")
    assert missing_inputs(SCHEMA, {"level": "low"}) == ["target"]


@pytest.mark.parametrize(
    ("name", "typed", "value"),
    [
        ("target", " 10.0.0.1 ", "10.0.0.1"),
        ("port", "443", 443),
        ("ratio", "0.5", 0.5),
        ("ratio", "2", 2),
        ("hosts", "a, b", ["a", "b"]),
        ("hosts", '["a, b"]', ["a, b"]),
        ("ports", "80,443", [80, 443]),
        ("extra", '{"a": [1]}', {"a": [1]}),
        ("either", "word", "word"),
        ("either", "7", 7),
        ("rows", '[{"a": 1}]', [{"a": 1}]),
    ],
)
def test_reading_and_showing(name: str, typed: str, value: Any) -> None:
    read = read_input(INPUTS[name], typed)
    assert read == value and type(read) is type(value)
    assert read_input(INPUTS[name], show_value(value)) == value


@pytest.mark.parametrize(
    ("name", "typed", "problem"),
    [
        ("target", "", "Enter a value"),
        ("target", "ab", "at least 3"),
        ("port", "x", "whole number"),
        ("port", "1.5", "whole number"),
        ("port", "0", "at least 1"),
        ("port", "70000", "at most 65535"),
        ("ratio", "0", "more than 0"),
        ("ratio", "nan", "Enter a number"),
        ("hosts", "a, b, c", "at most 2"),
        ("hosts", ",", "at least one"),
        ("ports", "80, x", "whole number"),
        ("extra", "x", "as JSON"),
    ],
)
def test_what_does_not_fit_is_refused(name: str, typed: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        read_input(INPUTS[name], typed)


@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"properties": []},
        {"properties": {"a": None, "b": True, "c": {"$ref": "#/nowhere"}}},
        {"properties": {"a": {"$ref": "#/properties/a"}}},
        {"properties": {"a": {"type": "array", "items": True, "minItems": "x"}}, "required": "a"},
        {"properties": {"a": {"enum": []}, "b": {"anyOf": "x"}, "c": {"type": 5}}},
    ],
)
def test_a_strange_schema_is_no_problem(schema: dict[str, Any]) -> None:
    for wanted in tool_inputs(schema):
        assert wanted.kind and read_input(wanted, "[1]") is not None


async def test_the_form() -> None:
    prompts = ScriptedPrompts(
        *("ab", "host", "high", ["port", "kinds", "login", "always", "deep"]),
        *("99999", "80", "No", ["mail"], "me", ["again"], "you", []),
    )
    values = await fill_in(prompts, SCHEMA)
    assert values == {
        **{"target": "host", "level": "high", "port": 80, "deep": False, "kinds": ["mail"]},
        **{"login": {"user": "me", "again": {"user": "you"}}, "always": "v1"},
    }
    assert "login.again.user" in prompts.asked and len(prompts.refused) == 2
    # Later, Enter keeps what was there.
    again = ScriptedPrompts("", None, ["port"], "")
    assert await fill_in(again, SCHEMA, values) == {"target": "host", "level": "high", "port": 80}
    assert again.answers == []


async def test_a_tool_made_with_pydantic() -> None:
    class Address(BaseModel):
        city: str
        zip: int | None = None

    class Send(BaseModel):
        to: Address
        copies: int = Field(default=1, ge=1, le=3)

    prompts = ScriptedPrompts("Pune", [], ["copies"], "2")
    values = await fill_in(prompts, Send.model_json_schema())
    assert values == {"to": {"city": "Pune"}, "copies": 2}
    Send.model_validate(values)
