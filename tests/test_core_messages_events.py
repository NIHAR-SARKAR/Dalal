from __future__ import annotations

import ast
from pathlib import Path

import pytest

import dalal.core
from dalal.core import events as ev
from dalal.core.context import Session, build_system_prompt
from dalal.core.messages import Message, OpaqueBlock, ToolCallBlock, ToolResultBlock, Usage

ALL_EVENTS: list[ev.AgentEvent] = [
    ev.TurnStarted(user_input="hi"),
    ev.TextDelta(text="é✓"),
    ev.ToolRequested(call_id="1", name="t", args={"a": [1, None]}),
    ev.ToolStarted(call_id="1", name="t"),
    ev.ToolFinished(call_id="1", name="t", content="x", is_error=False, duration=0.5),
    ev.UsageUpdated(last=Usage(input_tokens=1), total=Usage(input_tokens=2)),
    ev.Compacted(summary="s"),
    ev.Error(message="m"),
    ev.TurnFinished(reason=ev.FinishReason.CANCELLED),
]


@pytest.mark.parametrize("event", ALL_EVENTS, ids=lambda e: e.type)
def test_events_survive_json(event: ev.AgentEvent) -> None:
    assert ev.agent_event_adapter.validate_json(event.model_dump_json()) == event


def test_messages_survive_json() -> None:
    message = Message(
        role="assistant",
        blocks=(
            OpaqueBlock(provider="anthropic", data={"type": "thinking", "signature": "s"}),
            ToolCallBlock(id="1", name="t", invalid_json="{"),
            ToolResultBlock(call_id="1", content="r", is_error=True),
        ),
    )
    assert Message.model_validate_json(message.model_dump_json()) == message


def test_context_percent() -> None:
    session = Session(last_usage=Usage(input_tokens=10, output_tokens=10, cache_read_tokens=30))
    assert session.context_percent(200) == 25
    assert session.context_percent(None) is None
    assert session.context_percent(10) == 100


def test_system_prompt_is_stable() -> None:
    args = {"folder": Path("x"), "system": "Linux", "shell": "bash"}
    assert build_system_prompt(**args) == build_system_prompt(**args)  # type: ignore[arg-type]


def test_core_never_prints_or_reads_input() -> None:
    root = Path(dalal.core.__file__).parent
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name):
                assert node.id not in {"print", "input"}, f"{path.name}:{node.lineno}"
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"stdout", "stdin", "stderr"}, path.name
