"""The tools scheduler, remember and research in a chat app, and who may do what with them."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dalal.cli import connecting, startup
from dalal.cli.commands import research as research_steps
from dalal.cli.commands.research import ResearchDesk
from dalal.connect.models import Capability
from dalal.core.context import SCHEDULER_NOTE, SCHEDULER_OFF_NOTE
from dalal.research.tool import ResearchArgs
from dalal.scheduler.store import Task
from dalal.scheduler.when import read_when
from dalal.storage import config as cfg
from dalal.storage.about import MEMORY
from tests.connect_rig import FRIEND, OWNER, Rig, settings_with
from tests.fakes import call, reply
from tests.test_cli_app import home  # noqa: F401  (fixture)

FILES = frozenset({Capability.TEXT, Capability.BUTTONS, Capability.FILE})


def terminal_task(rig: Rig, name: str = "backup") -> Task:
    plan = read_when("every day at 9:00", time.time()).plan
    assert plan is not None
    task = Task(name=name, request="copy it", plan=plan, folder=str(rig.folder), created=1.0)
    return rig.tasks.save(task, time.time())


def results(rig: Rig) -> str:
    """What the model got back from its tools."""
    return str(rig.provider.requests[-1])


def use(name: str = "scheduler", /, **args: Any) -> Any:
    return reply("", call(name, **args)), reply("ok")


async def test_the_owner_gets_all_tasks(tmp_path: Path) -> None:
    script = *use(action="list"), *use(action="list")
    async with Rig(tmp_path, *script).running() as rig:
        terminal_task(rig)
        await rig.write("show all my scheduled tasks")
        assert "backup: " in results(rig) and "copy it" in results(rig)
        assert "/approve" not in rig.app.said()  # it only reads
        await rig.write("show all scheduled tasks", FRIEND)
        assert "Nothing is scheduled" in results(rig)
        for text in ("/task", "/scheduler list", "/scheduler"):
            before = len(rig.app.sent)
            await rig.write(text)
            assert "backup: " in rig.app.sent[before].text
        await rig.write("/task backup", FRIEND)
        assert "There are none" in rig.app.said(FRIEND)


async def test_the_owner_can_be_named(tmp_path: Path) -> None:
    async with Rig(tmp_path, settings=settings_with(owner=int(FRIEND))).running() as rig:
        terminal_task(rig)
        await rig.write("/task")
        await rig.write("/task", FRIEND)
        assert "no tasks" in rig.app.said(OWNER) and "backup: " in rig.app.said(FRIEND)


async def test_planning_is_shown_whole_and_asked_about(tmp_path: Path) -> None:
    plan = {"action": "add", "request": "tidy up", "when": "every day at 8:00", "tools": ["write"]}
    settings = settings_with(permission_mode="auto")
    async with Rig(tmp_path, *use(**plan), *use(**plan), settings=settings).running() as rig:
        await rig.app.handle_incoming(rig.message("tidy up every day"))
        id = await rig.asked()  # also in the mode auto
        said = rig.app.said()
        assert "tidy up" in said and "8:00" in said and "Careful: it will use write" in said
        assert rig.tasks.list() == []
        await rig.app.handle_incoming(rig.message(f"/approve {id}"))
        await rig.settle()
        (task,) = rig.tasks.list()
        assert task.tools == ("write",) and task.id in rig.store.tasks()
        # Somebody else can only plan tasks that read.
        await rig.write("tidy up every day", FRIEND)
        assert "Only the owner" in results(rig) and len(rig.tasks.list()) == 1


async def test_changing_and_deleting(tmp_path: Path) -> None:
    script = (
        *use(action="update", task="backup", when="every day at 7:00"),
        *use(action="off", task="backup"),
        *use(action="delete", task="backup"),
        *use(action="delete", task="nothing"),
    )
    async with Rig(tmp_path, *script).running() as rig:
        terminal_task(rig)

        async def write(answer: str) -> None:
            rig.app.sent.clear()
            await rig.app.handle_incoming(rig.message("change it"))
            await rig.app.handle_incoming(rig.message(f"/{answer} {await rig.asked()}"))
            await rig.settle()

        await write("approve")
        assert "7:00" in str(rig.app.said()) and "is changed" in results(rig)
        await write("approve")
        assert not rig.tasks.list()[0].active
        await write("reject")
        assert len(rig.tasks.list()) == 1
        await rig.write("delete another")
        assert "no single task" in results(rig)
        await rig.write("/task on backup")
        assert rig.tasks.list()[0].active
        await rig.write("/scheduler delete backup")
        assert rig.tasks.list() == []


async def test_a_limited_user_gets_no_tasks_through_the_model(tmp_path: Path) -> None:
    settings = settings_with(user_commands={OWNER: ["status"]})
    async with Rig(tmp_path, *use(action="list"), settings=settings).running() as rig:
        terminal_task(rig)
        await rig.write("show the tasks")
        assert "may not use scheduled tasks" in results(rig) and "backup" not in results(rig)


async def test_remembering(tmp_path: Path) -> None:
    add = {"action": "add", "text": "Likes tea", "where": "memory"}
    script = *use("remember", **add), *use("remember", **add), *use("remember", action="ask")
    async with Rig(tmp_path, *script).running() as rig:
        await rig.app.handle_incoming(rig.message("remember that I like tea"))
        id = await rig.asked()
        assert "Likes tea" in rig.app.said() and rig.about.text(MEMORY) == ""
        await rig.app.handle_incoming(rig.message(f"/approve {id}"))
        await rig.settle()
        assert "Likes tea" in rig.about.text(MEMORY)
        await rig.write("remember it", FRIEND)
        assert "only the owner" in results(rig)
        await rig.write("remember something")
        assert "ask the user here" in results(rig)


async def test_research_sends_its_report(tmp_path: Path) -> None:
    rig = Rig(tmp_path, *use("research", topic="solar power", rounds=2), abilities=FILES)
    rig.report = tmp_path / "report.md"
    rig.report.write_text("# Solar", encoding="utf-8")
    async with rig.running():
        await rig.app.handle_incoming(rig.message("research solar power"))
        id = await rig.asked()
        assert "solar power" in rig.app.said() and "rounds: 2" in rig.app.said()
        assert rig.studied == []
        await rig.app.handle_incoming(rig.message(f"/approve {id}"))
        await rig.settle()
        assert rig.studied[0].rounds == 2 and rig.app.files == [rig.report]
        assert "What was found." in results(rig)
        await rig.write("/tools")
        assert all(f"{n} - acts" in rig.app.said() for n in ("scheduler", "remember", "research"))


async def test_the_real_research_is_behind_it(
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[tuple[str, float]] = []

    async def run_alone(desk: ResearchDesk, args: ResearchArgs, *, until: float) -> Any:
        given.append((args.topic, until - time.time()))
        return SimpleNamespace(files=[str(home / "solar.md")])

    monkeypatch.setattr(ResearchDesk, "run_alone", run_alone)
    monkeypatch.setattr(research_steps, "as_result", lambda done: "found")
    console = startup.make_console()
    runtime = await startup.prepare(
        console, {}, ask=None, plugins=startup.installed_plugins(console), remote=True
    )
    assert SCHEDULER_NOTE in runtime.system  # or a model asks which scheduler is meant
    tools = connecting.backend_of(runtime).make_tools()
    try:
        assert tools.research is not None
        done = await tools.research(ResearchArgs(topic="solar"))
        assert (done.text, done.report) == ("found", home / "solar.md")
        assert given[0][0] == "solar" and 800 < given[0][1] <= 900
    finally:
        await tools.close()
        await runtime.close()


async def test_the_model_knows_what_is_turned_off(home: Path) -> None:  # noqa: F811
    config = {"provider": "anthropic", "model": "m", "disabled_tools": ["scheduler", "shell"]}
    cfg.save_user_config(startup.config_path(), config)
    console = startup.make_console()
    for remote in (True, False):
        plugins = startup.installed_plugins(console)
        runtime = await startup.prepare(console, {}, ask=None, plugins=plugins, remote=remote)
        await runtime.close()
        # A run without anybody there says it in its result, not here.
        assert ("tools of yours in the settings: scheduler, shell." in runtime.system) is remote
        assert (SCHEDULER_OFF_NOTE in runtime.system) is remote
        assert SCHEDULER_NOTE not in runtime.system


async def test_the_list_of_tools_says_what_is_turned_off(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.backend.settings = cfg.change(rig.backend.settings, {"disabled_tools": ["scheduler"]})
    async with rig.running():
        await rig.write("/tools")
        assert "scheduler - acts" not in rig.app.said() and "remember - acts" in rig.app.said()
        assert "tab Tools: scheduler" in rig.app.said()
