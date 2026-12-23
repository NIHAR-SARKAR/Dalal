from __future__ import annotations

import asyncio

from dalal.core import events as ev
from dalal.core.agent import Agent
from dalal.core.context import Session
from dalal.core.messages import Message, OpaqueBlock, ToolResultBlock, Usage
from dalal.core.permissions import PermissionPolicy
from dalal.core.ports import ProviderError, ProviderTextDelta, StopReason
from tests.fakes import (
    FakeApprover,
    FakeProvider,
    FakeTools,
    HangAfter,
    Step,
    assert_valid_history,
    call,
    reply,
)

OPAQUE = OpaqueBlock(provider="p", data={"signature": "x"})


def make(
    *script: Step, window: int | None = 100, system: str = "sys"
) -> tuple[Agent, FakeProvider]:
    provider = FakeProvider(list(script))
    agent = Agent(
        provider,
        [FakeTools()],
        FakeApprover(),
        PermissionPolicy(),
        system=system,
        context_window=window,
        redact=lambda s: s.replace("SECRET", "[redacted]"),
    )
    return agent, provider


def busy_session() -> Session:
    return Session(
        messages=[
            Message.user("old request"),
            Message(role="assistant", blocks=(OPAQUE, *Message.assistant("old answer").blocks)),
        ],
        last_usage=Usage(input_tokens=90),
        last_request="old request",
    )


async def test_full_context_is_summarised_before_the_next_reply() -> None:
    agent, provider = make(reply("the SECRET summary"), reply("new answer"))
    session = busy_session()
    events = [e async for e in agent.run(session, "new request")]
    kinds = [e.type for e in events]
    assert kinds.index("compacted") < kinds.index("text_delta")
    summary_request, next_request = provider.requests
    assert "Summarise" in summary_request[-1].text and provider.allow_tools_seen == [False, True]
    (first,) = next_request
    assert "the [redacted] summary" in first.text and "new request" in first.text
    assert "old answer" not in first.text
    assert session.messages[-1].text == "new answer"
    assert_valid_history(session)


async def test_compacts_between_tool_steps_when_results_are_large() -> None:
    agent, provider = make(reply("", call("read")), reply("summary"), reply("done"), window=1000)
    agent._sources[0].output = "x" * 4000  # type: ignore[attr-defined]
    session = Session()
    events = [e async for e in agent.run(session, "go")]
    assert any(isinstance(e, ev.Compacted) for e in events)
    assert "Carry on" in provider.requests[2][0].text
    assert events[-1] == ev.TurnFinished(reason=ev.FinishReason.COMPLETED)
    assert_valid_history(session)


async def test_no_automatic_compaction_without_a_known_window() -> None:
    agent, provider = make(reply("answer"), window=None)
    async for _ in agent.run(busy_session(), "x"):
        pass
    assert len(provider.requests) == 1


async def test_manual_compaction_waits_for_the_user() -> None:
    agent, _ = make(reply("summary"))
    session = busy_session()
    events = [e async for e in agent.compact(session)]
    assert [e.type for e in events] == ["compacted", "usage_updated", "turn_finished"]
    assert [m.role for m in session.messages] == ["user", "assistant"]
    assert "old request" in session.messages[0].text
    assert "Carry on" not in session.messages[0].text


async def test_too_long_history_is_retried_with_short_results() -> None:
    agent, provider = make(reply("", stop=StopReason.CONTEXT_FULL), reply("summary"))
    session = busy_session()
    session.messages += [
        Message(role="assistant", blocks=(call("read"),)),
        Message(role="user", blocks=(ToolResultBlock(call_id="c1", content="y" * 9000),)),
    ]
    async for _ in agent.compact(session):
        pass
    retry = provider.requests[1]
    assert len(retry[3].blocks[0].content) < 2100  # type: ignore[union-attr]
    assert all(b.type != "opaque" for m in retry for b in m.blocks)
    assert "summary" in session.messages[0].text


async def test_failure_leaves_history_alone_and_the_turn_goes_on() -> None:
    agent, _ = make(ProviderError("a"), ProviderError("b"), reply("still works"))
    session = busy_session()
    events = [e async for e in agent.run(session, "x")]
    assert events[-1] == ev.TurnFinished(reason=ev.FinishReason.COMPLETED)
    assert len(session.messages) == 4

    agent, _ = make(ProviderError("a"), ProviderError("b"))
    before = list(session.messages)
    events = [e async for e in agent.compact(session)]
    assert events[-1] == ev.TurnFinished(reason=ev.FinishReason.ERROR)
    assert session.messages == before


async def test_cancelled_compaction_leaves_history_alone() -> None:
    agent, _ = make(HangAfter([ProviderTextDelta("x")]))
    session = busy_session()
    before = list(session.messages)
    asyncio.get_running_loop().call_later(0.05, agent.cancel)
    events = [e async for e in agent.compact(session)]
    assert events == [ev.TurnFinished(reason=ev.FinishReason.CANCELLED)]
    assert session.messages == before


async def test_opaque_blocks_survive_only_an_unchanged_prefix() -> None:
    session = busy_session()
    session.last_usage = Usage()
    for system, kept in (("one", True), ("one", True), ("two", False)):
        agent, provider = make(reply("ok"), system=system)
        async for _ in agent.run(session, "x"):
            pass
        assert any(OPAQUE in m.blocks for m in provider.requests[0]) is kept
