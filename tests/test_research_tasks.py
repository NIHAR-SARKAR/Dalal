"""Research as a tool of scheduled tasks."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dalal.cli import startup
from dalal.cli.scheduled import run_task
from dalal.research.tool import ResearchArgs, only_named
from dalal.scheduler.store import Task
from dalal.scheduler.when import read_when
from tests.fakes import call, reply
from tests.test_cli_app import home, model  # noqa: F401  (fixtures)
from tests.test_cli_repl import ReplProvider
from tests.test_research import NOW, SAME, FakeWeb, two_facts, two_sites

Scheduled = Callable[..., Any]


@pytest.fixture
def scheduled(
    home: Path,  # noqa: F811
    model: Callable[..., ReplProvider],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Scheduled:
    """Runs a task whose web is `web`. The model of the chat is played by `answers`."""

    async def make(*answers: Any, web: FakeWeb | None = None, **values: Any) -> tuple[Any, Any]:
        chat = model(*answers)
        analyst = two_facts(checks=[SAME, SAME, SAME])

        class Both:
            """One provider for both kinds of request, as in a real task."""

            model = "analyst-1"

            def stream(self, system: str, messages: Any, tools: Any, **more: Any) -> Any:
                own = "scheduled task" in messages[0].text
                return (chat if own else analyst).stream(system, messages, tools, **more)

            async def aclose(self) -> None:
                return None

        monkeypatch.setattr(startup, "create_provider", lambda *_, **__: Both())
        pages = web or two_sites()
        monkeypatch.setattr("dalal.cli.scheduled.research_web", lambda _: pages)
        monkeypatch.setattr("dalal.cli.scheduled.reports_folder", lambda: home / "reports")
        plan = read_when("every 30 minutes", NOW).plan
        task = {"name": "job", "request": "look", "folder": str(home), "created": NOW} | values
        saved = startup.task_store().save(Task.model_validate({**task, "plan": plan}), NOW)
        store, run = startup.task_store(), startup.task_store().start(saved, time.time())
        assert run is not None
        run_id = run.id
        await run_task(store, run_id)
        return store.run(run_id)[0], chat

    return make


async def test_a_task_that_runs_a_research(scheduled: Scheduled, home: Path) -> None:  # noqa: F811
    inputs = {"topic": "The tower", "rounds": 1, "format": "txt"}
    run, chat = await scheduled(request="", calls=[{"tool": "research", "inputs": inputs}])
    assert run.status == "done", run.result
    (path,) = (home / "reports").iterdir()
    assert path.suffix == ".txt" and f"`{path.resolve()}`" in run.result
    assert run.result.startswith("**") and "330 metres" in run.result
    assert run.result.count("This research took 1 round") == 1
    assert "1 search, 2 pages opened" in run.result and "1 confirmed" in run.result
    assert chat.requests == []  # the result is shown without the model of the chat
    (saved,) = startup.research_store().list()
    assert saved.status == "completed" and saved.plan.rounds == 1


async def test_the_model_of_a_task_can_research(scheduled: Scheduled) -> None:
    wants = reply("", call("research", topic="The tower", rounds=1))
    run, chat = await scheduled(wants, reply("It is tall."), tools=("research",))
    assert run.status == "done" and run.result.startswith("It is tall.")
    assert "The whole report: `" in run.result and "This research took" in run.result
    assert chat.tools_seen[0] == ["research"]
    (saved,) = startup.research_store().list()
    assert saved.plan.rounds == 3  # of the settings, because the request names no number
    run, chat = await scheduled(wants, reply("I cannot."), tools=("read_file",), name="other")
    assert run.result == "I cannot." and len(startup.research_store().list()) == 1


def test_the_model_cannot_make_it_longer_by_itself() -> None:
    args = ResearchArgs(topic="The tower", rounds=5, words=2000, format="txt")
    bare = ResearchArgs(topic="The tower")
    assert only_named(args, "research the 5 best towers, about 2000 of them") == bare
    assert only_named(args, "research towers in 5 rounds, 2,000 words, as txt") == args
    assert only_named(args, "a five-round research as text").rounds == 5


async def test_a_research_in_a_task_that_fails(scheduled: Scheduled) -> None:
    web = two_sites()
    web.broken = True
    calls = [{"tool": "research", "inputs": {"topic": "The tower"}}]
    run, _ = await scheduled(web=web, request="", calls=calls)
    assert run.status == "failed"
    assert "limit is used up" in run.result and "/research resume" in run.result
