"""Recipes: saved requests with parameters.

A recipe only produces a message. It has no way to change the permission mode, the server or
the tools, so running somebody else's recipe cannot turn off approvals.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError, model_validator

PROJECT_FOLDER = Path(".dalal") / "recipes"
MAX_CHARS = 100_000
_NAME = re.compile(r"[A-Za-z0-9][\w-]{0,63}")
_PARAMETER = re.compile(r"[A-Za-z_]\w*")
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")
_BOOLEANS = {"true": "true", "yes": "true", "false": "false", "no": "false"}


class RecipeError(Exception):
    """A problem with a message fit to show the user."""


class Parameter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = ""
    type: Literal["string", "number", "boolean", "choice"] = "string"
    choices: list[StrictStr] = Field(default_factory=list)
    default: str | bool | int | float | None = Field(default=None, union_mode="left_to_right")

    @model_validator(mode="after")
    def _check(self) -> Parameter:
        if (self.type == "choice") != bool(self.choices):
            raise ValueError("choices belong to type: choice, which needs at least one")
        if self.default is not None:
            if self.type in {"string", "choice"} and not isinstance(self.default, str):
                raise ValueError("put the default in quotes")
            self.convert(_as_text(self.default))
        return self

    def convert(self, text: str) -> str:
        """The text to insert. Raises ValueError if it does not fit the type."""
        if self.type == "string":
            return text
        text = text.strip()
        if self.type == "choice" and text not in self.choices:
            raise ValueError(f"must be one of: {', '.join(self.choices)}")
        if self.type == "boolean":
            if text.lower() not in _BOOLEANS:
                raise ValueError("must be yes or no")
            return _BOOLEANS[text.lower()]
        if self.type == "number":
            try:
                valid = math.isfinite(float(text))
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("must be a number")
        return text


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str = ""
    parameters: dict[str, Parameter] = Field(default_factory=dict)
    instructions: str = ""
    prompt: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Recipe:
        if not _NAME.fullmatch(self.name):
            raise ValueError("the name uses letters, digits, dashes and underscores")
        for name in self.parameters:
            if not _PARAMETER.fullmatch(name):
                raise ValueError(f"{name!r} is not a valid parameter name")
        used = _PLACEHOLDER.findall(self.instructions + self.prompt)
        if unknown := sorted(set(used) - set(self.parameters)):
            raise ValueError(f"parameters used but not listed: {', '.join(unknown)}")
        return self

    def missing(self, values: Mapping[str, str]) -> list[str]:
        """Parameters that still need a value."""
        return [n for n, p in self.parameters.items() if n not in values and p.default is None]

    def render(self, values: Mapping[str, str]) -> str:
        """The message to send."""
        if unknown := sorted(set(values) - set(self.parameters)):
            raise RecipeError(f"{self.name} has no parameter called {', '.join(unknown)}")
        if missing := self.missing(values):
            raise RecipeError(f"{self.name} needs a value for {', '.join(missing)}")
        final: dict[str, str] = {}
        for name, parameter in self.parameters.items():
            try:
                final[name] = parameter.convert(values.get(name, _as_text(parameter.default)))
            except ValueError as exc:
                raise RecipeError(f"{name}: {exc}") from exc
        text = "\n\n".join(p.strip() for p in (self.instructions, self.prompt) if p.strip())
        # One pass, so that a value containing {{ }} is not filled in again.
        return _PLACEHOLDER.sub(lambda match: final[match[1]], text)


@dataclass(frozen=True)
class RecipeFile:
    recipe: Recipe
    path: Path
    text: str


def _as_text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def parse_recipe(text: str, path: Path) -> RecipeFile:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RecipeError(f"not valid YAML: {' '.join(str(exc).split())}") from exc
    if not isinstance(data, dict):
        raise RecipeError("needs at least a name and a prompt")
    try:
        return RecipeFile(Recipe.model_validate(data), path, text)
    except ValidationError as exc:
        problems = "; ".join(
            ": ".join(filter(None, [".".join(map(str, e["loc"])), e["msg"]]))
            for e in exc.errors(include_input=False)
        )
        raise RecipeError(problems) from exc


def read_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise RecipeError(f"cannot be read ({type(exc).__name__})") from exc
    if len(text) > MAX_CHARS:
        raise RecipeError(f"longer than {MAX_CHARS} characters")
    return text


def recipe_files(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.suffix in {".yaml", ".yml"} and p.is_file())
    except OSError:
        return []


def parse_all(files: Iterable[tuple[Path, str]]) -> tuple[list[RecipeFile], list[str]]:
    """Recipes by name, first wins, and a message for each unusable file."""
    found: dict[str, RecipeFile] = {}
    problems = []
    for path, text in files:
        try:
            file = parse_recipe(text, path)
        except RecipeError as exc:
            problems.append(f"Skipped recipe {path}: {exc}")
        else:
            found.setdefault(file.recipe.name, file)
    return list(found.values()), problems


def find_recipes(folder: Path) -> tuple[list[RecipeFile], list[str]]:
    texts, unreadable = [], []
    for path in recipe_files(folder):
        try:
            texts.append((path, read_text(path)))
        except RecipeError as exc:
            unreadable.append(f"Skipped recipe {path}: {exc}")
    found, problems = parse_all(texts)
    return found, unreadable + problems


def pick_recipe(wanted: str, known: Iterable[RecipeFile], folder: Path) -> RecipeFile:
    """A recipe by name, or by path if it looks like one."""
    if wanted.endswith((".yaml", ".yml")):
        path = folder / Path(wanted).expanduser()
        try:
            return parse_recipe(read_text(path), path)
        except RecipeError as exc:
            raise RecipeError(f"{path}: {exc}") from exc
    for file in known:
        if file.recipe.name == wanted:
            return file
    raise RecipeError(f"There is no recipe called {wanted}. Try `dalal recipe list`.")
