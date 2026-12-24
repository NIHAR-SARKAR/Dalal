from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from dalal.core import events as ev
from dalal.core.agent import Agent
from dalal.core.context import Session
from dalal.core.messages import OpaqueBlock, ToolCallBlock, ToolResultBlock
from dalal.core.permissions import Mode, PermissionPolicy
from dalal.core.ports import Approver, Decision, ProviderError, ProviderTextDelta, StopReason
from tests.fakes import (
    FakeApprover,
    FakeProvider,
    FakeTools,
    HangAfter,
    HangingApprover,
    Step,
    assert_valid_history,
    call,
    reply,
)


class Rig:
    def __init__(
        self,
        *script: Step,
        mode: Mode = Mode.SMART,
        approver: Approver | None = None,
        max_turns: int = 40,
    ) -> None:
        self.provider = FakeProvider(list(script))
        self.tools = FakeTools()
        self.approver = FakeApprover()
        self.session = Session()
        self.agent = Agent(
            self.provider,
            [self.tools],
            approver or self.approver,
            PermissionPolicy(mode),
            system="sys",
            max_turns=max_turns,
            redact=lambda s: s.replace("SECRET", "[redacted]"),
        )
        self.events: list[ev.AgentEvent] = []

    async def run(self, text: str = "go") -> list[ev.AgentEvent]:
        self.events = []
        async for event in self.agent.run(self.session, text):
            self.events.append(event)
        assert_valid_history(self.session)
        requested = [e.call_id for e in self.events if isinstance(e, ev.ToolRequested)]
        assert [e.call_id for e in self.events if isinstance(e, ev.ToolFinished)] == requested
        return self.events

    def reason(self) -> ev.FinishReason:
        last = self.events[-1]
        assert isinstance(last, ev.TurnFinished)
        return last.reason

    def results(self) -> list[ToolResultBlock]:
        return [b for m in self.session.messages for b in m.blocks if b.type == "tool_result"]


async def test_plain_answer() -> None:
    rig = Rig(reply("hello world"))
    events = await rig.run()
    assert isinstance(events[0], ev.TurnStarted)
    assert "".join(e.text for e in events if isinstance(e, ev.TextDelta)) == "hello world"
    assert rig.reason() is ev.FinishReason.COMPLETED
    assert [m.role for m in rig.session.messages] == ["user", "assistant"]


async def test_tool_loop_feeds_results_back_and_keeps_opaque_blocks() -> None:
    opaque = OpaqueBlock(provider="p", data={"signature": "x"})
    rig = Rig(
        reply("look", call("read", "a"), call("read", "b"), extra=[opaque]),
        reply("done"),
    )
    await rig.run()
    assert rig.reason() is ev.FinishReason.COMPLETED
    second = rig.provider.requests[1]
    assert second[1].blocks[0] == opaque
    assert [b.call_id for b in second[2].blocks if isinstance(b, ToolResultBlock)] == ["a", "b"]
    assert rig.session.total_usage.input_tokens == 20
    assert rig.session.last_usage.input_tokens == 10


async def test_problems_go_back_to_the_model() -> None:
    bad = ToolCallBlock(id="2", name="read", invalid_json='{"a":')
    rig = Rig(reply("", call("nope", "1"), bad, call("boom", "3")), reply("ok"))
    await rig.run()
    unknown, invalid, failed = rig.results()
    assert "Unknown tool: nope" in unknown.content
    assert "not a valid JSON" in invalid.content
    assert "RuntimeError: kaput" in failed.content
    assert all(r.is_error for r in rig.results())
    assert [name for name, _ in rig.tools.calls] == ["boom"]
    assert rig.reason() is ev.FinishReason.COMPLETED


async def test_denied_call_does_not_run() -> None:
    rig = Rig(reply("", call("write")), reply("ok"))
    rig.approver.decision = Decision.NO
    events = await rig.run()
    assert rig.tools.calls == []
    assert "declined" in rig.results()[0].content
    assert not any(isinstance(e, ev.ToolStarted) for e in events)


async def test_always_asks_once() -> None:
    rig = Rig(reply("", call("write", "1"), call("write", "2")), reply("ok"))
    rig.approver.decision = Decision.ALWAYS_SESSION
    await rig.run()
    assert len(rig.approver.requests) == 1
    assert len(rig.tools.calls) == 2


async def test_outside_path_is_asked_in_auto_and_passed_to_the_tool() -> None:
    rig = Rig(reply("", call("read")), reply("ok"), mode=Mode.AUTO)
    rig.tools.outside = frozenset({Path("/etc/hosts")})
    await rig.run()
    assert len(rig.approver.requests) == 1
    assert rig.tools.allowed == [rig.tools.outside]


async def test_chat_mode_keeps_tools_declared_but_never_runs_them() -> None:
    rig = Rig(reply("", call("read")), reply("ok"), mode=Mode.CHAT)
    await rig.run()
    assert rig.provider.allow_tools_seen == [False, False]
    assert "read" in rig.provider.tools_seen[0]
    assert rig.tools.calls == []
    assert "chat mode" in rig.results()[0].content


async def test_max_turns() -> None:
    rig = Rig(*(reply("", call("read", str(i))) for i in range(3)), max_turns=3)
    await rig.run()
    assert rig.reason() is ev.FinishReason.MAX_TURNS
    assert any(isinstance(e, ev.Error) for e in rig.events)


@pytest.mark.parametrize(
    "stop",
    [StopReason.MAX_TOKENS, StopReason.REFUSAL, StopReason.CONTEXT_FULL, StopReason.OTHER],
)
async def test_abnormal_stop_runs_no_tools_and_keeps_only_text(stop: StopReason) -> None:
    rig = Rig(reply("partial", call("read"), stop=stop, detail="why"))
    await rig.run()
    assert rig.reason() is ev.FinishReason.ERROR
    assert rig.tools.calls == []
    assert rig.session.messages[-1].text == "partial"
    assert not rig.session.messages[-1].tool_calls
    error = next(e for e in rig.events if isinstance(e, ev.Error))
    assert "(why)" in error.message


async def test_provider_error_ends_the_turn_and_next_turn_works() -> None:
    rig = Rig(ProviderError("bad key SECRET"), reply("fine"))
    await rig.run()
    assert rig.reason() is ev.FinishReason.ERROR
    assert next(e for e in rig.events if isinstance(e, ev.Error)).message == "bad key [redacted]"
    await rig.run("again")
    assert rig.reason() is ev.FinishReason.COMPLETED


async def test_stream_without_completion_is_an_error() -> None:
    rig = Rig([ProviderTextDelta("half")])
    await rig.run()
    assert rig.reason() is ev.FinishReason.ERROR
    assert rig.session.messages[-1].text == "half"


async def test_tool_output_is_redacted_everywhere() -> None:
    rig = Rig(reply("", call("read")), reply("ok"))
    rig.tools.output = "key=SECRET"
    await rig.run()
    assert "SECRET" not in repr(rig.events) + repr(rig.session.messages)


async def test_cancel_while_streaming() -> None:
    rig = Rig(HangAfter([ProviderTextDelta("so far")]), reply("ok"))
    asyncio.get_running_loop().call_later(0.05, rig.agent.cancel)
    await asyncio.wait_for(rig.run(), 5)
    assert rig.reason() is ev.FinishReason.CANCELLED
    assert rig.session.messages[-1].text == "so far"
    assert rig.provider.closed == 1
    await rig.run("again")
    assert rig.reason() is ev.FinishReason.COMPLETED


async def test_cancel_while_a_tool_runs() -> None:
    rig = Rig(reply("", call("read", "1"), call("hang", "2"), call("read", "3")))

    async def cancel() -> None:
        await rig.tools.hanging.wait()
        rig.agent.cancel()

    await asyncio.wait_for(asyncio.gather(rig.run(), cancel()), 5)
    assert rig.reason() is ev.FinishReason.CANCELLED
    assert rig.tools.cleaned_up
    done, running, unstarted = rig.results()
    assert done.content == "ok"
    assert "may have partly run" in running.content
    assert "Not run" in unstarted.content


async def test_cancel_while_waiting_for_approval() -> None:
    approver = HangingApprover()
    rig = Rig(reply("", call("write")), approver=approver)

    async def cancel() -> None:
        await approver.asked.wait()
        rig.agent.cancel()

    await asyncio.wait_for(asyncio.gather(rig.run(), cancel()), 5)
    assert rig.reason() is ev.FinishReason.CANCELLED
    assert rig.tools.calls == []
    assert "Not run" in rig.results()[0].content


@pytest.mark.parametrize("stop_after", range(1, 12))
async def test_history_is_valid_when_the_consumer_walks_away(stop_after: int) -> None:
    rig = Rig(reply("hi", call("read", "1"), call("read", "2")), reply("done"))
    events = rig.agent.run(rig.session, "go")
    for _ in range(stop_after):
        if await anext(events, None) is None:
            break
    await events.aclose()
    # The very first event precedes the user message, so history may still be empty.
    assert_valid_history(rig.session)


async def test_history_is_valid_when_the_task_is_killed() -> None:
    rig = Rig(reply("", call("hang")))
    task = asyncio.create_task(rig.run())
    await rig.tools.hanging.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert_valid_history(rig.session)


async def test_cancel_when_idle_does_nothing() -> None:
    rig = Rig(reply("ok"))
    rig.agent.cancel()
    await rig.run()
    assert rig.reason() is ev.FinishReason.COMPLETED


async def test_nothing_is_changed_before_the_model_read_the_news() -> None:
    """Calls written next to a search hold a guess where its answer should be."""
    rig = Rig(
        reply("", call("write", "0"), call("read", "1"), call("read", "2"), call("execute", "3")),
        reply("", call("execute", "4")),
        reply("done"),
        mode=Mode.AUTO,
    )
    rig.tools.news = frozenset({"read"})
    await rig.run()
    assert [name for name, _ in rig.tools.calls] == ["write", "read", "read", "execute"]
    refused = rig.results()[3]
    assert refused.is_error and "before you had the result of read" in refused.content
    assert not rig.results()[4].is_error
