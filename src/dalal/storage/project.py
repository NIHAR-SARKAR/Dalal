"""What a project folder contributes: settings, context files, skills and recipes.

All of it comes from whoever wrote the repository, so nothing here is used until the
user has accepted this exact content.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dalal.recipes import PROJECT_FOLDER as RECIPES
from dalal.recipes import RecipeError, RecipeFile, parse_all, read_text, recipe_files
from dalal.skills.loader import PROJECT_FOLDERS, Skill, SkillError, parse_skill, read_skill
from dalal.skills.loader import skill_files as list_skill_files
from dalal.storage.config import PROJECT_CONFIG, ConfigError, parse_config

CONTEXT_NAMES = ("AGENTS.md", "DALAL.md")
MAX_CONTEXT_CHARS = 100_000


@dataclass(frozen=True)
class ProjectFile:
    kind: str
    path: Path
    text: str


@dataclass(frozen=True)
class Project:
    folder: Path
    files: tuple[ProjectFile, ...] = ()
    problems: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.files)

    @property
    def fingerprint(self) -> str:
        """Changes when any file is added, removed or edited."""
        return json.dumps(
            [[str(f.path), hashlib.sha256(f.text.encode()).hexdigest()] for f in self.files]
        )

    @property
    def config(self) -> dict[str, Any]:
        for file in self.files:
            if file.kind == "settings":
                return parse_config(file.text, str(file.path))
        return {}

    @property
    def context(self) -> list[tuple[str, str]]:
        return [(str(f.path), f.text) for f in self.files if f.kind == "instructions"]

    def recipes(self) -> tuple[list[RecipeFile], list[str]]:
        return parse_all((f.path, f.text) for f in self.files if f.kind == "recipe")

    def skills(self) -> tuple[list[Skill], list[str]]:
        found: dict[str, Skill] = {}
        problems = []
        for file in self.files:
            if file.kind == "skill":
                try:
                    skill = parse_skill(file.text, file.path.parent)
                except SkillError as exc:
                    problems.append(f"Skipped skill {file.path}: {exc}")
                else:
                    found.setdefault(skill.name, skill)
        return list(found.values()), problems


def project_root(folder: Path) -> Path:
    """The nearest folder that holds a .git entry, or the folder itself."""
    for candidate in (folder, *folder.parents):
        if (candidate / ".git").exists():
            return candidate
    return folder


def read_project(folder: Path) -> Project:
    """Read everything once, so that what the user accepts is what gets used."""
    folder = folder.resolve()
    root = project_root(folder)
    files: list[ProjectFile] = []
    problems: list[str] = []
    for kind, path in _candidates(root, folder):
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(root):
            # Otherwise a link could send any file you can read to the model.
            problems.append(f"Ignored {path}: it links to a file outside the project")
            continue
        try:
            text = _READERS.get(kind, _read)(path)
        except (SkillError, RecipeError, ConfigError) as exc:
            problems.append(f"Ignored {path}: {exc}")
            continue
        if text.strip():
            files.append(ProjectFile(kind, path, text))
    return Project(folder, tuple(files), tuple(problems))


def _candidates(root: Path, folder: Path) -> Iterator[tuple[str, Path]]:
    yield "settings", folder / PROJECT_CONFIG
    between = [folder, *(p for p in folder.parents if p.is_relative_to(root))]
    for level in reversed(between):
        for name in CONTEXT_NAMES:
            yield "instructions", level / name
    for skills in PROJECT_FOLDERS:
        for path in list_skill_files(folder / skills):
            yield "skill", path
    for path in recipe_files(folder / RECIPES):
        yield "recipe", path


def read_user_context(config_dir: Path) -> list[tuple[str, str]]:
    path = config_dir / "DALAL.md"
    if not path.is_file():
        return []
    text = _read(path)
    return [(str(path), text)] if text.strip() else []


def _read(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    if len(text) > MAX_CONTEXT_CHARS:
        raise ConfigError(f"{path} is longer than {MAX_CONTEXT_CHARS} characters")
    return text


_READERS = {"skill": read_skill, "recipe": read_text}
