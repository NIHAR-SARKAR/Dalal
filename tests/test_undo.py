"""Undoing what a turn did to files, and the tokens shown after it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dalal.cli.mentions import typed_part
from dalal.cli.render import describe_usage, short_number
from dalal.core.messages import Usage
from dalal.tools import builtin_tools
from dalal.tools.undo import UndoLog
from tests.fakes import call, reply
from tests.test_cli_repl import Rig


def put(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_files_come_back_byte_for_byte(tmp_path: Path) -> None:
    log = UndoLog()
    odd = put(tmp_path, "odd.bin", b"\xef\xbb\xbfa\r\nb\n\xff")
    log.begin("first", "s")
    log.write(odd, b"one")
    log.write(odd, b"two")  # the turn began with the original, not with "one"
    new = tmp_path / "a" / "b" / "new.txt"
    log.write(new, b"x")
    log.begin("only talk", "s")
    turn = log.last()
    assert turn is not None and turn.request == "first"
    assert log.undo(turn, list(turn.files.values())) == []
    assert odd.read_bytes() == b"\xef\xbb\xbfa\r\nb\n\xff"
    assert not (tmp_path / "a").exists() and log.last() is None


def test_folders_with_other_files_stay(tmp_path: Path) -> None:
    log = UndoLog()
    log.write(tmp_path / "a" / "new.txt", b"x")
    other = put(tmp_path, "a/mine.txt", b"y")
    turn = log.last()
    assert turn is not None
    log.undo(turn, list(turn.files.values()))
    assert other.exists() and not (tmp_path / "a" / "new.txt").exists()


def test_a_link_put_in_its_place_is_not_followed(tmp_path: Path) -> None:
    log = UndoLog()
    path, target = put(tmp_path, "f.txt", b"old"), put(tmp_path, "target.txt", b"new")
    log.write(path, b"new")
    path.unlink()
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("links need a permission here")
    turn = log.last()
    assert turn is not None
    ((_, reason),) = log.undo(turn, list(turn.files.values()))
    assert "link" in reason and target.read_bytes() == b"new"


def test_the_oldest_are_dropped_when_there_is_too_much(tmp_path: Path) -> None:
    log = UndoLog(max_bytes=25)
    for name in ("a", "b", "c"):
        log.begin(name, "s")
        log.write(tmp_path / name, b"0123456789")
    kept = []
    while turn := log.last():
        kept.append(turn.request)
        log.undo(turn, list(turn.files.values()))
    assert kept == ["c", "b"]


def test_odd_files(tmp_path: Path) -> None:
    log = UndoLog(max_bytes=5)
    big, small = put(tmp_path, "big", b"0123456789"), put(tmp_path, "small", b"a")
    log.write(big, b"x")  # too large to remember, and the user is told
    log.write(small, b"b")
    turn = log.last()
    assert turn is not None and [p.name for p in turn.files] == ["small"]
    assert "big" in turn.other_tools[0] and big.read_bytes() == b"x"
    small.unlink()
    small.mkdir()  # a folder took its place
    (change,) = turn.files.values()
    assert not change.is_as_left() and len(log.undo(turn, [change])) == 1


# --- in a chat ---


def chat(tmp_path: Path, *script: Any, answers: tuple[Any, ...]) -> Rig:
    log = UndoLog()
    rig = Rig(*script, answers=answers, folder=tmp_path, tools=builtin_tools(tmp_path, undo=log))
    rig.repl.undo = log
    rig.repl.agent.policy.mode = rig.repl.agent.policy.mode.AUTO
    return rig


async def test_undo_in_a_chat(tmp_path: Path) -> None:
    old = put(tmp_path, "old.txt", b"before\n")
    write = call("edit_file", "1", path="old.txt", old_text="before", new_text="after")
    create = call("write_file", "2", path="sub/new.txt", content="x")
    rig = chat(
        tmp_path,
        *(reply("", write, create), reply("done"), reply("fine"), reply("ok")),
        answers=("No", "Yes"),
    )
    assert "Nothing to undo" in await rig.send("/undo")
    await rig.send("change  things")
    assert old.read_bytes() == b"after\n"

    text = await rig.send("/undo")  # answered with No
    assert 'by "change things"' in text and "old.txt  put back" in text
    assert "sub/new.txt  delete, it was new" in text and old.read_bytes() == b"after\n"
    assert "Undid the changes to 2 files" in await rig.send("/undo")
    assert old.read_bytes() == b"before\n" and not (tmp_path / "sub").exists()

    await rig.send("go on", "and on")
    assert typed_part(rig.providers[0].requests[-2][-1].text) == "go on"
    told, later = (r[-1].text for r in rig.providers[0].requests[-2:])
    assert (
        told.startswith("go on\n") and "the user undid your changes" in told and "old.txt" in told
    )
    assert later == "and on" and "Nothing to undo" in await rig.send("/undo")


async def test_later_changes_are_not_lost_without_asking(tmp_path: Path) -> None:
    calls = [call("write_file", n, path=f"{n}.txt", content="x") for n in ("a", "b")]
    shell = call("shell", "c", command="echo hi")
    rig = chat(
        tmp_path,
        reply("", *calls, shell),
        reply("done"),
        answers=("Yes", "Yes", "No", "No", "Yes"),  # the first one is for the command
    )
    await rig.send("go")
    put(tmp_path, "a.txt", b"mine")
    text = await rig.send("/undo")
    assert "a.txt  delete, it was new, but it was changed again since" in text
    assert "It also used shell" in text and "1 file." in text
    assert (tmp_path / "a.txt").read_bytes() == b"mine" and not (tmp_path / "b.txt").exists()
    await rig.send("/undo")  # only the changed one is left, and the answer is No
    assert (tmp_path / "a.txt").exists()
    await rig.send("/undo")
    assert not (tmp_path / "a.txt").exists() and rig.prompts.answers == []


# --- tokens ---


def test_token_line() -> None:
    assert [short_number(n) for n in (0, 950, 1234, 48_200, 1_300_000)] == [
        *("0", "950", "1.2k", "48k", "1.3M")
    ]
    assert describe_usage(Usage()) == ""
    used = Usage(input_tokens=200, output_tokens=40, cache_read_tokens=9000, cache_write_tokens=800)
    assert describe_usage(used) == "10k tokens in (9.0k from cache), 40 out"
    assert used.since(Usage(output_tokens=30)).output_tokens == 10


async def test_a_turn_shows_only_its_own_tokens(tmp_path: Path) -> None:
    rig = Rig(reply("", call("read")), reply("one"), reply("two"))
    first, second = await rig.send("a"), await rig.send("b")
    total = rig.repl.session.total_usage
    each = total.output_tokens // 3
    assert f"{2 * each} out" in first and f", {each} out" in second
