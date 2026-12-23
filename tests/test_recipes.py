from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dalal.cli.prompts import Cancelled
from dalal.recipes import (
    Parameter,
    RecipeError,
    RecipeFile,
    find_recipes,
    parse_recipe,
    pick_recipe,
)
from dalal.storage.project import read_project
from tests.fakes import reply
from tests.test_cli_repl import Rig
from tests.test_project_skills import write

REVIEW = """
name: review
description: Review one file
parameters:
  file: {description: File to review}
  depth: {type: choice, choices: [quick, full], default: quick}
  limit: {type: number, default: 5}
  strict: {type: boolean, default: false}
instructions: Cite lines.
prompt: "{{depth}} review of {{ file }}, {{limit}} items, strict={{strict}}, {{ not.ours }}"
"""


def recipe(text: str = REVIEW) -> RecipeFile:
    return parse_recipe(text, Path("review.yaml"))


def test_render() -> None:
    review = recipe().recipe
    assert review.missing({}) == ["file"]
    assert review.render({"file": "{{depth}}", "strict": "Yes", "limit": "2.5"}) == (
        "Cite lines.\n\nquick review of {{depth}}, 2.5 items, strict=true, {{ not.ours }}"
    )


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({}, "file"),
        ({"file": "a", "flie": "b"}, "flie"),
        ({"file": "a", "depth": "deep"}, "quick, full"),
        ({"file": "a", "limit": "nan"}, "number"),
        ({"file": "a", "strict": "maybe"}, "yes or no"),
    ],
)
def test_bad_values(values: dict[str, str], problem: str) -> None:
    with pytest.raises(RecipeError, match=problem):
        recipe().recipe.render(values)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("- a", "at least"),
        ("a: [", "YAML"),
        ("name: x", "prompt"),
        ("name: a b\nprompt: x", "name"),
        ("name: x\nprompt: '{{ who }}'", "who"),
        ("name: x\nprompt: x\nmode: auto", "mode"),
        ("name: x\nprompt: x\nparameters: {a: {type: choice}}", "choices"),
        ("name: x\nprompt: x\nparameters: {a: {default: 1.10}}", "quotes"),
        ("name: x\nprompt: x\nparameters: {a: {type: number, default: many}}", "number"),
    ],
)
def test_unusable_recipes(text: str, problem: str) -> None:
    with pytest.raises(RecipeError, match=problem):
        recipe(text)


def test_defaults_keep_their_type() -> None:
    values: list[tuple[str, Any]] = [("boolean", True), ("number", 3), ("number", 0.5)]
    for kind, default in values:
        assert Parameter(type=kind, default=default).default is default


def test_finding_and_picking(tmp_path: Path) -> None:
    write(tmp_path / "a.yaml", REVIEW)
    write(tmp_path / "b.yml", "name: broken")
    write(tmp_path / "notes.txt", "x")
    found, problems = find_recipes(tmp_path)
    assert [f.recipe.name for f in found] == ["review"]
    assert len(problems) == 1 and "b.yml" in problems[0]
    assert find_recipes(tmp_path / "none") == ([], [])
    assert pick_recipe("review", found, tmp_path) is found[0]
    assert pick_recipe("a.yaml", [], tmp_path).recipe.name == "review"
    for wanted in ("nope", "nope.yaml", "b.yml"):
        with pytest.raises(RecipeError):
            pick_recipe(wanted, found, tmp_path)


def test_project_recipes_are_part_of_what_is_trusted(tmp_path: Path) -> None:
    before = read_project(tmp_path).fingerprint
    write(tmp_path / ".dalal/recipes/r.yaml", REVIEW)
    project = read_project(tmp_path)
    assert project.fingerprint != before
    assert [f.recipe.name for f in project.recipes()[0]] == ["review"]


async def test_chat_command_asks_for_what_is_missing() -> None:
    rig = Rig(reply("ok"), recipes=[recipe()], answers=("", "my file.py"))
    assert "Review one file" in await rig.send("/recipe")
    await rig.send("/recipe review depth=full")
    assert rig.questions == ["File to review"] * 2 and rig.prompts.refused == ["Enter a value."]
    assert "full review of my file.py" in rig.providers[0].requests[0][0].text


async def test_chat_command_values() -> None:
    rig = Rig(reply("ok"), recipes=[recipe()], answers=(Cancelled,))
    await rig.send(r'/recipe review file="C:\my dir\a.py"')
    assert r"C:\my dir\a.py" in rig.providers[0].requests[0][0].text
    for line, message in (
        ("/recipe nope", "no recipe"),
        ("/recipe review oops", "name=value"),
        ('/recipe review file="a', "quote"),
        ("/recipe review file=a limit=x", "number"),
        ("/recipe review", "Cancelled"),
    ):
        assert message in await rig.send(line)
    assert len(rig.providers[0].requests) == 1
