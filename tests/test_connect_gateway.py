"""Messages go through the real agent and come back to where they came from."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from dalal.connect.adapter import BaseChannelAdapter, Context
from dalal.connect.config import ConnectSettings
from dalal.connect.models import (
    Capability,
    ConnectError,
    DeliveryError,
    MessageAttachment,
    SetupError,
)
from dalal.storage.config import merge
from dalal.tools import builtin_tools
from tests.connect_rig import FRIEND, OWNER, STRANGER, MemoryApp, Rig, settings_with, until
from tests.fakes import FakeTools, HangAfter, call, reply

EDITS = frozenset({Capability.TEXT, Capability.MESSAGE_EDIT, Capability.BUTTONS, Capability.FILE})


def acts(text: str = "done") -> tuple[Any, Any]:
    return reply("", call("write", path="a")), reply(text)


async def test_a_message_reaches_the_model_and_the_answer_comes_back(tmp_path: Path) -> None:
    async with Rig(tmp_path, reply("Hello **you**")).running() as rig:
        await rig.write("hi there", message_id="m1")
        (answer,) = rig.app.sent
        assert (answer.text, answer.chat_id, answer.reply_to) == ("Hello **you**", OWNER, "m1")
        asked = rig.provider.requests[0][-1].text
        assert asked.startswith("hi there") and "from Telegram" in asked
    assert rig.app.closed and rig.store.gateway() is None


async def test_strangers_get_nowhere(tmp_path: Path) -> None:
    async with Rig(tmp_path).running() as rig:
        for text in ("do it", "/status", "/approve 00000000"):
            await rig.write(text, STRANGER, username="Eve")
        assert rig.provider.requests == [] and len(rig.app.sent) == 1  # told once
        assert STRANGER in rig.app.said()
        (refused,) = rig.store.refused()
        assert (refused.user, refused.name) == (STRANGER, "Eve")
        # Files of strangers are not even fetched.
        fetched: list[Path] = []

        async def fetch(path: Path) -> None:
            fetched.append(path)

        await rig.write("x", STRANGER, attachments=[MessageAttachment(kind="image", fetch=fetch)])
        assert fetched == []


async def test_groups_need_a_mention_and_permission(tmp_path: Path) -> None:
    settings = settings_with(allowed_groups=["-5"])
    async with Rig(tmp_path, reply("yes"), settings=settings).running() as rig:
        await rig.write("chatter", chat_id="-5", is_group=True, addressed=False)
        await rig.write("in another group", chat_id="-6", is_group=True)
        assert rig.app.sent == []
        await rig.write("now you", chat_id="-5", is_group=True)
        assert rig.app.said("-5") == "yes"


async def test_messages_run_once(tmp_path: Path) -> None:
    async with Rig(tmp_path, reply("one")).running() as rig:
        for _ in range(3):
            await rig.write("go", message_id="same")
        assert len(rig.provider.requests) == 1


async def test_old_long_and_many_messages(tmp_path: Path) -> None:
    settings = settings_with()
    settings.messages_per_minute = 3
    async with Rig(tmp_path, settings=settings).running() as rig:
        await rig.write("delete it", timestamp=time.time() - 9000)
        await rig.write("x" * 30_000)
        for _ in range(4):
            await rig.write("/status")
        said = rig.app.said()
        assert "not running when you wrote" in said and "too long" in said
        assert said.count("too fast") == 1 and said.count("Now: ready") == 1
        assert rig.provider.requests == []


# --- questions ---


async def test_approve(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts()).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        id = await rig.asked()
        assert rig.tools.calls == [] and rig.app.sent[-1].buttons[0].data == f"approve:{id}"
        await rig.write(f"/approve {id}")
        assert rig.tools.calls == [("write", {"path": "a"})]
        assert "done" in rig.app.said() and "approved" in rig.events()
        await rig.write(f"/approve {id}")  # a second time does nothing
        assert len(rig.tools.calls) == 1 and "no such question" in rig.app.said()


async def test_reject(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts("ok, not")).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        await rig.write(f"/reject {await rig.asked()}")
        assert rig.tools.calls == [] and "rejected" in rig.events()


async def test_nobody_else_can_approve(tmp_path: Path) -> None:
    settings = settings_with(allowed_groups=["-5"], session_scope="chat")
    group: dict[str, Any] = {"chat_id": "-5", "is_group": True}
    async with Rig(tmp_path, *acts(), settings=settings).running() as rig:
        await rig.app.handle_incoming(rig.message("write it", **group))
        id = await rig.asked()
        await rig.app.handle_incoming(rig.message(f"/approve {id}", FRIEND, **group))
        await rig.app.handle_incoming(rig.message(f"/approve {id}"))  # the owner, elsewhere
        await rig.app.handle_incoming(rig.message("/approve ffffffff", **group))
        await until(lambda: rig.events().count("approval refused") == 3)
        assert rig.tools.calls == []
        await rig.write(f"/approve {id}", **group)
        assert len(rig.tools.calls) == 1


async def test_a_question_runs_out(tmp_path: Path) -> None:
    settings = settings_with()
    settings.approval_minutes = 0.002
    async with Rig(tmp_path, *acts(), settings=settings).running() as rig:
        await rig.write("write it")
        assert rig.tools.calls == [] and "approval expired" in rig.events()


async def test_what_cannot_be_shown_whole_is_refused(tmp_path: Path) -> None:
    script = reply("", call("write", path="x" * 90_000)), reply("ok")
    async with Rig(tmp_path, *script).running() as rig:
        await rig.write("write it")
        assert rig.tools.calls == [] and "too long to show" in rig.app.said()
        assert "/approve" not in rig.app.said()


async def test_a_question_that_does_not_arrive_is_a_no(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts()).running() as rig:
        rig.app.failures = [DeliveryError("blocked")]
        await rig.write("write it")
        assert rig.tools.calls == [] and "approval not delivered" in rig.events()


async def test_hidden_characters_are_shown_in_questions(tmp_path: Path) -> None:
    script = reply("", call("write", path="a\u202etxt.exe")), reply("ok")
    async with Rig(tmp_path, *script).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        id = await rig.asked()
        assert "\u202e" not in rig.app.said() and "202e" in rig.app.said()
        await rig.write(f"/reject {id}")


async def test_waiting_people_do_not_block_others(tmp_path: Path) -> None:
    settings = settings_with()
    settings.defaults.max_concurrent_tasks = 1
    script = reply("", call("write", path="a")), reply("for friend"), reply("done")
    async with Rig(tmp_path, *script, settings=settings).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        id = await rig.asked()
        await rig.app.handle_incoming(rig.message("hi", FRIEND))
        await until(lambda: "for friend" in rig.app.said(FRIEND))
        await rig.write(f"/approve {id}")
        assert "done" in rig.app.said(OWNER)


# --- conversations ---


async def test_people_do_not_see_each_other(tmp_path: Path) -> None:
    script = reply("noted"), reply("nothing"), reply("your cat")
    async with Rig(tmp_path, *script).running() as rig:
        await rig.write("my cat is Tom")
        await rig.write("what do you know?", FRIEND)
        assert "Tom" not in str(rig.provider.requests[1])
        await rig.write("/history", FRIEND)
        await rig.write("/resume", FRIEND)
        assert "Tom" not in rig.app.said(FRIEND)
        await rig.write("and I?")
        assert "Tom" in str(rig.provider.requests[2])


async def test_new_resume_and_restart(tmp_path: Path) -> None:
    async with Rig(tmp_path, reply("noted")).running() as rig:
        await rig.write("my cat is Tom")
        first = rig.store.chats(next(iter(rig.gateway.desk._open)))[0]
        await rig.write("/mode chat")
    async with Rig(tmp_path, reply("Tom"), reply("?"), reply("Tom again")).running() as rig:
        await rig.write("which cat?")
        assert "my cat is Tom" in str(rig.provider.requests[0])
        assert rig.provider.allow_tools_seen == [False]  # the chosen mode is kept too
        await rig.write("/new")
        await rig.write("which cat?")
        assert "my cat is Tom" not in str(rig.provider.requests[1])
        await rig.write(f"/resume {first[:8]}", FRIEND)
        assert "no earlier chat" in rig.app.said(FRIEND)
        await rig.write(f"/resume {first[:8]}")
        await rig.write("which cat?")
        assert "my cat is Tom" in str(rig.provider.requests[2])


async def test_cancel(tmp_path: Path) -> None:
    async with Rig(tmp_path, HangAfter()).running() as rig:
        await rig.app.handle_incoming(rig.message("think"))
        await until(lambda: rig.provider.requests)
        await rig.app.handle_incoming(rig.message("and then this"))
        await rig.write("/cancel")
        assert "Cancelled." in rig.app.said() and len(rig.provider.requests) == 1


async def test_commands(tmp_path: Path) -> None:
    settings = settings_with(user_commands={FRIEND: ["status"]})
    async with Rig(tmp_path, settings=settings).running() as rig:
        saved = merge({"provider": "openai_compat", "model": "big"})
        rig.profiles = {"Work": saved}
        for text in ("/start", "/help", "/tools", "/mcp", "/skills", "/history", "/nonsense"):
            await rig.write(text)
        await rig.write("/mode auto")
        await rig.write("/mode admin")
        await rig.write("/model work")
        said = rig.app.said()
        for part in ("/approve - ", "write - changes files", "no MCP servers", "no skills"):
            assert part in said
        assert "do not know /nonsense" in said and "You may not use auto" in said
        assert "Now using Work" in said and rig.provider.requests == []
        await rig.write("/model work", FRIEND)
        assert "You may not use /model" in rig.app.said(FRIEND)


async def test_tasks_only_read_and_their_answers_come_back(tmp_path: Path) -> None:
    async with Rig(tmp_path).running() as rig:
        await rig.write("/task add every day at 9 summarise the news")
        (task,) = rig.tasks.list()
        assert "shell" not in task.tools and "write_file" not in task.tools
        await rig.write("/task", FRIEND)
        assert "no tasks" in rig.app.said(FRIEND)
        run = rig.tasks.start(task, time.time())
        assert run is not None
        rig.tasks.finish(run.id, "done", "All quiet.", "", time.time())
        await rig.gateway.tell_results()
        await rig.gateway.tell_results()
        assert rig.app.said(OWNER).count("All quiet.") == 1
        await rig.write(f"/task delete {task.name}")
        assert rig.tasks.list() == [] and rig.store.tasks() == {}


# --- showing the work ---


async def test_progress_is_shown_by_changing_messages(tmp_path: Path) -> None:
    script = reply("", call("read", path="a")), reply("finished")
    async with Rig(tmp_path, *script, abilities=EDITS).running() as rig:
        await rig.write("look")
        assert rig.app.sent[0].text == "… read"
        assert ("1", "✓ read") in rig.app.edits and rig.app.sent[-1].text == "finished"


async def test_failures_and_keys_stay_inside(tmp_path: Path) -> None:
    script = reply("", call("boom")), reply("the key is sk-secret-value-1")
    async with Rig(tmp_path, *script).running() as rig:
        rig.redact.add("sk-secret-value-1")
        await rig.write("look")
        rig.provider.script.append(RuntimeError("C:/private/path"))
        await rig.write("again")
        said = rig.app.said()
        assert "kaput" not in said and "sk-secret" not in said and "[redacted]" in said
        assert "private" not in said and "went wrong inside" in said


async def test_files_come_and_go(tmp_path: Path) -> None:
    async def fetch(path: Path) -> None:
        path.write_text("three apples")

    script = reply("", call("send_file", path="out.txt")), reply("sent")
    async with Rig(tmp_path, *script, abilities=EDITS).running() as rig:
        (rig.folder / "out.txt").write_text("x")
        file = MessageAttachment(kind="document", name="list.txt", fetch=fetch)
        await rig.write("count", attachments=[file])
        asked = rig.provider.requests[0][-1].text
        assert "three apples" in asked and ".dalal/inbox/" in asked
        assert [p.name for p in rig.app.files] == ["out.txt"]


async def test_the_real_file_tools_are_asked_about(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    script = reply("", call("write_file", path="n.txt", content="hi")), reply("written")
    tools = builtin_tools(tmp_path / "work")
    async with Rig(tmp_path, *script, tools=tools).running() as rig:
        await rig.app.handle_incoming(rig.message("make a note"))
        id = await rig.asked()
        assert "n.txt" in rig.app.said() and not (rig.folder / "n.txt").exists()
        await rig.write(f"/approve {id}")
        assert (rig.folder / "n.txt").read_text() == "hi"


async def test_sending_is_tried_again(tmp_path: Path) -> None:
    async with Rig(tmp_path, reply("at last")).running() as rig:
        rig.app.failures = [DeliveryError("slow down", retry_after=0.01)]
        await rig.write("hi")
        assert rig.app.said() == "at last"


# --- life of the gateway ---


async def test_an_unhealthy_app_is_connected_again(tmp_path: Path) -> None:
    async with Rig(tmp_path, reply("back")).running() as rig:
        first = rig.app
        first.healthy = False
        await until(lambda: len(rig.apps) == 2 and rig.gateway.states()["telegram"] == "connected")
        assert first.closed
        await rig.write("hi")
        assert rig.app.said() == "back"


async def test_one_broken_app_does_not_stop_another(tmp_path: Path) -> None:
    both = settings_with()
    both.channels.irc.enabled = True
    both.channels.irc.server = "irc.example.net"
    tries: list[str] = []
    apps: list[MemoryApp] = []

    def build(name: str, context: Context) -> BaseChannelAdapter:
        if name == "irc":
            tries.append(name)
            raise RuntimeError("boom") if len(tries) < 3 else SetupError("wrong password")
        apps.append(MemoryApp(context, frozenset({Capability.TEXT})))
        return apps[-1]

    rig = Rig(tmp_path, reply("fine"), settings=both, build=build)
    rig.apps = apps
    async with rig.running():
        await until(lambda: rig.gateway.states()["irc"] == "failed: wrong password")
        await asyncio.sleep(0.1)
        assert len(tries) == 3  # a wrong password is not tried over and over
        await rig.write("hi")
        assert rig.app.said() == "fine"
        rig.store.order("restart irc")
        await until(lambda: len(tries) == 4)


async def test_only_one_runs_and_stop_is_heard(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    task = asyncio.create_task(rig.gateway.run())
    await until(lambda: rig.gateway.states().get("telegram") == "connected")
    with pytest.raises(SetupError, match="runs already"):
        await Rig(tmp_path).gateway.run()
    rig.store.order("stop")
    await asyncio.wait_for(task, 10)
    assert rig.app.closed


async def test_stopping_ends_the_work_cleanly(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts()).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        await rig.asked()
    assert rig.tools.calls == [] and "stopped" in rig.events()
    (saved,) = rig.sessions.list()
    assert rig.sessions.load(saved.id)[0].messages  # and it can be resumed


async def test_who_is_taken_off_the_list_is_stopped(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts()).running() as rig:
        await rig.app.handle_incoming(rig.message("write it"))
        id = await rig.asked()
        rig.settings = settings_with(allowed_users=[FRIEND])
        rig.store.order("reload")
        await until(lambda: rig.gateway.desk.working == 0)
        await rig.write(f"/approve {id}")
        assert rig.tools.calls == []


async def test_nothing_turned_on(tmp_path: Path) -> None:
    with pytest.raises(ConnectError, match="dalal connect add"):
        await Rig(tmp_path, settings=ConnectSettings()).gateway.run()


async def test_the_log_holds_no_messages(tmp_path: Path) -> None:
    async with Rig(tmp_path, *acts("private answer")).running() as rig:
        await rig.app.handle_incoming(rig.message("private request"))
        await rig.write(f"/approve {await rig.asked()}")
    log = json.dumps(rig.audit.last(100))
    assert "approved" in log and "private" not in log


def test_the_rig_uses_harmless_tools() -> None:
    assert FakeTools().calls == []
