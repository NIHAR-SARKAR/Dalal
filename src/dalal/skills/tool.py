"""The load_skill tool."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dalal.core.ports import Preview, Risk, ToolCheck, ToolInputError, ToolResult, ToolSpec
from dalal.skills.loader import Skill

NAME = "load_skill"


def skill_text(skill: Skill) -> str:
    return (
        f"Skill: {skill.name}\nFolder: {skill.folder}\n"
        f"Paths in this skill are relative to that folder.\n\n{skill.body}"
    )


class SkillTools:
    """Implements ToolSource. Offers nothing when there are no skills."""

    def __init__(self, skills: Sequence[Skill]) -> None:
        self._skills = {skill.name: skill for skill in skills}

    async def list_tools(self) -> list[ToolSpec]:
        if not self._skills:
            return []
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": list(self._skills)}},
            "required": ["name"],
            "additionalProperties": False,
        }
        description = "Get the full instructions of a skill listed in the system prompt."
        return [ToolSpec(NAME, description, schema, Risk.READ)]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return ToolCheck(Risk.READ, Preview(f"Load skill {self._find(args).name}"), NAME)

    async def call(
        self, name: str, args: dict[str, Any], *, allowed_paths: frozenset[Path] = frozenset()
    ) -> ToolResult:
        return ToolResult(skill_text(self._find(args)), is_trusted=True)

    def _find(self, args: dict[str, Any]) -> Skill:
        skill = self._skills.get(name) if isinstance(name := args.get("name"), str) else None
        if skill is None:
            raise ToolInputError(f"unknown skill; choose from: {', '.join(self._skills)}")
        return skill
