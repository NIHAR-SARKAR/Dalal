from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dalal.core.context import build_system_prompt
from dalal.core.ports import ToolInputError
from dalal.skills.loader import Skill, SkillError, find_skills, parse_skill
from dalal.skills.tool import SkillTools
from dalal.storage.project import project_root, read_project, read_user_context


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def skill_md(name: str, description: str = "Does things", body: str = "Step 1") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"


def test_context_files_run_from_root_to_folder(tmp_path: Path) -> None:
    write(tmp_path / "AGENTS.md", "above the project")
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    for path in ("AGENTS.md", "DALAL.md", "a/AGENTS.md", "a/b/DALAL.md", "other/AGENTS.md"):
        write(root / path, path)
    project = read_project(root / "a" / "b")
    assert [text for _, text in project.context] == [
        "AGENTS.md",
        "DALAL.md",
        "a/AGENTS.md",
        "a/b/DALAL.md",
    ]
    assert project_root(tmp_path / "nowhere") == tmp_path / "nowhere"


def test_empty_project_needs_no_trust(tmp_path: Path) -> None:
    write(tmp_path / "AGENTS.md", "  \n")
    assert not read_project(tmp_path)


def test_fingerprint_follows_every_file(tmp_path: Path) -> None:
    prints = {read_project(tmp_path).fingerprint}
    for path, text in (
        (".dalal/config.yaml", "mode: chat"),
        ("AGENTS.md", "one"),
        ("AGENTS.md", "two"),
        (".agents/skills/s/SKILL.md", skill_md("s")),
        (".agents/skills/s/SKILL.md", skill_md("s", body="changed")),
    ):
        write(tmp_path / path, text)
        prints.add(read_project(tmp_path).fingerprint)
    assert len(prints) == 6


def test_links_out_of_the_project_are_ignored(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    secret = write(tmp_path / "secret" / "SKILL.md", skill_md("secret"))
    if sys.platform == "win32":
        import _winapi

        (root / ".agents/skills").mkdir(parents=True)
        _winapi.CreateJunction(str(secret.parent), str(root / ".agents/skills/x"))
    else:
        root.mkdir()
        (root / "AGENTS.md").symlink_to(secret)
    project = read_project(root)
    assert not project and "outside the project" in project.problems[0]


def test_skill_order_and_problems(tmp_path: Path) -> None:
    write(tmp_path / "one/a/SKILL.md", skill_md("same", "first"))
    write(tmp_path / "two/b/SKILL.md", skill_md("same", "second"))
    write(tmp_path / "two/c/SKILL.md", skill_md("other"))
    write(tmp_path / "two/d/SKILL.md", "no frontmatter")
    skills, problems = find_skills([tmp_path / "one", tmp_path / "missing", tmp_path / "two"])
    assert [(s.name, s.description) for s in skills] == [
        ("other", "Does things"),
        ("same", "first"),
    ]
    assert len(problems) == 1 and "---" in problems[0]


@pytest.mark.parametrize(
    "text",
    [
        "---\nname: a\n---\nx",
        "---\ndescription: a\n---\nx",
        "---\nname: a b\ndescription: c\n---\n",
        "---\n: [\n---\n",
        "---\n- a\n---\n",
        "---\nname: a",
    ],
)
def test_bad_skills(text: str) -> None:
    with pytest.raises(SkillError):
        parse_skill(text, Path())


def test_skill_description_becomes_one_line() -> None:
    skill = parse_skill("---\nname: a\ndescription: |\n  one\n  # two\n---\nbody", Path())
    assert (skill.description, skill.body) == ("one # two", "body")


async def test_load_skill() -> None:
    tools = SkillTools([Skill("a", "d", "the body", Path("where"))])
    (spec,) = await tools.list_tools()
    assert spec.input_schema["properties"]["name"]["enum"] == ["a"]
    result = await tools.call("load_skill", {"name": "a"})
    assert "the body" in result.content and "where" in result.content
    for args in ({"name": "b"}, {}, {"name": 1}):
        with pytest.raises(ToolInputError):
            await tools.check("load_skill", args)
    assert await SkillTools([]).list_tools() == []


def test_prompt_lists_skills_without_bodies_and_ends_with_the_closest_file(tmp_path: Path) -> None:
    write(tmp_path / "DALAL.md", "user rules")
    prompt = build_system_prompt(
        folder=tmp_path,
        system="Linux",
        shell="bash",
        instructions=[*read_user_context(tmp_path), ("near", "project rules")],
        skills=[("a", "does a")],
    )
    assert "- a: does a" in prompt
    assert prompt.index("user rules") < prompt.index("project rules")
    assert "# Skills" not in build_system_prompt(folder=tmp_path, system="x", shell="y")
