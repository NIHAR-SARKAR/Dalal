"""Adapters run through the real SDKs against a fake HTTP transport."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import openai
import pytest

from dalal.core.messages import (
    Message,
    OpaqueBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from dalal.core.ports import (
    ModelInfo,
    Provider,
    ProviderCompleted,
    ProviderError,
    ProviderRefused,
    ProviderTextDelta,
    Risk,
    StopReason,
    ToolSpec,
)
from dalal.providers.anthropic import AnthropicProvider, to_anthropic
from dalal.providers.openai_compat import OpenAICompatProvider, api_error, to_openai

TOOL = ToolSpec("read", "Reads", {"type": "object", "properties": {}}, Risk.READ)
THINKING = {"type": "thinking", "thinking": "", "signature": "sig=="}


class Server:
    """Answers every request with one canned response and records the request bodies."""

    def __init__(self, body: str = "", status: int = 200, content_type: str = "") -> None:
        self.body, self.status = body, status
        self.content_type = content_type or "text/event-stream"
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content or b"{}"))
        return httpx2.Response(
            self.status, headers={"content-type": self.content_type}, text=self.body
        )

    @property
    def http(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self))


def claude(server: Server, base_url: str = "https://api.anthropic.com") -> AnthropicProvider:
    client = anthropic.AsyncAnthropic(
        api_key="test", base_url=base_url, http_client=server.http, max_retries=0
    )
    return AnthropicProvider("some-model", "test", base_url=base_url, client=client)


def compat(
    server: Server, base_url: str = "https://api.openai.com/v1", max_tokens: int | None = None
) -> OpenAICompatProvider:
    client = openai.AsyncOpenAI(
        api_key="test", base_url=base_url, http_client=server.http, max_retries=0
    )
    return OpenAICompatProvider(
        "some-model", "test", base_url=base_url, max_tokens=max_tokens, client=client
    )


async def collect(provider: Provider, allow_tools: bool = True) -> tuple[str, ProviderCompleted]:
    text, done = "", None
    stream = provider.stream("sys", [Message.user("hi")], [TOOL], allow_tools=allow_tools)
    async for event in stream:
        if isinstance(event, ProviderTextDelta):
            text += event.text
        else:
            assert done is None
            done = event
    assert done is not None
    return text, done


# --- Anthropic ---------------------------------------------------------------------------


def sse(*events: dict[str, Any]) -> str:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def claude_reply(
    *blocks: tuple[dict[str, Any], list[dict[str, Any]]], stop: str, **delta: Any
) -> str:
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "some-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 1,
                    "cache_read_input_tokens": 100,
                    "cache_creation_input_tokens": 20,
                },
            },
        }
    ]
    for index, (start, deltas) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None, **delta},
            "usage": {"output_tokens": 7},
        }
    )
    events.append({"type": "message_stop"})
    return sse(*events)


def text_block(*parts: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return {"type": "text", "text": ""}, [{"type": "text_delta", "text": p} for p in parts]


def tool_block(*parts: str, id: str = "toolu_1") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return (
        {"type": "tool_use", "id": id, "name": "read", "input": {}},
        [{"type": "input_json_delta", "partial_json": p} for p in parts],
    )


async def test_claude_text_thinking_and_tools() -> None:
    thinking = (
        {"type": "thinking", "thinking": "", "signature": ""},
        [{"type": "signature_delta", "signature": "sig=="}],
    )
    server = Server(
        claude_reply(
            thinking, text_block("Hel", "lo"), tool_block('{"path"', ': "a"}'), stop="tool_use"
        )
    )
    text, done = await collect(claude(server))
    assert text == "Hello"
    assert done.stop_reason is StopReason.TOOL_USE
    assert done.usage == Usage(
        input_tokens=10, output_tokens=7, cache_read_tokens=100, cache_write_tokens=20
    )
    opaque, said, call = done.message.blocks
    assert opaque == OpaqueBlock(provider="anthropic", data=THINKING)
    assert said == TextBlock(text="Hello")
    assert call == ToolCallBlock(id="toolu_1", name="read", args={"path": "a"})
    # What we got must go back unchanged.
    assert to_anthropic([done.message])[0]["content"] == [
        THINKING,
        {"type": "text", "text": "Hello"},
        {"type": "tool_use", "id": "toolu_1", "name": "read", "input": {"path": "a"}},
    ]


async def test_claude_request() -> None:
    server = Server(claude_reply(text_block("x"), stop="end_turn"))
    await collect(claude(server))
    await collect(claude(server), allow_tools=False)
    await collect(claude(server, "https://proxy.example"))
    first, chat, proxy = server.requests
    assert first["model"] == "some-model" and first["system"] == "sys" and first["stream"]
    assert first["cache_control"] == {"type": "ephemeral"}
    assert first["tools"][0]["eager_input_streaming"] is True
    assert "tool_choice" not in first
    assert chat["tool_choice"] == {"type": "none"} and chat["tools"] == first["tools"]
    assert "cache_control" not in proxy and "eager_input_streaming" not in proxy["tools"][0]


async def test_claude_cut_off_arguments_are_flagged() -> None:
    server = Server(claude_reply(tool_block('{"path": "a", "x": "unfin'), stop="tool_use"))
    _, done = await collect(claude(server))
    (call,) = done.message.tool_calls
    assert call.args == {} and call.invalid_json == '{"path": "a", "x": "unfin'
    assert to_anthropic([done.message])[0]["content"][0]["input"] == {
        "INVALID_JSON": call.invalid_json
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("end_turn", StopReason.END),
        ("max_tokens", StopReason.MAX_TOKENS),
        ("model_context_window_exceeded", StopReason.CONTEXT_FULL),
        ("schema_enforcement_failed", StopReason.OTHER),
        ("something_new", StopReason.OTHER),
    ],
)
async def test_claude_stop_reasons(raw: str, expected: StopReason) -> None:
    _, done = await collect(claude(Server(claude_reply(text_block("x"), stop=raw))))
    assert done.stop_reason is expected


async def test_claude_refusal_detail() -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": "no"}
    body = claude_reply(text_block("x"), stop="refusal", stop_details=details)
    _, done = await collect(claude(Server(body)))
    assert done.stop_reason is StopReason.REFUSAL
    assert done.detail == "cyber: no"


async def test_claude_errors() -> None:
    body = json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "m"}})
    with pytest.raises(ProviderError, match="dalal configure"):
        await collect(claude(Server(body, 401, "application/json")))
    overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    started = claude_reply(text_block("x"), stop="end_turn").split("event: message_delta")[0]
    with pytest.raises(ProviderError, match="Overloaded"):
        await collect(claude(Server(started + sse(overloaded))))


async def test_claude_lists_models() -> None:
    model = {
        "id": "some-model",
        "type": "model",
        "display_name": "Some",
        "created_at": "2026-01-01T00:00:00Z",
        "lifecycle": "active",
        "max_input_tokens": 1000,
        "max_tokens": 100,
    }
    body = {"data": [model], "has_more": False, "first_id": "x", "last_id": "x"}
    server = Server(json.dumps(body), 200, "application/json")
    assert await claude(server).list_models() == [ModelInfo("some-model", 1000, 100)]


def test_claude_history_with_ids_from_another_provider() -> None:
    history = [
        Message(role="assistant", blocks=(ToolCallBlock(id="functions.x:0", name="x", args={}),)),
        Message(role="user", blocks=(ToolResultBlock(call_id="functions.x:0", content="ok"),)),
    ]
    call, result = (m["content"][0] for m in to_anthropic(history))
    assert call["id"] == result["tool_use_id"] and call["id"].replace("_", "").isalnum()


def test_claude_history_skips_foreign_and_empty_blocks() -> None:
    foreign = Message(role="assistant", blocks=(OpaqueBlock(provider="other", data={}),))
    result = Message(role="user", blocks=(ToolResultBlock(call_id="1", content=""),))
    assert to_anthropic([foreign, result]) == [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "1",
                    "content": "(empty)",
                    "is_error": False,
                }
            ],
        }
    ]


# --- OpenAI compatible -------------------------------------------------------------------


def chunks(*deltas: dict[str, Any], finish: str | None, usage: bool = True) -> str:
    base = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "some-model"}
    out = [{**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas]
    if finish:
        out.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    if usage:
        counts = {
            "prompt_tokens": 50,
            "completion_tokens": 5,
            "total_tokens": 55,
            "prompt_tokens_details": {"cached_tokens": 30},
        }
        out.append({**base, "choices": [], "usage": counts})
    return "".join(f"data: {json.dumps(c)}\n\n" for c in out) + "data: [DONE]\n\n"


def tool_delta(index: int, args: str, id: str | None = None, name: str | None = None) -> Any:
    function = {"arguments": args} | ({"name": name} if name else {})
    call = {"index": index, "function": function} | ({"id": id} if id else {})
    return {"tool_calls": [call]}


async def test_compat_text_and_parallel_tools() -> None:
    server = Server(
        chunks(
            {"role": "assistant", "content": "Hel"},
            {"content": "lo"},
            tool_delta(0, "", "a", "read"),
            tool_delta(0, '{"path":'),
            tool_delta(0, ' "x"}'),
            tool_delta(1, "{}", "b", "read"),
            finish="tool_calls",
        )
    )
    text, done = await collect(compat(server))
    assert text == "Hello"
    assert done.stop_reason is StopReason.TOOL_USE
    assert [(c.id, c.args) for c in done.message.tool_calls] == [("a", {"path": "x"}), ("b", {})]
    assert done.usage == Usage(input_tokens=20, output_tokens=5, cache_read_tokens=30)


async def test_compat_text_in_parts() -> None:
    """Mistral's models do this when they name a source."""
    parts = [{"type": "text", "text": "It is 5"}, {"type": "reference", "reference_ids": [0]}]
    body = chunks({"content": "So: "}, {"content": parts}, {"content": "."}, finish="stop")
    text, done = await collect(compat(Server(body)))
    assert text == "So: It is 5." and done.message.text == text


async def test_compat_server_quirks() -> None:
    # Same index for every call, a repeated id, no ids at all, and "stop" as the reason.
    body = chunks(
        tool_delta(0, "{}", "a", "read"),
        tool_delta(0, "{}", "b", "read"),
        tool_delta(1, "{}", "a", "read"),
        tool_delta(2, "{", None, "read"),
        finish="stop",
        usage=False,
    )
    _, done = await collect(compat(Server(body)))
    ids = [c.id for c in done.message.tool_calls]
    assert ids[:2] == ["a", "b"] and len(set(ids)) == 4 and all(ids)
    assert done.message.tool_calls[3].invalid_json == "{"
    assert done.stop_reason is StopReason.TOOL_USE


@pytest.mark.parametrize(
    ("deltas", "finish", "expected"),
    [
        ([{"content": "x"}], "stop", StopReason.END),
        ([{"content": "x"}], "length", StopReason.MAX_TOKENS),
        ([{"content": "x"}], "content_filter", StopReason.REFUSAL),
        ([{"refusal": "no"}], "stop", StopReason.REFUSAL),
        ([{"content": "x"}], "odd", StopReason.OTHER),
    ],
)
async def test_compat_stop_reasons(deltas: list[Any], finish: str, expected: StopReason) -> None:
    _, done = await collect(compat(Server(chunks(*deltas, finish=finish))))
    assert done.stop_reason is expected


async def test_compat_cut_stream_is_an_error() -> None:
    with pytest.raises(ProviderError, match="ended early"):
        await collect(compat(Server(chunks({"content": "x"}, finish=None))))


async def test_compat_request() -> None:
    server = Server(chunks({"content": "x"}, finish="stop"))
    await collect(compat(server, max_tokens=9))
    await collect(compat(server, "http://localhost:11434/v1", max_tokens=9), allow_tools=False)
    official, local = server.requests
    assert official["max_completion_tokens"] == 9 and "max_tokens" not in official
    assert local["max_tokens"] == 9 and "max_completion_tokens" not in local
    assert local["tool_choice"] == "none" and "tool_choice" not in official
    assert official["tools"][0]["function"]["parameters"] == TOOL.input_schema


def test_compat_history() -> None:
    history = [
        Message.user("go"),
        Message(
            role="assistant",
            blocks=(
                OpaqueBlock(provider="anthropic", data=THINKING),
                ToolCallBlock(id="1", name="read", args={"a": 1}),
                ToolCallBlock(id="2", name="read", invalid_json="{"),
            ),
        ),
        Message(
            role="user",
            blocks=(
                ToolResultBlock(call_id="1", content="ok"),
                ToolResultBlock(call_id="2", content="bad", is_error=True),
            ),
        ),
    ]
    system, user, assistant, first, second = to_openai("sys", history)
    assert system == {"role": "system", "content": "sys"}
    assert user == {"role": "user", "content": "go"}
    assert assistant["content"] is None
    assert [c["function"]["arguments"] for c in assistant["tool_calls"]] == [
        '{"a": 1}',
        '{"INVALID_JSON": "{"}',
    ]
    assert first == {"role": "tool", "tool_call_id": "1", "content": "ok"}
    assert second["content"] == "Error: bad"


@pytest.mark.parametrize("make", [claude, compat])
async def test_connection_failure_is_reported(make: Callable[[Server], Provider]) -> None:
    class Broken(Server):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(ProviderError, match="Could not connect"):
        await collect(make(Broken()))


def test_a_message_after_results_without_an_answer() -> None:
    """After an error the chat has to go on, and Mistral insists on this order."""
    asks = ToolCallBlock(id="1", name="t", args={})
    messages = [
        Message.user("go"),
        Message(role="assistant", blocks=(asks,)),
        Message(role="user", blocks=(ToolResultBlock(call_id="1", content="x"),)),
        Message.user("again"),
    ]
    roles = [m["role"] for m in to_openai("s", messages)]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert [m["role"] for m in to_openai("s", messages[:3])][-1] == "tool"


def test_a_filter_of_the_service_is_told_apart() -> None:
    request = httpx2.Request("POST", "https://example.com")
    blocked = openai.APIError("Error code: 400", request, body='{"finish_reason":"content_filter"}')
    assert isinstance(api_error(blocked), ProviderRefused)
    other = openai.APIError("Error code: 400", request, body=None)
    assert not isinstance(api_error(other), ProviderRefused)
