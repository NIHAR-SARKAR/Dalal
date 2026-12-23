"""Finds skills on disk."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

SKILL_FILE = "SKILL.md"
PROJECT_FOLDERS = (Path(".dalal") / "skills", Path(".agents") / "skills")
MAX_CHARS = 100_000
_MAX_DESCRIPTION = 1_024
_NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,63}")
_FRONTMATTER = re.compile(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)(.*)", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    folder: Path


class SkillError(Exception):
    """A skill that cannot be used, with a message fit to show the user."""


def user_folders(config_dir: Path, home: Path) -> tuple[Path, ...]:
    return (config_dir / "skills", home / ".agents" / "skills")


def find_skills(folders: Iterable[Path]) -> tuple[list[Skill], list[str]]:
    """Skills in the given folders, and a message for each unusable one.

    When a name appears twice, the first folder wins.
    """
    found: dict[str, Skill] = {}
    problems: list[str] = []
    for folder in folders:
        for path in skill_files(folder):
            try:
                skill = parse_skill(read_skill(path), path.parent)
            except SkillError as exc:
                problems.append(f"Skipped skill {path}: {exc}")
                continue
            found.setdefault(skill.name, skill)
    return sorted(found.values(), key=lambda s: s.name), problems


def skill_files(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.glob(f"*/{SKILL_FILE}") if p.is_file())
    except OSError:
        return []


def read_skill(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SkillError(f"cannot be read ({type(exc).__name__})") from exc
    if len(text) > MAX_CHARS:
        raise SkillError(f"longer than {MAX_CHARS} characters")
    return text


def parse_skill(text: str, folder: Path) -> Skill:
    match = _FRONTMATTER.match(text)
    if match is None:
        raise SkillError("does not start with YAML between two --- lines")
    try:
        meta = yaml.safe_load(match[1])
    except yaml.YAMLError as exc:
        raise SkillError("the YAML at the top is not valid") from exc
    if not isinstance(meta, dict):
        raise SkillError("the YAML at the top has no name and description")
    name, description = meta.get("name"), meta.get("description")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise SkillError("needs a name made of letters, digits, dots, dashes and underscores")
    if not isinstance(description, str) or not description.strip():
        raise SkillError("needs a description")
    # One line, because the description becomes a list item in the system prompt.
    short = " ".join(description.split())[:_MAX_DESCRIPTION]
    return Skill(name, short, match[2].strip(), folder)
