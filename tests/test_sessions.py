from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from dalal.core.context import Session
from dalal.core.messages import Message, OpaqueBlock, TextBlock, ToolResultBlock, Usage
from dalal.storage.sessions import SessionError, SessionInfo, SessionStore, export_markdown
from tests.fakes import call


def talk(text: str = "hello") -> Session:
    return Session(
        messages=[
            Message.user(text),
            Message(
                role="assistant",
                blocks=(OpaqueBlock(provider="p", data={"s": "x"}), call("read", path="a")),
            ),
            Message(role="user", blocks=(ToolResultBlock(call_id="c1", content="```\nx"),)),
            Message(role="assistant", blocks=(TextBlock(text="done"),)),
        ],
        last_request=text,
        last_usage=Usage(input_tokens=5),
        prefix_digest="d",
    )


def info(folder: str = "here") -> SessionInfo:
    return SessionInfo("", folder, "anthropic", "m")


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    return SessionStore(tmp_path / "data" / "s.db", redact=lambda s: s.replace("SECRET", "[r]"))


def test_round_trip(store: SessionStore, tmp_path: Path) -> None:
    session = talk()
    store.save(session, info())
    loaded, about = store.load(session.id[:8])
    assert loaded == session
    assert (about.id, about.title, about.folder) == (session.id, "hello", "here")
    if os.name != "nt":
        assert (tmp_path / "data" / "s.db").stat().st_mode & 0o077 == 0


def test_update_keeps_title_and_creation_time(store: SessionStore) -> None:
    session = talk("first request")
    store.save(session, info())
    (before,) = store.list()
    session.last_request = "second"
    store.save(session, info())
    (after,) = store.list()
    assert (after.title, after.created) == ("first request", before.created)
    assert after.updated >= before.updated


def test_list_by_folder_newest_first(store: SessionStore) -> None:
    for text, folder in (("a", "x"), ("b", "y"), ("c", "x")):
        store.save(talk(text), info(folder))
    assert [i.title for i in store.list(Path("x"))] == ["c", "a"]
    assert len(store.list()) == 3
    store.save(Session(), info())
    assert len(store.list()) == 3


def test_keys_are_removed_along_with_the_opaque_blocks_tied_to_them(
    store: SessionStore, tmp_path: Path
) -> None:
    session = talk("my key is SECRET")
    store.save(session, info())
    assert b"SECRET" not in (tmp_path / "data" / "s.db").read_bytes()
    loaded, _ = store.load(session.id)
    assert loaded.messages[0].text == "my key is [r]"
    assert all(b.type != "opaque" for m in loaded.messages for b in m.blocks)
    assert "SECRET" in session.messages[0].text  # the live conversation is untouched


def test_problems(store: SessionStore, tmp_path: Path) -> None:
    for bad in ("abc", "%%%%", "ffffffff"):
        with pytest.raises(SessionError):
            store.load(bad)
    path = tmp_path / "data" / "s.db"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(SessionError, match="newer"):
        store.list()
    path.write_bytes(b"not a database" * 100)
    with pytest.raises(SessionError, match="Cannot use"):
        store.list()


def test_export() -> None:
    text = export_markdown(talk(), info())
    assert "## You\n\nhello" in text and "### Tool: read" in text and "## Dalal\n\ndone" in text
    assert "````\n```\nx\n````" in text  # a longer fence keeps the content inside
