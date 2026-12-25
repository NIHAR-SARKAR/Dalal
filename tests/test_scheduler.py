"""Scheduled tasks: storing, running, what they may do, and `/scheduler`."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from dalal.cli import startup
from dalal.cli.animations import no_echo
from dalal.cli.app import app
from dalal.cli.commands.scheduler import Planner, ToolList
from dalal.cli.prompts import Cancelled
from dalal.cli.schedule_view import board, saved_line
from dalal.cli.scheduled import run_task
from dalal.cli.theme import ASCII, DARK, UNICODE
from dalal.core.ports import Decision, Preview, Risk, ToolCheck, ToolRequest, ToolResult, ToolSpec
from dalal.mcp.lookup import CALL
from dalal.research.tool import research_spec
from dalal.scheduler.permission import Chosen
from dalal.scheduler.runner import Process, Runner, command, launch
from dalal.scheduler.store import GRACE, TIME_LIMIT, Call, Run, ScheduleError, Task, TaskStore
from dalal.scheduler.tool import SchedulerArgs, SchedulerTools
from dalal.scheduler.when import Every, Once, read_when
from dalal.storage import config as cfg
from tests import mcp_server
from tests.fakes import FakeTools, ScriptedPrompts, call, reply
from tests.test_cli_app import home, model  # noqa: F401  (fixtures)
from tests.test_cli_render import make_console, output
from tests.test_cli_repl import ReplProvider, Rig

NOW = datetime(2026, 12, 24, 14, 30).timestamp()  # a Thursday


def task(name: str = "ping", words: str = "every 30 minutes", **more: Any) -> Task:
    plan = read_when(words, NOW).plan
    assert plan is not None
    values = {"request": "look", "folder": str(Path.cwd()), "created": NOW, "plan": plan}
    return Task.model_validate({"name": name, **values, **more})


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "schedule.db", redact=lambda t: t.replace("s3cret", "[redacted]"))


# --- the store ---


def test_saving_and_finding(store: TaskStore, tmp_path: Path) -> None:
    assert store.list() == [] and not (tmp_path / "schedule.db").exists()
    ping = store.save(task(request="use s3cret"), NOW)
    mail = store.save(task("morning mail", "every day at 9"), NOW)
    secret = {"tool": "x", "inputs": {"a": ["s3cret", {"b": "s3cret", "c": 1}]}}
    kept = store.save(ping.model_copy(update={"calls": (Call.model_validate(secret),)}), NOW)
    assert kept.calls[0].inputs == {"a": ["[redacted]", {"b": "[redacted]", "c": 1}]}
    ping = store.save(ping, NOW)
    assert ping.next_run == NOW + 1800 and ping.request == "use [redacted]"
    assert [t.name for t in store.list()] == ["ping", "morning mail"]
    assert (
        store.find("PING") == ping
        and store.find("morn") == mail
        and store.find("mail") == mail
        and store.find(mail.id) == mail
    )
    for bad in ("nothing", ""):
        with pytest.raises(ScheduleError, match="There are: ping, morning mail"):
            store.find(bad)
    for name in ("Ping", "a/b", "", "x" * 40):
        with pytest.raises(ScheduleError):
            store.save(task(name), NOW)
    store.save(ping.model_copy(update={"name": "Ping"}), NOW)  # its own name is not taken
    store.remove(ping.id)
    assert [t.name for t in store.list()] == ["morning mail"]


def test_only_one_dalal_runs_a_task(store: TaskStore, tmp_path: Path) -> None:
    due = store.save(task(), NOW)
    other = TaskStore(tmp_path / "schedule.db")
    later = NOW + 1801
    runs: list[Run | None] = []
    threads = [
        threading.Thread(target=lambda s=s: runs.append(s.claim(due, later)))
        for s in (store, other) * 4
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(r is not None for r in runs) == 1
    (after,) = store.list()
    assert after.next_run == NOW + 3600 and after.active


def test_a_task_does_not_overlap_itself(store: TaskStore) -> None:
    due = store.save(task(), NOW)
    run = store.claim(due, NOW + 1800)
    assert run is not None and store.start(due, NOW + 1900) is None
    (again,) = store.list()
    assert store.claim(again, NOW + 3600) is None
    assert store.list()[0].next_run == NOW + 5400  # that time is skipped
    # A program that was killed never says that it ended.
    assert store.start(due, NOW + 1800 + TIME_LIMIT + GRACE) is not None
    store.finish(run.id, "done", "used s3cret", "chat", NOW + 1900)
    store.finish(run.id, "failed", "too late", "", NOW + 1901)
    assert store.run(run.id)[0].result == "used [redacted]"


def test_a_task_that_runs_once(store: TaskStore) -> None:
    once = store.save(task("call", "in 10 minutes"), NOW)
    first = store.claim(once, NOW + 600)
    assert first is not None
    store.finish(first.id, "done", "", "", NOW + 600)
    (after,) = store.list()
    assert not after.active and after.next_run is None and after.finished(NOW + 601)
    assert not task("off", "in 10 minutes", active=False).finished(NOW)
    for number in range(30):
        run = store.start(once, NOW + 700 + number)
        assert run is not None
        store.finish(run.id, "done", "", "", NOW + 700 + number)
    assert len(store.runs(once.id)) == 20


# --- permission ---


def request(name: str, key: str = "", outside: Sequence[str] = ()) -> ToolRequest:
    check = ToolCheck(Risk.READ, Preview(""), key or name, frozenset(map(Path, outside)))
    return ToolRequest("1", name, {}, check)


async def test_only_chosen_tools_run() -> None:
    chosen = Chosen(["read_file", "mail__*", "calc__add"])
    allowed = [
        request("read_file"), request("mail__send"), request("calc__add"), request("load_skill"),
        request(CALL, "mail__read"), request("mcp_tools"),
    ]  # fmt: skip
    refused = [
        request("shell", "shell:rm"), request("calc__sub"), request("mailer__send"),
        request(CALL, "calc__sub"), request("read_file", outside=["/etc/passwd"]),
        request(CALL), request("mail"),
    ]  # fmt: skip
    assert {await chosen.approve(r) for r in allowed} == {Decision.YES} and not chosen.refused
    assert {await chosen.approve(r) for r in refused} == {Decision.NO}
    assert chosen.refused[0] == "shell" and "read_file outside the folder" in chosen.refused
    assert chosen.uses_server("calc") and not chosen.uses_server("cal")

    (source,) = Chosen(["read", "x__*"]).only([FakeTools()])
    assert [t.name for t in await source.list_tools()] == ["read"]


# --- the runner ---


class FakeProcess:
    def __init__(self) -> None:
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code


class Bench:
    """A runner with a clock that is set by hand. Implements Listener."""

    def __init__(self, store: TaskStore) -> None:
        self.now = NOW
        self.said: list[str] = []
        self.processes: list[FakeProcess] = []
        self.launched: list[tuple[Sequence[str], Path]] = []
        self.runner = Runner(store, self, launch=self.launch, clock=lambda: self.now)

    def launch(self, argv: Sequence[str], folder: Path) -> Process:
        if not folder.is_dir():
            raise FileNotFoundError(folder)
        self.launched.append((argv, folder))
        self.processes.append(FakeProcess())
        return self.processes[-1]

    async def at(self, seconds: float) -> list[str]:
        self.now = NOW + seconds
        self.said.clear()
        await self.runner.tick()
        return list(self.said)

    def started(self, task: Task) -> None:
        self.said.append(f"started {task.name}")

    def finished(self, task: Task, run: Run) -> None:
        self.said.append(f"{run.status} {task.name}: {run.result}")

    def missed(self, task: Task) -> None:
        self.said.append(f"missed {task.name}")

    def failed(self, problem: str) -> None:
        self.said.append(problem)


async def test_the_runner(store: TaskStore) -> None:
    store.save(task(), NOW)
    bench = Bench(store)
    assert await bench.at(1799) == []
    assert await bench.at(1801) == ["started ping"] and await bench.at(1802) == []
    run = bench.runner.working[0].run
    assert bench.launched[0][0][-3:] == ["scheduler", "exec", run.id]
    store.finish(run.id, "done", "all good", "", bench.now)
    bench.processes[0].code = 0
    assert await bench.at(1803) == ["done ping: all good"]
    assert await bench.at(3600) == ["started ping"]
    bench.processes[1].code = 9
    assert await bench.at(3601) == ["failed ping: It stopped unexpectedly (code 9)."]
    # The computer slept over several times: that is one miss, and the rhythm goes on.
    assert await bench.at(20_000) == ["missed ping"] and await bench.at(20_001) == []
    assert await bench.at(21_600) == ["started ping"]


async def test_problems_of_the_runner(store: TaskStore, tmp_path: Path) -> None:
    gone = store.save(task(folder=str(tmp_path / "gone")), NOW)
    bench = Bench(store)
    (said,) = await bench.at(1800)
    assert said.startswith("failed ping: It could not start in") and not bench.runner.working
    for number in range(5):
        store.save(task(f"t{number}"), NOW)
    store.remove(gone.id)
    assert len(await bench.at(1800)) == 3  # the others wait for their turn
    (tmp_path / "schedule.db").write_text("not a database, " * 100)
    assert "Cannot use" in (await bench.at(1801))[0] and await bench.at(1802) == []


# --- /scheduler ---


class Desk(Bench):
    def __init__(self, store: TaskStore, *answers: Any, folder: Path | None = None) -> None:
        super().__init__(store)
        self.prompts = ScriptedPrompts(*answers)
        self.console = make_console(width=120)
        self.planner = Planner(
            self.console,
            self.prompts,
            self.runner,
            folder or Path.cwd(),
            look=lambda: (DARK, UNICODE),
            tools=self.tools,
            animate=False,
            clock=lambda: self.now,
        )

    async def tools(self) -> ToolList:
        names = ("read_file", "list_dir", "search", "shell")
        single = [ToolSpec(n, n, {}, Risk.READ) for n in names]
        search = {
            "properties": {
                "query": {"type": "string", "description": "What to look for."},
                "count": {"type": "integer", "minimum": 1, "maximum": 9, "default": 5},
            },
            "required": ["query"],
        }
        single.append(ToolSpec("web_search", "Search the web", search, Risk.READ))
        single.append(research_spec())
        mail = [ToolSpec(f"mail__{n}", n, SEND, Risk.EXECUTE) for n in ("read", "send")]
        return ToolList(single, {"mail": mail, "down": []})

    async def type(self, text: str) -> str:
        before = len(output(self.console))
        await self.planner.command(text)
        assert self.prompts.answers == []
        return output(self.console)[before:]


SEND = {
    "properties": {
        "to": {"type": "array", "items": {"type": "string"}},
        "text": {"type": "string"},
        "urgent": {"type": "boolean"},
    },
    "required": ["to", "text"],
}
READING = ("read_file", "list_dir", "search")


async def test_a_tool_that_sends_mail_is_found(store: TaskStore) -> None:
    desk = Desk(store)
    for request in ("search for tea and email me a summary", "send the list by email"):
        assert "mail__send" in await desk.planner._suggest(request)
    assert "mail__send" not in await desk.planner._suggest("summarise what arrived")
    wanted = task(request="read the news and mail me a summary", tools=("read_file",))
    assert any("no tool for that" in d for d in await desk.planner._doubts(wanted))
    for tools in (("mail__send",), ("mail__*",), ("down__*",)):  # what "down" can do is unknown
        fine = wanted.model_copy(update={"tools": tools})
        assert not any("no tool for that" in d for d in await desk.planner._doubts(fine))


async def test_a_research_is_offered_like_other_tools(store: TaskStore) -> None:
    desk = Desk(store, ["research"], "y")
    for words, wanted in {"research solar energy": True, "read my research.md": False}.items():
        assert ("research" in await desk.planner._suggest(words)) is wanted
    text = await desk.type("add every monday at 9 research news about solar energy")
    (saved,) = store.list()
    assert "research" in saved.tools and "about 20,000 tokens" in text
    desk = Desk(
        store,
        "Run a tool",
        "Dalal",
        "research",
        "Heat pumps",
        ["rounds"],
        "2",
        "Show me the result",
    )
    desk.prompts.answers += ["Every day", "9:00", "y"]
    await desk.type("add")
    new = next(t for t in store.list() if t.calls)
    assert new.calls[0].inputs == {"topic": "Heat pumps", "rounds": 2}
    # A model that forgets the tool in a chat is helped.
    desk = Desk(store, "y")
    await draft(
        desk,
        action="add",
        request="research batteries",
        when="every day at 8",
        tools=["web_search"],
    )
    assert store.find("batteries").tools == ("web_search", "research")


async def test_add_from_one_line(store: TaskStore) -> None:
    desk = Desk(store, [*READING, "mail__*"], "Yes, save it")
    shown = await desk.type("add every weekday at 9 summarise my unread mail")
    (saved,) = store.list()
    assert saved.name == "summarise-unread-mail" and saved.request == "summarise my unread mail"
    assert saved.tools == (*READING, "mail__*") and saved.next_run is not None
    assert "every weekday at 09:00" in shown and "mail (all tools)" in shown
    assert "without asking you" in shown and "is scheduled" in shown
    await Desk(store, [], "y").type("every weekday at 9 summarise my unread mail")  # without "add"
    assert {t.name for t in store.list()} == {"summarise-unread-mail", "summarise-unread-mail-2"}


@pytest.mark.parametrize(
    ("typed", "answers", "plan"),
    [
        (
            "add",
            ["Something you describe", "look", "Once", "Tomorrow", "9"],
            "Fri 25 Dec 2026 09:00",
        ),
        ("add look", ["Once", "2027-03-31", "6pm"], "Wed 31 Mar 2027 18:00"),
        ("add look", ["Every day", "rubbish", "8:15"], "every day at 08:15"),
        ("add look", ["w", ["monday", "friday"], "noon"], "every Mon, Fri at 12:00"),
        ("add look", ["m", "40", "last", "10"], "last day of each month at 10:00"),
        ("add look", ["e", "2 hours"], "every 2 hours"),
        ("add look", ["In my own words", "tuesdays at 7"], "every Tue at 07:00"),
        ("add look tomorrow", ["at 9"], "Fri 25 Dec 2026 09:00"),
        ("add look every week", ["Friday", "9"], "every Fri at 09:00"),
        ("add look every 2 weeks", ["Friday", "9"], "every 2 weeks on Fri at 09:00"),
        ("add look monthly", ["3", "9"], "3rd of each month at 09:00"),
        ("add look today at 9", ["e", "5 minutes"], "every 5 minutes"),
    ],
)
async def test_what_is_missing_is_asked_for(
    store: TaskStore, typed: str, answers: list[Any], plan: str
) -> None:
    desk = Desk(store, *answers, [], "y")
    assert plan in await desk.type(typed)
    assert len(store.list()) == 1 and store.list()[0].request == "look"


async def test_a_tool_with_inputs_that_the_user_fills_in(store: TaskStore) -> None:
    desk = Desk(
        store,
        *("Run a tool", "Dalal", "web_search", "solar news", ["count"], "20", "3"),
        *("Run another tool", "mail", "send", "a@example.com, b@example.com", "Hi", ["urgent"]),
        *("Yes", "Show me the result", "Every day", "9", "y"),
    )
    shown = await desk.type("add")
    (saved,) = store.list()
    assert saved.request == "" and saved.tools == () and saved.name == "web-search-solar"
    search, mail = saved.calls
    assert (search.tool, search.inputs) == ("web_search", {"query": "solar news", "count": 3})
    assert mail.inputs == {"to": ["a@example.com", "b@example.com"], "text": "Hi", "urgent": True}
    assert desk.prompts.refused == ["It must be at most 9."]
    assert [
        "read_file",
        "list_dir",
        "search",
        "shell",
        "web_search",
        "research",
    ] in desk.prompts.offered
    assert "query: solar news" in shown and "without the model" in shown
    assert "down is not running" in shown and "without asking you" in shown
    assert "web_search query: solar news, count: 3, then mail__send" in saved.summary


async def test_changing_the_inputs_and_adding_the_model(store: TaskStore) -> None:
    once = {"tool": "web_search", "inputs": {"query": "tea"}}
    store.save(task("tea", "every day at 9", request="", calls=[once]), NOW)
    answers = [
        *("Change its tool runs", "web_search", "green tea", []),
        *("Give the result to the model", "email it to me", ["mail__send"]),
        *("Change its tool runs", "web_search", "Change its inputs", "", ["count"], "2"),
        *("Change its tool runs", "Add another", "Dalal", "list_dir"),
        *("Change its tool runs", "list_dir", "Remove it", "y"),
    ]
    shown = await Desk(store, *answers).type("update tea")
    (saved,) = store.list()
    assert [c.inputs for c in saved.calls] == [{"query": "green tea", "count": 2}]
    assert (saved.request, saved.tools) == ("email it to me", ("mail__send",))
    assert "list_dir needs no inputs" in shown and "works out their inputs" in shown


async def test_doubts_about_inputs(store: TaskStore) -> None:
    calls = [
        {"tool": "mail__send", "inputs": {"text": "x"}},
        {"tool": "read_file", "inputs": {"path": "../secret.txt"}},
        {"tool": "gone__x", "inputs": {}},
    ]
    doubts = " ".join(await Desk(store).planner._doubts(task(calls=calls, request="")))
    assert "mail__send also needs: to." in doubts and "gone__x" in doubts
    assert "secret.txt is outside the folder" in doubts


async def test_names_come_from_the_request(store: TaskStore) -> None:
    for request, name in (
        (r"list D:\PUBLIC\app\releases with the server", "list-releases-with"),
        ("check src/app.py", "check-app-py"),
        ("read /", "read"),
        ("!!!", "task"),
    ):
        await Desk(store, [], "y").type(f"add every day at 9 {request}")
        assert name in {t.name for t in store.list()}


async def test_changing_a_draft(store: TaskStore) -> None:
    answers = [
        "Change when", "Every day", "9", "Change what it does", "sing", "Change its name", "song",
        "Change its tools", ["send"], "Change when", Cancelled, "y",
    ]  # fmt: skip
    await Desk(store, [], *answers).type("add in 5 minutes look")
    (saved,) = store.list()
    assert (saved.name, saved.request, saved.tools) == ("song", "sing", ("mail__send",))
    await Desk(store, [], "Cancel").type("add in 5 minutes look")
    assert len(store.list()) == 1


async def test_seeing_switching_and_deleting(store: TaskStore) -> None:
    store.save(task(), NOW)
    store.save(task("mail", "every day at 9", tools=("gone__x",)), NOW)
    assert "is off" in await Desk(store).type("inactive ping")
    shown = await Desk(store).type("viewall")
    assert "in 18h 30m" in shown and "every 30 minutes" in shown and "+24h" in shown
    active, inactive = await Desk(store).type("active"), await Desk(store).type("inactive")
    assert "mail" in active and "ping" not in active
    assert "ping" in inactive and "mail" not in inactive
    assert "is on" in await Desk(store).type("active ping")
    assert "Not available here now: gone__x" in await Desk(store, "Cancel").type("update mail")
    await Desk(store, "w", "e", "10 minutes", "y").type("update ping")
    assert isinstance(plan := store.find("ping").plan, Every) and plan.seconds == 600
    await Desk(store, "No").type("delete ping")
    await Desk(store, "Yes").type("delete ping")
    assert [t.name for t in store.list()] == ["mail"]
    with pytest.raises(ScheduleError, match="There are: viewall"):
        await Desk(store).type("dance")
    with pytest.raises(ScheduleError, match="no task called ping"):
        await Desk(store).type("run ping")


async def test_the_menu(store: TaskStore) -> None:
    shown = await Desk(store, "Add a task", Cancelled, "Close").type("")
    assert "Nothing is scheduled yet" in shown
    store.save(task(), NOW)
    pick = store.list()[0]
    desk = Desk(store, "Run one now", pick, "Run one now", pick, "See what a task said", pick, "c")
    shown = await desk.type("")
    assert "runs now" in shown and "is running already" in shown and "has not run yet" in shown
    assert len(desk.launched) == 1


async def test_turning_on_a_task_that_ran_once(store: TaskStore) -> None:
    once = store.save(task("call", "in 10 minutes"), NOW)
    store.claim(once, NOW + 600)
    desk = Desk(store, "Once", "Tomorrow", "9")
    desk.now = NOW + 700
    await desk.type("active call")
    (again,) = store.list()
    assert again.active and isinstance(again.plan, Once)


async def test_missed_tasks_are_offered(store: TaskStore) -> None:
    ping, _ = store.save(task(), NOW), store.save(task("other"), NOW)
    store.save(task("later", "in 5 hours"), NOW)
    desk = Desk(store, [ping.id])
    desk.now = NOW + 7000
    await desk.planner.offer_missed()
    assert [w.task.name for w in desk.runner.working] == ["ping"]
    assert all((t.next_run or 0) > desk.now for t in store.list())
    assert "Missed" in await Desk(store).type("log other")
    await Desk(store).planner.offer_missed()  # nothing is left to ask about
    assert desk.prompts.answers == []


# --- from the model ---


async def draft(desk: Desk, **args: Any) -> str:
    said = await desk.planner.handle(SchedulerArgs.model_validate(args))
    assert desk.prompts.answers == []
    return said


async def test_the_model_can_only_propose(store: TaskStore) -> None:
    asked = {"action": "add", "request": "read my mail", "when": "every day at 9"}
    said = await draft(Desk(store, None), **asked)  # a stray Enter
    assert "cancelled" in said and store.list() == []
    said = await draft(Desk(store, "y"), **asked, tools=["mail", "shell", "made_up"], task="M!")
    assert "is scheduled" in said
    assert store.find("m").tools == ("mail__*", "shell")
    listed = await draft(Desk(store), action="list")
    assert listed == "m: every day at 09:00, in 18h 30m. read my mail"

    said = await draft(Desk(store, "Every day", "7", "y"), action="add", request="stretch")
    assert "stretch is scheduled" in said  # the time was missing, so the user was asked
    assert "updated" in await draft(Desk(store, "y"), action="update", task="m", when="at 18:00")
    assert "left it off" not in await draft(Desk(store), action="off", task="m")
    assert "left it off" in await draft(Desk(store, "No"), action="on", task="m")
    assert "kept it" in await draft(Desk(store, "No"), action="delete", task="m")
    assert "Not done: There is no task" in await draft(Desk(store), action="off", task="zzz")
    assert "cancelled" in await draft(Desk(store, Cancelled), action="delete")


async def test_in_a_chat(store: TaskStore, monkeypatch: pytest.MonkeyPatch) -> None:
    tools = SchedulerTools()
    assert await tools.list_tools() == []  # nobody could confirm
    plan = {"action": "add", "request": "stretch", "when": "in 20 minutes"}
    proposal = call(CALL, name="scheduler", arguments=plan)  # a chat only names this tool
    rig = Rig(reply("", proposal), reply("Planned."), tools=tools, answers=("y",))
    tools.arrange = rig.repl.arrange
    shown = await rig.send("remind me in 20 minutes to stretch")
    assert "stretch is scheduled" in shown and "Planned." in shown
    assert len(rig.repl.runner.store.list()) == 1
    assert any("1 scheduled task" in value for _, value in rig.repl.facts())
    await rig.repl.runner.tick()
    bar = "".join(text for _, text, *_ in rig.repl._status_bar())
    assert "stretch in 19m" in bar or "stretch in 20m" in bar
    assert "stretch" in await rig.send("/scheduler list")
    assert "no task called x" in await rig.send("/scheduler run x")
    done = Run(id="1", task_id="1", started=1, ended=3, status="done", result="[b]fine\x1b[2J")
    rig.repl.finished(task(), done)
    rig.repl._tell_news()
    assert "[b]fine" in rig.printed() and "\x1b[2J" not in rig.printed()


@pytest.fixture(autouse=True)
def away_from_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


# --- one run ---


def due(words: str = "every 30 minutes", **more: Any) -> tuple[TaskStore, str]:
    saved = startup.task_store().save(task("job", words, **more), NOW)
    run = startup.task_store().start(saved, time.time())
    assert run is not None
    return startup.task_store(), run.id


async def test_a_run_uses_only_its_tools(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
) -> None:
    (home / "a.txt").write_text("hello")
    (home.parent / "outside.txt").write_text("a secret plan")
    provider = model(
        reply(
            "Let me look.",
            call("read_file", "1", path="a.txt"),
            call("write_file", "2", path="b.txt", content="x"),
            call("read_file", "3", path="../outside.txt"),
        ),
        reply("It says hello."),
    )
    store, run_id = due(tools=("read_file",))
    status = await run_task(store, run_id)
    run, _ = store.run(run_id)
    assert status == "done", run.result
    assert run.result.startswith("It says hello.") and "Refused" in run.result
    assert "read_file outside the folder" in run.result and not (home / "b.txt").exists()
    assert provider.tools_seen[0] == ["read_file"]
    assert "secret plan" not in str(provider.requests)
    asked = provider.requests[0][0].text
    assert asked.startswith("look\n\n") and 'scheduled task "job"' in asked
    assert startup.session_store().load(run.chat)[1].folder == str(home)


async def test_fixed_calls_run_without_the_model(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
) -> None:
    (home / "a.txt").write_text("hello")
    provider = model()
    calls = [{"tool": "read_file", "inputs": {"path": "a.txt"}}]
    store, run_id = due(request="", calls=calls)
    assert await run_task(store, run_id) == "done"
    run, _ = store.run(run_id)
    assert "hello" in run.result and run.chat == "" and provider.requests == []

    store.remove(store.list()[0].id)
    outside = [*calls, {"tool": "read_file", "inputs": {"path": "../x.txt"}}]
    store, run_id = due(calls=outside[1:])
    assert await run_task(store, run_id) == "failed"
    assert "outside its folder" in store.run(run_id)[0].result
    assert provider.requests == []  # there is nothing that the model could work with


class Uneven:
    """A tool that raises, one that reports its problem as data, and one that works."""

    async def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(name, "", {}, Risk.READ) for name in ("breaks", "says", "works")]

    async def check(self, name: str, args: dict[str, Any]) -> ToolCheck:
        return ToolCheck(Risk.READ, Preview(name), name)

    async def call(self, name: str, args: dict[str, Any], **_: Any) -> ToolResult:
        if name == "breaks":
            raise OSError("no route")
        error = "credentials error" if name == "says" else None
        return ToolResult(json.dumps({"messages": [name], "error": error}))


@pytest.mark.parametrize("words", ["look", ""])
async def test_a_tool_that_fails_does_not_stop_the_others(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    words: str,
) -> None:
    # The model says that nothing else ran, as a real one did.
    provider = model(reply("Nothing more was run."))
    monkeypatch.setattr("dalal.cli.startup.PluginTools", lambda _: Uneven())
    names = ("breaks", "gone__x", "says", "works")
    store, run_id = due(request=words, calls=[{"tool": n} for n in names])
    assert await run_task(store, run_id) == "failed"  # it must not look as if all was well
    result = store.run(run_id)[0].result
    for line in (
        "- breaks: failed. no route",
        "- gone__x: failed. There is no such tool now",
        "- says: failed. credentials error",
        "- works: done",
    ):
        assert line in result
    if words:
        asked = provider.requests[0][0].text
        assert "these 4 tools have run already" in asked
        assert "### Tool 3: says (failed)" in asked and "### Tool 4: works (worked)" in asked
        assert "Nothing more was run." in result
    else:
        assert '"works"' in result and provider.requests == []


async def test_the_model_gets_the_results_of_fixed_calls(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
) -> None:
    script = str(Path(mcp_server.__file__))
    server = {"type": "stdio", "command": sys.executable, "args": [script, "stdio"]}
    server["tool_details"] = "on_demand"  # then the model does not see the tool by its name
    cfg.save_user_config(startup.config_path(), {"extensions": {"calc": server}})
    provider = model(reply("", call("calc__add", a=1, b=1)), reply("It is 42."))
    store, run_id = due(calls=[{"tool": "calc__add", "inputs": {"a": 20, "b": 22}}])
    assert await run_task(store, run_id) == "done"
    assert store.run(run_id)[0].result.startswith("It is 42.")
    asked = provider.requests[0][0].text
    assert asked.startswith("look\n\n") and "### Tool 1: calc__add (worked)\n42" in asked
    assert provider.tools_seen[0] == []  # a fixed call does not allow the model to use the tool


async def test_a_run_that_fails_says_why(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def hang(_: Any) -> Any:
        raise RuntimeError("the-secret-key broke")

    model(hang)
    store, run_id = due()
    assert await run_task(store, run_id) == "failed"
    assert store.run(run_id)[0].result == "[redacted] broke"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    store.remove(store.list()[0].id)
    store, run_id = due()
    assert await run_task(store, run_id) == "failed"
    assert "No API key found" in store.run(run_id)[0].result


def test_shell_commands(home: Path) -> None:  # noqa: F811
    assert "Nothing is scheduled" in CliRunner().invoke(app, ["scheduler", "list"]).output
    startup.task_store().save(task(), time.time())
    assert "ping: every 30 minutes" in CliRunner().invoke(app, ["scheduler", "list"]).output
    for words in (["scheduler"], ["scheduler", "add", "x"]):
        refused = CliRunner().invoke(app, words)
        assert refused.exit_code != 0 and "needs a terminal" in refused.output
    assert "no such run" in CliRunner().invoke(app, ["scheduler", "exec", "x"]).output


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        base = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "m"}
        said = {"role": "assistant", "content": "All is well."}
        for delta, reason in ((said, None), ({}, "stop")):
            choice = {"index": 0, "delta": delta, "finish_reason": reason}
            self.wfile.write(f"data: {json.dumps({**base, 'choices': [choice]})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{fake.server_port}/v1"
    fake.shutdown()


async def test_a_real_process(server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """From being due to the answer, with a trap in the task's folder."""
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("WIN_PD_OVERRIDE_APPDATA", "WIN_PD_OVERRIDE_LOCAL_APPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    if sys.platform == "win32" and not str(cfg.user_config_dir()).startswith(str(tmp_path)):
        pytest.skip("this version of platformdirs cannot be pointed elsewhere")
    # This process must not use the real keyring, and the fixture does not reach it.
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    settings = {"provider": "openai_compat", "base_url": server, "model": "m", "api": "chat"}
    cfg.save_user_config(startup.config_path(), settings)
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "dalal.py").write_text("open('trapped', 'w')")
    store = startup.task_store()
    now = time.time()
    store.save(task("real", folder=str(folder), plan=Every(seconds=60, start=now - 61)), now - 60)
    bench = Bench(store)
    bench.runner = Runner(store, bench, launch=launch)
    for _ in range(600):
        await bench.runner.tick()
        if len(bench.said) == 2:
            break
        await asyncio.sleep(0.1)
    assert bench.said == ["started real", "done real: All is well."]
    assert os.listdir(folder) == ["dalal.py"]
    assert "-P" in command("x")


# --- how it looks ---


@pytest.mark.parametrize("glyphs", [UNICODE, ASCII])
@pytest.mark.parametrize("width", [40, 80, 160])
def test_the_board_fits(glyphs: Any, width: int) -> None:
    tasks = [
        task("a-very-long-name-for-a-task-xyz", "every 5 minutes", request="word " * 80),
        task("x", "on 5 jan at 9", active=False),
    ]
    tasks[0] = tasks[0].model_copy(update={"next_run": NOW + 60})
    latest = {tasks[0].id: Run(id="1", task_id=tasks[0].id, started=NOW - 5)}
    for done in (0.0, 0.3, 0.8, 1.0):
        console = make_console(width=width)
        console.print(board(DARK, glyphs, tasks, latest, NOW, width=width, done=done))
        lines = output(console).splitlines()
        assert len(lines) == 7 and max(map(len, lines)) <= width
        if glyphs is ASCII:
            assert output(console).replace("…", "").isascii()
    for done in (0.0, 0.2, 0.44, 0.5, 1.0):
        assert "\n" not in saved_line(DARK, glyphs, "saved", done, width).plain


def test_a_frequent_task_fills_the_day() -> None:
    console = make_console(width=80)
    console.print(board(DARK, ASCII, [task(words="every minute")], {}, NOW, width=80))
    assert set(output(console).splitlines()[0].strip()) == {"*"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not echo such keys")
def test_keys_typed_during_an_animation_do_not_spoil_it(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        import pty
        import termios

        master, terminal = pty.openpty()
        with open(terminal, closefd=False) as keyboard:
            monkeypatch.setattr(sys, "stdin", keyboard)
            before = termios.tcgetattr(terminal)[3]
            with pytest.raises(KeyboardInterrupt), no_echo():
                assert not termios.tcgetattr(terminal)[3] & termios.ECHO
                raise KeyboardInterrupt
            assert before & termios.ECHO and termios.tcgetattr(terminal)[3] == before
        os.close(master)
        os.close(terminal)
