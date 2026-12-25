"""`@file` in a message, and going on with an earlier chat."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from dalal.cli.mentions import (
    FileList,
    MentionCompleter,
    attach,
    best_matches,
    typed_part,
)
from dalal.core.context import Session
from dalal.core.messages import Message, OpaqueBlock, TextBlock
from dalal.storage.sessions import SessionInfo, SessionStore
from tests.fakes import call, reply
from tests.test_cli_repl import Rig


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    for name, text in {
        "src/app.py": "print('app')\n",
        "src/deep/apply.py": "x = 1",
        "my notes.txt": "one\ntwo\n",
        "node_modules/app.js": "no",
        "key.txt": "the-secret-key",
        "logo.bin": "\0\0",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "outside.txt").write_text("a secret plan", encoding="utf-8")
    return root


def redact(text: str) -> str:
    return text.replace("the-secret-key", "[redacted]")


def test_attach(project: Path) -> None:
    text = 'Compare @src/app.py, (not me@src/app.py) with @"my notes.txt" and @src/app.py.'
    result = attach(text, project, redact)
    assert result.text.startswith(text + "\n\n") and result.problems == []
    assert result.added == ["src/app.py, 1 line", "my notes.txt, 2 lines"]
    assert typed_part(result.text) == text == typed_part(text)
    assert result.text.count("print('app')") == 1 and "one\ntwo" in result.text


@pytest.mark.parametrize("text", ["ask @someone", "a@b.c", "@property", "@", "@src", "@\0x"])
def test_words_that_name_no_file_are_left_alone(project: Path, text: str) -> None:
    result = attach(text, project, redact)
    assert (result.text, result.added, result.problems) == (text, [], [])


def test_what_is_not_attached(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    result = attach(f"@../outside.txt @{outside.as_posix()} @logo.bin", project, redact)
    assert "secret plan" not in result.text and result.added == []
    assert len(result.problems) == 2 and "outside this folder" in result.problems[0]
    assert "binary" in result.problems[1]


def test_a_link_out_of_the_folder_is_not_followed(project: Path, tmp_path: Path) -> None:
    try:
        (project / "link.txt").symlink_to(tmp_path / "outside.txt")
    except OSError:
        pytest.skip("links need a permission here")
    assert "secret plan" not in attach("@link.txt", project, redact).text
    assert "link.txt" not in FileList(project).names()


def test_keys_fences_and_long_files(project: Path) -> None:
    (project / "a.md").write_text("```\ncode\n```", encoding="utf-8")
    for name in ("b.txt", "c.txt", "d.txt"):
        (project / name).write_text("z" * 60_000, encoding="utf-8")
    result = attach("@key.txt @a.md @b.txt @c.txt @d.txt", project, redact)
    assert "the-secret-key" not in result.text and "[redacted]" in result.text
    assert "````\n```\ncode" in result.text and "cut because it is long" in result.added[2]
    assert "too long together" in result.problems[0]
    assert len(result.text) < 101_000


def test_suggestions(project: Path) -> None:
    names = FileList(project).names()
    assert "node_modules/app.js" not in names and "src/deep/apply.py" in names
    assert best_matches(names, "app") == ["src/app.py", "src/deep/apply.py"]
    assert best_matches(names, "SRC\\d")[0] == "src/deep/apply.py"
    assert best_matches(names, "sdap") == ["src/deep/apply.py"]
    assert best_matches(names, "(") == []

    def offered(text: str) -> list[str]:
        completer = MentionCompleter(FileList(project))
        return [c.text for c in completer.get_completions(Document(text), CompleteEvent())]

    assert offered("see @note") == ['@"my notes.txt"'] == offered('see @"my n')
    assert offered("me@app") == [] == offered("see @app ")


def test_the_list_is_read_again_after_a_while(project: Path) -> None:
    now = [0.0]
    files = FileList(project, clock=lambda: now[0])
    before = len(files.names())
    (project / "new.py").write_text("")
    assert len(files.names()) == before
    now[0] = 10
    assert len(files.names()) == before + 1


async def test_choosing_a_file_while_typing(project: Path) -> None:
    """Enter takes the first suggestion and stays in the line. The next one sends it."""
    rig = Rig(reply("one"), reply("two"), folder=project)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chat = asyncio.create_task(rig.repl.run())

        def offered() -> bool:
            state = rig.repl._prompt and rig.repl._prompt.default_buffer.complete_state
            return bool(state and state.completions)

        def typed() -> str:
            return rig.repl._prompt.default_buffer.text if rig.repl._prompt else ""

        def asked(count: int) -> bool:
            return len(rig.providers[0].requests) == count and not typed()

        steps: list[tuple[str, Callable[[], bool]]] = [
            ("explain @appl", offered),
            ("\r", lambda: typed().endswith("apply.py ")),
            ("now\r", lambda: asked(1)),
            ("and @src/app.py", offered),
            ("\r", lambda: asked(2)),
        ]
        for keys, happened in steps:
            pipe.send_text(keys)
            async with asyncio.timeout(10):
                while not happened():
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)  # for the prompt to come back
        pipe.send_text("/exit\r")
        await asyncio.wait_for(chat, 5)
    first, second = (m[-1].text for m in rig.providers[0].requests)
    assert first.startswith("explain @src/deep/apply.py now\n") and "x = 1" in first
    assert second.startswith("and @src/app.py\n") and "print('app')" in second
    assert "attached src/deep/apply.py, 1 line" in rig.printed()


async def test_only_typed_text_attaches_files(project: Path) -> None:
    rig = Rig(reply("one"), folder=project)
    await rig.repl.send("@src/app.py")
    assert typed_part(rig.providers[0].requests[0][-1].text) == "@src/app.py"


# --- /resume ---


def saved_chat(store: SessionStore, folder: Path, text: str, server: str = "") -> Session:
    secret = OpaqueBlock(provider="anthropic", data={})
    answer = Message(role="assistant", blocks=(secret, TextBlock(text=f"re: {text}")))
    session = Session([Message.user(text), answer], last_request=text, server=server)
    store.save(session, SessionInfo(session.id, str(folder), "anthropic", "m"))
    return session


async def test_resume(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.db")
    here = "anthropic@https://api.anthropic.com"
    first = saved_chat(store, tmp_path, "first " * 100, server=here)
    second = saved_chat(store, tmp_path, "second", server="azure@https://r.example")
    other = saved_chat(store, tmp_path / "else", "elsewhere")
    rig = Rig(
        *(reply("", call("write")), reply("ok"), reply("a"), reply("b")),
        answers=("Always", second.id),
        folder=tmp_path,
        store=store,
    )
    await rig.send("now")
    text = await rig.send("/resume")
    assert rig.prompts.offered[-1] == ["second", " ".join(["first"] * 100)[:80]]
    assert "You asked: second" in text and "re: second" in text
    assert rig.repl.agent.policy._remembered == set()  # given for the other chat
    await rig.send("more")
    # Another server wrote it, so what only that server can read is gone.
    assert len(rig.providers[0].requests[-1][1].blocks) == 1

    long = await rig.send(f"/resume {first.id[:8]}")
    assert "..." in long and len(long) < 1500
    await rig.send("more")
    assert len(rig.providers[0].requests[-1][1].blocks) == 2

    assert "belongs to" in await rig.send(f"/resume {other.id}")
    assert "No session" in await rig.send("/resume ffffffff0")
    assert rig.repl.session.id == first.id
    assert "No other saved chats" in await Rig(folder=Path("empty"), store=store).send("/resume")


async def test_an_old_saved_chat_still_loads(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s.db")
    session = saved_chat(store, tmp_path, "old")
    with store._open() as db:
        db.execute("UPDATE sessions SET data = json_remove(data, '$.server')")
    loaded, _ = store.load(session.id)
    loaded.use_server("anywhere")
    assert len(loaded.messages[1].blocks) == 2
