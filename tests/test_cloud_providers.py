"""Azure, Bedrock and the Responses API, against canned replies."""

from __future__ import annotations

import base64
import json
import sys
import zlib
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import openai
import pytest
from anthropic import AsyncAnthropicFoundry

from dalal.core.messages import (
    Message,
    OpaqueBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from dalal.core.ports import ModelInfo, Provider, ProviderError, StopReason
from dalal.providers import build_provider
from dalal.providers.anthropic import AnthropicProvider
from dalal.providers.azure import AzureProvider, endpoint
from dalal.providers.bedrock import BedrockProvider, read_events, to_converse
from dalal.providers.openai_compat import OpenAICompatProvider
from dalal.providers.openai_responses import OpenAIResponsesProvider, to_responses
from dalal.storage import config as cfg
from dalal.storage import secrets
from tests.test_providers import Server, claude_reply, collect, sse, text_block
from tests.test_storage import MemoryStore

HISTORY = [
    Message.user("go"),
    Message(
        role="assistant",
        blocks=(
            OpaqueBlock(provider="openai", data={"type": "reasoning", "id": "rs"}),
            OpaqueBlock(provider="bedrock", data={"model": "m", "content": {"x": 1}}),
            TextBlock(text="looking"),
            ToolCallBlock(id="a b", name="read", args={"p": 1}),
        ),
    ),
    Message(role="user", blocks=(ToolResultBlock(call_id="a b", content="no", is_error=True),)),
]

# --- Responses API ---


def responses(server: Server, **options: Any) -> OpenAIResponsesProvider:
    client = openai.AsyncOpenAI(api_key="test", http_client=server.http, max_retries=0)
    return OpenAIResponsesProvider("some-model", "test", client=client, **options)


def finished(*output: dict[str, Any], status: str = "completed", **extra: Any) -> dict[str, Any]:
    response = {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "some-model",
        "output": list(output),
        "status": status,
        "tools": [],
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "usage": {
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 80},
            "output_tokens": 7,
            "output_tokens_details": {"reasoning_tokens": 3},
            "total_tokens": 107,
        },
        **extra,
    }
    return {"type": f"response.{status}", "sequence_number": 9, "response": response}


def said(text: str, kind: str = "output_text") -> dict[str, Any]:
    key = "refusal" if kind == "refusal" else "text"
    part = {"type": kind, key: text, "annotations": []}
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [part],
    }


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc=="}
CALL = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "read",
    "arguments": '{"a": 1}',
    "status": "completed",
}


def delta(text: str) -> dict[str, Any]:
    return {
        "type": "response.output_text.delta",
        "sequence_number": 1,
        "item_id": "msg_1",
        "output_index": 0,
        "content_index": 0,
        "delta": text,
        "logprobs": [],
    }


async def test_responses_text_reasoning_and_tools() -> None:
    server = Server(sse(delta("he"), delta("llo"), finished(REASONING, said("hello"), CALL)))
    text, done = await collect(responses(server, max_tokens=9))
    assert text == "hello" and done.stop_reason is StopReason.TOOL_USE
    reasoning, words, call = done.message.blocks
    assert reasoning == OpaqueBlock(provider="openai", data=REASONING)
    assert words == TextBlock(text="hello")
    assert call == ToolCallBlock(id="call_1", name="read", args={"a": 1})
    assert done.usage == Usage(input_tokens=20, output_tokens=7, cache_read_tokens=80)
    (request,) = server.requests
    assert request["store"] is False and request["max_output_tokens"] == 9
    assert request["instructions"] == "sys" and "tool_choice" not in request
    assert request["tools"][0]["name"] == "read" and request["tools"][0]["strict"] is False
    assert to_responses([done.message])[0] == REASONING


@pytest.mark.parametrize(
    ("event", "stop"),
    [
        (finished(said("x")), StopReason.END),
        (finished(said("no", "refusal")), StopReason.REFUSAL),
        (
            finished(CALL, status="incomplete", incomplete_details={"reason": "max_output_tokens"}),
            StopReason.MAX_TOKENS,
        ),
        (
            finished(status="incomplete", incomplete_details={"reason": "content_filter"}),
            StopReason.REFUSAL,
        ),
        (
            finished(status="incomplete", incomplete_details={"reason": "steered"}),
            StopReason.OTHER,
        ),
    ],
)
async def test_responses_stop_reasons(event: dict[str, Any], stop: StopReason) -> None:
    _, done = await collect(responses(Server(sse(event))), allow_tools=False)
    assert done.stop_reason is stop


async def test_responses_failures() -> None:
    failed = finished(status="failed", error={"code": "server_error", "message": "it broke"})
    for body, message in ((sse(failed), "it broke"), (sse(delta("x")), "ended early")):
        with pytest.raises(ProviderError, match=message):
            await collect(responses(Server(body)))


def test_responses_history() -> None:
    user, reasoning, text, call, result = to_responses(HISTORY)
    assert user == {"role": "user", "content": "go"}
    assert reasoning == {"type": "reasoning", "id": "rs"}
    assert text == {"role": "assistant", "content": "looking"}
    assert (call["call_id"], call["arguments"]) == ("a b", '{"p": 1}')
    assert result == {"type": "function_call_output", "call_id": "a b", "output": "Error: no"}
    # Reasoning from another service is left out.
    assert len(to_responses(HISTORY, "azure")) == 4


# --- Azure ---


@pytest.mark.parametrize(
    "pasted",
    [
        "https://r.openai.azure.com",
        "https://r.openai.azure.com/",
        "https://r.openai.azure.com/openai/v1/",
        "https://r.openai.azure.com/openai/deployments/d/chat/completions?api-version=2024-10-21",
        "https://r.openai.azure.com/api/projects/p",
        "https://r.openai.azure.com/anthropic/v1/messages",
        "https://r.openai.azure.com/models",
    ],
)
def test_azure_addresses(pasted: str) -> None:
    assert endpoint(pasted, "chat") == "https://r.openai.azure.com/openai/v1"
    assert endpoint(pasted, "messages") == "https://r.openai.azure.com/anthropic"
    assert (
        endpoint("https://gateway/modelsets/x", "chat") == "https://gateway/modelsets/x/openai/v1"
    )


async def test_azure_picks_the_api() -> None:
    kinds = {
        None: OpenAIResponsesProvider,
        "responses": OpenAIResponsesProvider,
        "chat": OpenAICompatProvider,
        "messages": AnthropicProvider,
    }
    for api, kind in kinds.items():
        provider = build_provider(
            "azure",
            model="d",
            api_key="k",
            base_url="https://r.services.ai.azure.com",
            api=api,
            max_tokens=None,
        )
        assert isinstance(provider, AzureProvider) and isinstance(provider._inner, kind)
        assert provider.model == "d"
        with pytest.raises(ProviderError, match="portal"):
            await provider.list_models()
        await provider.aclose()


async def test_official_openai_uses_responses_and_others_chat() -> None:
    for address, api, kind in (
        ("https://api.openai.com/v1", None, OpenAIResponsesProvider),
        ("https://api.openai.com/v1", "chat", OpenAICompatProvider),
        ("http://localhost:1/v1", None, OpenAICompatProvider),
        ("http://localhost:1/v1", "responses", OpenAIResponsesProvider),
    ):
        provider = build_provider(
            "openai_compat", model="m", api_key="k", base_url=address, api=api, max_tokens=None
        )
        assert isinstance(provider, kind)
        await provider.aclose()


async def test_claude_on_azure(monkeypatch: pytest.MonkeyPatch) -> None:
    # A key for Anthropic itself must not travel to Azure.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "anthropic-token")
    seen: list[httpx2.Request] = []
    thinking = {"type": "thinking", "thinking": "", "signature": "s=="}
    server = Server(claude_reply((thinking, []), text_block("hi"), stop="end_turn"))

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return server(request)

    address = "https://r.services.ai.azure.com/anthropic"
    client = AsyncAnthropicFoundry(
        api_key="azure-key",
        base_url=address,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    )
    provider = AnthropicProvider("d", "azure-key", base_url=address, service="Azure", client=client)
    text, done = await collect(provider)
    assert text == "hi" and str(seen[0].url) == f"{address}/v1/messages"
    assert seen[0].headers["x-api-key"] == "azure-key"
    assert "anthropic-" not in str([v for k, v in seen[0].headers.items() if "version" not in k])
    assert done.message.blocks[0] == OpaqueBlock(provider="azure", data=thinking)
    server.status, server.body, server.content_type = 401, "{}", "application/json"
    with pytest.raises(ProviderError, match="Azure rejected"):
        await collect(provider)


# --- Bedrock ---


def frame(name: str, data: dict[str, Any], kind: str = "event") -> bytes:
    headers = b"\x03odd\x04\x00\x00\x00\x01"  # a header of a type that is skipped
    for key, value in ((":message-type", kind), (f":{kind}-type", name)):
        headers += bytes([len(key)]) + key.encode() + b"\x07"
        headers += len(value).to_bytes(2, "big") + value.encode()
    payload = json.dumps(data).encode()
    start = (16 + len(headers) + len(payload)).to_bytes(4, "big") + len(headers).to_bytes(4, "big")
    body = start + zlib.crc32(start).to_bytes(4, "big") + headers + payload
    return body + zlib.crc32(body).to_bytes(4, "big")


def bit(index: int, **delta: Any) -> bytes:
    return frame("contentBlockDelta", {"contentBlockIndex": index, "delta": delta})


def tool_start(index: int) -> bytes:
    start = {"toolUse": {"toolUseId": "t1", "name": "read"}}
    return frame("contentBlockStart", {"contentBlockIndex": index, "start": start})


def ending(reason: str) -> bytes:
    usage = {"inputTokens": 5, "outputTokens": 6, "cacheReadInputTokens": 70}
    return frame("messageStop", {"stopReason": reason}) + frame("metadata", {"usage": usage})


class Aws:
    """Answers in turn with bytes (a stream), a dict (JSON) or a string (a 400 error)."""

    def __init__(self, *answers: bytes | dict[str, Any] | str) -> None:
        self.answers = list(answers)
        self.seen: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, bytes):
            return httpx2.Response(200, content=answer)
        if isinstance(answer, str):
            return httpx2.Response(400, json={"message": answer})
        return httpx2.Response(200, json=answer)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.seen]

    def client(self, address: str) -> openai.AsyncOpenAI:
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(self))
        return openai.AsyncOpenAI(
            api_key="aws-key", base_url=address, http_client=http, max_retries=0
        )

    def provider(self, model: str = "m", **options: Any) -> BedrockProvider:
        address = "https://bedrock-runtime.us-east-1.amazonaws.com"
        return BedrockProvider(
            model,
            "aws-key",
            base_url=address,
            client=self.client(address),
            control=self.client("https://bedrock.us-east-1.amazonaws.com"),
            **options,
        )


async def test_bedrock_text_reasoning_and_tools() -> None:
    aws = Aws(
        frame("messageStart", {"role": "assistant"})
        + bit(0, reasoningContent={"text": "hm"})
        + bit(0, reasoningContent={"signature": "sig"})
        + bit(1, text="hé")
        + bit(1, text="llo")
        + tool_start(2)
        + bit(2, toolUse={"input": '{"a":'})
        + bit(2, toolUse={"input": " 1}"})
        + frame("contentBlockStop", {"contentBlockIndex": 2})
        + ending("tool_use")
    )
    text, done = await collect(aws.provider("arn:aws:x/y", max_tokens=9))
    assert text == "héllo" and done.stop_reason is StopReason.TOOL_USE
    reasoning, words, call = done.message.blocks
    assert words == TextBlock(text="héllo")
    assert call == ToolCallBlock(id="t1", name="read", args={"a": 1})
    assert done.usage == Usage(input_tokens=5, output_tokens=6, cache_read_tokens=70)
    (request,) = aws.seen
    assert request.url.raw_path == b"/model/arn%3Aaws%3Ax%2Fy/converse-stream"
    assert request.headers["authorization"] == "Bearer aws-key"
    (body,) = aws.bodies
    point = {"cachePoint": {"type": "default"}}
    assert body["system"] == [{"text": "sys"}, point]
    assert body["messages"][-1]["content"] == [{"text": "hi"}, point]
    assert body["inferenceConfig"] == {"maxTokens": 9}
    assert body["toolConfig"]["tools"][0]["toolSpec"]["name"] == "read"
    # Reasoning goes back unchanged, but only to the model that wrote it.
    content = {"reasoningContent": {"reasoningText": {"text": "hm", "signature": "sig"}}}
    assert to_converse([done.message], "arn:aws:x/y")[0]["content"][0] == content
    assert "reasoningContent" not in str(to_converse([done.message], "other"))
    assert isinstance(reasoning, OpaqueBlock)


async def test_bedrock_drops_options_a_model_turns_down() -> None:
    message = {
        "content": [
            {"reasoningContent": {"redactedContent": base64.b64encode(b"zz").decode()}},
            {"text": "ok"},
            {"toolUse": {"toolUseId": "t1", "name": "read", "input": {"a": 1}}},
        ]
    }
    whole = {"output": {"message": message}, "stopReason": "tool_use", "usage": {"inputTokens": 1}}
    aws = Aws(
        "This model doesn't support tool use in streaming mode.",
        "extraneous key [cachePoint] is not permitted",
        whole,
        whole,
    )
    provider = aws.provider()
    text, done = await collect(provider)
    assert text == "ok" and done.message.tool_calls[0].args == {"a": 1}
    redacted = done.message.blocks[0]
    assert isinstance(redacted, OpaqueBlock)
    assert redacted.data["content"] == {"redactedContent": base64.b64encode(b"zz").decode()}
    await collect(provider)  # what was learned is remembered
    assert [r.url.path.split("/")[-1] for r in aws.seen] == ["converse-stream", *["converse"] * 3]
    assert ["cachePoint" in str(b) for b in aws.bodies] == [True, True, False, False]


async def test_bedrock_error_in_the_request_itself() -> None:
    aws = Aws("bad input", "bad input", bit(0, text="x") + ending("end_turn"))
    provider = aws.provider()
    with pytest.raises(ProviderError, match="returned an error: bad input"):
        await collect(provider)
    await collect(provider)
    assert "cachePoint" in str(aws.bodies[-1])  # caching was not to blame


async def test_bedrock_without_tools() -> None:
    signed = bit(0, reasoningContent={"text": "", "signature": "s"})
    aws = Aws(signed + bit(1, text="x") + ending("end_turn"))
    _, done = await collect(aws.provider(), allow_tools=False)
    (body,) = aws.bodies
    assert "toolConfig" in body and "switched off" in body["messages"][-1]["content"][-2]["text"]
    assert done.message.blocks == (TextBlock(text="x"),)


@pytest.mark.parametrize(
    ("reason", "stop"),
    [
        ("max_tokens", StopReason.MAX_TOKENS),
        ("guardrail_intervened", StopReason.REFUSAL),
        ("model_context_window_exceeded", StopReason.CONTEXT_FULL),
        ("malformed_tool_use", StopReason.OTHER),
    ],
)
async def test_bedrock_stop_reasons(reason: str, stop: StopReason) -> None:
    _, done = await collect(Aws(bit(0, text="x") + ending(reason)).provider())
    assert done.stop_reason is stop


GOOD = bit(0, text="x") + ending("end_turn")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (bit(0, text="x"), "ended early"),
        (GOOD[:-3], "ended early"),
        (GOOD[:20] + b"\xff" + GOOD[21:], "damaged"),
        (b"\xff" * 40, "damaged"),
        (frame("throttlingException", {"message": "slow down"}, "exception"), "slow down"),
    ],
)
async def test_bedrock_broken_streams(body: bytes, message: str) -> None:
    with pytest.raises(ProviderError, match=message):
        await collect(Aws(body).provider())


async def test_frames_can_be_split_anywhere() -> None:
    async def bytewise() -> AsyncIterator[bytes]:
        for value in GOOD:
            yield bytes([value])

    names = [name async for name, _ in read_events(bytewise())]
    assert names == ["contentBlockDelta", "messageStop", "metadata"]


def test_bedrock_history() -> None:
    user, assistant, result = to_converse(HISTORY, "m")
    assert user == {"role": "user", "content": [{"text": "go"}]}
    reasoning, _, call = assistant["content"]
    assert reasoning == {"reasoningContent": {"x": 1}}
    answer = result["content"][0]["toolResult"]
    assert answer["toolUseId"] == call["toolUse"]["toolUseId"] != "a b"
    assert answer["content"] == [{"text": "Error: no"}]


async def test_bedrock_models() -> None:
    aws = Aws(
        {"inferenceProfileSummaries": [{"inferenceProfileId": "us.b"}], "nextToken": "n/1"},
        {"inferenceProfileSummaries": [{"inferenceProfileId": "global.a"}]},
        {"modelSummaries": [{"modelId": "c"}]},
    )
    provider = aws.provider()
    assert await provider.list_models() == [
        ModelInfo("c"),
        ModelInfo("global.a"),
        ModelInfo("us.b"),
    ]
    assert aws.seen[1].url.params["nextToken"] == "n/1"
    assert {r.url.host for r in aws.seen} == {"bedrock.us-east-1.amazonaws.com"}
    await provider.aclose()


async def test_connection_failures() -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    client = openai.AsyncOpenAI(
        api_key="k",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(broken)),
        max_retries=0,
    )
    providers: list[Provider] = [
        BedrockProvider("m", "k", base_url="https://x", client=client),
        OpenAIResponsesProvider("m", "k", client=client),
    ]
    for provider in providers:
        with pytest.raises(ProviderError, match="Could not connect"):
            await collect(provider)


# --- settings and keys ---


@pytest.mark.parametrize(
    ("provider", "variable", "own", "foreign"),
    [
        (
            "azure",
            "AZURE_OPENAI_API_KEY",
            [
                "https://r.openai.azure.com",
                "https://r.services.ai.azure.com/api/projects/p",
                "https://r.cognitiveservices.azure.com",
            ],
            [
                "http://r.openai.azure.com",
                "https://r.openai.azure.com.evil.example",
                "https://evil.example/r.openai.azure.com",
                "https://r.openai.azure.com:8443",
            ],
        ),
        (
            "bedrock",
            "AWS_BEARER_TOKEN_BEDROCK",
            ["https://bedrock-runtime.eu-west-1.amazonaws.com"],
            ["https://evil.amazonaws.com", "https://bedrock-runtime.eu.evil.example"],
        ),
    ],
)
def test_cloud_keys_go_only_to_that_cloud(
    provider: str, variable: str, own: list[str], foreign: list[str]
) -> None:
    for address in own + foreign:
        settings = cfg.merge({"provider": provider, "base_url": address})
        settings.check_provider()
        found = secrets.find_api_key(settings, {variable: "key"}, MemoryStore())
        assert found == ("key" if address in own else None), address
    assert variable in secrets.secret_env_names(cfg.Settings())


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"provider": "azure"}, "needs a server address"),
        ({"provider": "bedrock"}, "needs a server address"),
        ({"provider": "anthropic", "api": "chat"}, "no api setting"),
        ({"provider": "openai_compat", "api": "messages"}, "chat or responses"),
    ],
)
def test_unusable_settings(values: dict[str, Any], problem: str) -> None:
    with pytest.raises(cfg.ConfigError, match=problem):
        cfg.merge(values).check_provider()


def test_api_does_not_follow_to_another_provider() -> None:
    mine = {"provider": "azure", "base_url": "https://r.openai.azure.com", "api": "chat"}
    assert cfg.merge(mine, {"provider": "openai_compat"}).api is None


async def test_bedrock_without_any_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AWS_BEARER_TOKEN_BEDROCK", "AWS_BEDROCK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(sys.modules, "botocore.auth", None)
    address = "https://bedrock-runtime.us-east-1.amazonaws.com"
    provider = BedrockProvider("m", None, base_url=address)
    with pytest.raises(ProviderError, match=r"AWS_BEARER_TOKEN_BEDROCK.*openai\[bedrock\]"):
        await collect(provider)
    await provider.aclose()
