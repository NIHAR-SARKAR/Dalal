"""What Dalal knows about the user: the files, /profile and the `remember` tool."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from dalal.cli.prompts import Cancelled
from dalal.core.context import build_system_prompt
from dalal.core.ports import ToolInputError
from dalal.storage.about import LIMITS, MEMORY, RULES, SOUL, USER, About, AboutError, Detail
from dalal.storage.secrets import Redactor
from dalal.tools.memory import MemoryTools
from tests.fakes import call, reply
from tests.test_cli_repl import Rig

DAY = date(2026, 12, 24)


@pytest.fixture
def about(tmp_path: Path) -> About:
    return About(tmp_path / "workspace", Redactor())


def test_details_are_lines_that_people_can_edit(about: About) -> None:
    assert about.known() == "" and about.instructions() == [] and about.details() == []
    about.set_detail("Name", "Asha  Rao")
    about.set_detail("Links", "https://example.com/asha")
    path = about.path(USER)
    path.write_text(path.read_text() + "\nI like tea.\n- City:\n", encoding="utf-8")
    about.set_detail("name", "Asha")
    assert about.details() == [Detail("name", "Asha"), Detail("Links", "https://example.com/asha")]
    assert "I like tea." in about.known() and "City" not in about.known()
    about.set_detail("Links", "")
    assert [d.label for d in about.details()] == ["name"]
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_memory_and_forgetting(about: About) -> None:
    assert about.remember("Works in  the mornings", DAY) == "Works in the mornings (2026-12-24)"
    about.remember("Has a dog called Moti", DAY)
    with pytest.raises(AboutError, match="already"):
        about.remember("works in the mornings", DAY)
    assert about.matching("dog moti") == ["Has a dog called Moti (2026-12-24)"]
    assert about.matching("  ") == []
    about.forget(about.matching("dog"))
    assert about.facts() == ["Works in the mornings (2026-12-24)"]


@pytest.mark.parametrize(
    "text",
    ["my password is hunter2", "PIN: 1234", "api key = abc", "use ghp_" + "a1" * 20, "x" * 501],
)
def test_secrets_and_long_texts_are_not_saved(about: About, text: str) -> None:
    with pytest.raises(AboutError):
        about.remember(text, DAY)
    with pytest.raises(AboutError):
        about.set_detail("Note", text)
    assert not about.folder.exists()
    about.remember("Uses a password manager", DAY)


def test_only_a_limited_part_goes_to_the_model(about: About) -> None:
    about.set_text(SOUL, "Be brief.")
    assert about.instructions() == [(str(about.path(SOUL)), "Be brief.")]
    memory = about.path(MEMORY)
    memory.parent.mkdir()
    memory.write_text("# Memory\n\n" + "".join(f"- fact {n:04}\n" for n in range(2_000)))
    known = about.known()
    assert len(known) <= LIMITS[MEMORY] and known.startswith("- fact ")
    assert known.endswith("fact 1999") and about.too_long() == [MEMORY]
    about.set_text(SOUL, "")
    assert not about.path(SOUL).exists()


def test_a_file_called_agents_is_read_too(about: About) -> None:
    about.folder.mkdir()
    (about.folder / "AGENTS.md").write_text("Always test.")
    assert about.text(RULES) == "Always test."


def test_the_model_gets_it_in_the_system_prompt() -> None:
    args: dict[str, Any] = {"folder": Path("x"), "system": "Linux", "shell": "bash"}
    assert "About the user" not in build_system_prompt(**args)
    text = build_system_prompt(**args, about_user="- Name: Asha", notes=["No web."])
    assert "# About the user" in text and "- Name: Asha" in text and "No web." in text


# --- in a chat ---


def rig_for(about: About, *script: Any, answers: tuple[Any, ...] = ()) -> Rig:
    rig = Rig(*script, answers=answers)
    rig.repl.about = about
    return rig


async def test_the_menu(about: About) -> None:
    rig = rig_for(
        about,
        reply("ok"),
        answers=(
            *("Your details", "Name", "Asha", "Something else", "Birthday", "1 May", "Done"),
            *("How Dalal talks", "short and friendly"),
            *("Remember something", "Standup is at 10"),
            *("Remember something", "my password is hunter2"),
            *("Your details", "Birthday", "-", "Done", "Done"),
        ),
    )
    text = await rig.send("/profile")
    assert "leave out anything secret" in text and "looks like a password" in text
    assert about.details() == [Detail("Name", "Asha")]
    assert about.text(SOUL) == "short and friendly" and len(about.facts()) == 1
    # The system prompt of this chat is fixed, so the model hears of it with the next message.
    await rig.send("hi")
    sent = rig.providers[0].requests[0][-1].text
    assert "Name: Asha" in sent and "short and friendly" in sent and "hunter2" not in sent


async def test_in_one_line(about: About) -> None:
    rig = rig_for(about, answers=(["Likes tea"],))
    assert "Email: me@example.com" in await rig.send("/profile set Email: me@example.com")
    await rig.send("/profile remember Likes tea")
    assert "Likes tea" in await rig.send("/profile show")
    assert "Nothing about coffee" in await rig.send("/profile forget coffee")
    assert "or add:" in await rig.send("/profile nonsense")


@pytest.mark.parametrize(("answer", "kept"), [("Yes", 1), ("No", 0)])
async def test_the_model_can_only_propose(about: About, answer: str, kept: int) -> None:
    rig = rig_for(
        about,
        *(reply("", call("remember", text="Likes tea")), reply("done")),
        answers=(answer,),
    )
    tools = MemoryTools()
    assert await tools.list_tools() == []  # where nobody can be asked, there is no such tool
    tools.ask = rig.repl.remember
    rig.repl.agent._sources = (tools,)
    assert "Likes tea" in await rig.send("/mode auto") + await rig.send("remember that I like tea")
    assert len(about.facts()) == kept
    with pytest.raises(ToolInputError):
        await tools.check("remember", {"text": 1})


async def remembering(about: About, *answers: Any, **args: str) -> str:
    """What the model is told after its call."""
    rig = rig_for(about, answers=answers)
    tools = MemoryTools()
    tools.ask = rig.repl.remember
    result = (await tools.call("remember", args)).content
    assert rig.prompts.answers == []
    return result


async def test_the_model_saves_to_the_file_that_fits(about: About) -> None:
    details = "Name: Asha\n- Email: a@example.com"
    said = await remembering(about, "Yes", text=details, where="details")
    assert "Name: Asha" in said and len(about.details()) == 2
    await remembering(about, "Yes", text="be brief", where="style")
    await remembering(about, "Yes", text="no jargon", where="style")
    assert about.text(SOUL) == "be brief\nno jargon"
    await remembering(about, "Yes", text="run the tests", where="rules")
    assert about.text(RULES) == "run the tests" and about.facts() == []
    again = await remembering(about, "Yes", text="be brief\nuse metres", where="style")
    assert "already saved" in again and "use metres" in about.text(SOUL)
    # Without a question, because it could not be saved.
    assert "with its name" in await remembering(about, text="Asha", where="details")
    assert "password" in await remembering(about, text="Likes tea\nmy PIN is 1234")
    # Any of it can be forgotten.
    assert "All that is known" in await remembering(about, action="forget", text="coffee")
    await remembering(about, "Yes", action="forget", text="email")
    await remembering(about, "Yes", action="forget", text="jargon")
    assert about.details() == [Detail("Name", "Asha")] and "jargon" not in about.text(SOUL)


async def test_dalal_asks_who_the_user_is(about: About) -> None:
    said = await remembering(about, "Asha", "", "Hindi", Cancelled, action="ask")
    assert about.details() == [Detail("Name", "Asha"), Detail("Language", "Hindi")]
    assert "Name: Asha" in said and "for all later chats" in said
    # The model can ask for other things. Enter keeps what is known.
    said = await remembering(about, "1 May", "", action="ask", text="- Birthday?\nName:")
    assert Detail("Birthday", "1 May") in about.details() and "Name" not in said
    assert "nothing was saved" in await remembering(about, Cancelled, action="ask")
    with pytest.raises(ToolInputError, match="ask"):
        await MemoryTools().check("remember", {"text": " "})
