"""Amazon Bedrock, through the Converse API that all its chat models share."""

from __future__ import annotations

import base64
import json
import re
import zlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import openai
from openai.providers import bedrock

from dalal.core.messages import (
    Block,
    Message,
    OpaqueBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from dalal.core.ports import (
    ModelInfo,
    ProviderCompleted,
    ProviderError,
    ProviderEvent,
    ProviderTextDelta,
    StopReason,
    ToolSpec,
)
from dalal.providers.common import parse_tool_args, replay_args, safe_call_id

TAG = "bedrock"
_HOST = re.compile(r"bedrock-runtime(?:-fips)?\.([a-z0-9-]+)\.(amazonaws\.com(?:\.cn)?)")
_CALL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_NO_TOOLS = "(Tools are switched off for this reply. Answer in text only.)"
_MAX_FRAME = 16 * 1024 * 1024

_STOP_REASONS = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "guardrail_intervened": StopReason.REFUSAL,
    "content_filtered": StopReason.REFUSAL,
    "refusal": StopReason.REFUSAL,
    "model_context_window_exceeded": StopReason.CONTEXT_FULL,
}


class BedrockProvider:
    """Signs in with a Bedrock API key, or with AWS credentials if botocore is installed.

    The OpenAI SDK's client carries the requests: it has the retries, the error types and the
    AWS request signing.
    """

    def __init__(
        self,
        model: str,
        api_key: str | None,
        *,
        base_url: str,
        max_tokens: int | None = None,
        client: openai.AsyncOpenAI | None = None,
        control: openai.AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._max_tokens = max_tokens
        self._client = client or self._make_client(self._base_url)
        self._control = control
        # What a model accepts is not published in a form a program can read, so the first
        # request finds out.
        self._caching = True
        self._streaming = True

    def _make_client(self, address: str) -> openai.AsyncOpenAI:
        if self._api_key:
            return openai.AsyncOpenAI(api_key=self._api_key, base_url=address)
        host = _HOST.fullmatch(urlsplit(self._base_url).hostname or "")
        try:
            return openai.AsyncOpenAI(
                provider=bedrock(
                    endpoint="runtime", base_url=address, region=host[1] if host else None
                )
            )
        except openai.OpenAIError as exc:
            raise _error(exc) from exc

    async def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        body: dict[str, Any] = {
            "system": [{"text": system}],
            "messages": to_converse(messages, self.model),
        }
        if self._max_tokens:
            body["inferenceConfig"] = {"maxTokens": self._max_tokens}
        if tools:
            body["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": {"json": t.input_schema},
                        }
                    }
                    for t in tools
                ]
            }
            if not allow_tools and body["messages"]:
                # Converse has no "none" choice, and needs the tools while history uses them.
                body["messages"][-1]["content"].append({"text": _NO_TOOLS})

        reply = _Reply(self.model)
        try:
            async for name, data in self._converse(body):
                if text := reply.add(name, data):
                    yield ProviderTextDelta(text)
        except openai.OpenAIError as exc:
            raise _error(exc) from exc
        # Reasoning is tied to the exact conversation, which will not contain _NO_TOOLS again.
        yield reply.completed(keep_reasoning=allow_tools)

    async def _converse(self, body: dict[str, Any]) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """The reply's events, leaving out options that this model turns down."""
        caching, streaming = self._caching, self._streaming
        while True:
            request = _with_cache_points(body) if caching else body
            try:
                if streaming:
                    response = await self._open(request)
                else:
                    result = await self._client.post(
                        self._url("converse"), cast_to=dict[str, Any], body=request
                    )
            except openai.BadRequestError as exc:
                if streaming and "stream" in _message(exc).lower():
                    streaming = False  # some models use tools only without streaming
                elif caching:
                    caching = False
                else:
                    raise
                continue
            break
        self._caching, self._streaming = caching, streaming
        if not streaming:
            for event in _as_events(result):
                yield event
            return
        try:
            async for event in read_events(_chunks(response)):
                yield event
        finally:
            await response.close()

    async def _open(self, body: dict[str, Any]) -> openai.AsyncStream[object]:
        return await self._client.post(
            self._url("converse-stream"),
            cast_to=object,
            body=body,
            options={"headers": {"Accept": "application/vnd.amazon.eventstream"}},
            stream=True,
            stream_cls=openai.AsyncStream[object],
        )

    def _url(self, action: str) -> str:
        return f"{self._base_url}/model/{quote(self.model, safe='')}/{action}"

    async def list_models(self) -> list[ModelInfo]:
        """Models that can be called by id, and the profiles that others need."""
        try:
            client = self._control = self._control or self._make_client(self._control_url())
            base = str(client.base_url).rstrip("/")
            found: list[str] = []
            token = ""
            while True:
                query = "?type=SYSTEM_DEFINED&maxResults=1000"
                if token:
                    query += f"&nextToken={quote(token, safe='')}"
                page = await client.get(f"{base}/inference-profiles{query}", cast_to=dict[str, Any])
                found += [p["inferenceProfileId"] for p in page["inferenceProfileSummaries"]]
                token = page.get("nextToken") or ""
                if not token:
                    break
            query = "?byOutputModality=TEXT&byInferenceType=ON_DEMAND"
            page = await client.get(f"{base}/foundation-models{query}", cast_to=dict[str, Any])
            found += [m["modelId"] for m in page["modelSummaries"]]
        except openai.OpenAIError as exc:
            raise _error(exc) from exc
        except (KeyError, TypeError) as exc:
            raise ProviderError("Bedrock sent a list that could not be read.") from exc
        return [ModelInfo(name) for name in sorted(set(found))]

    def _control_url(self) -> str:
        host = _HOST.fullmatch(urlsplit(self._base_url).hostname or "")
        if host is None:
            raise ProviderError("Models can be listed only at a standard Bedrock address.")
        return f"https://bedrock.{host[1]}.{host[2]}"

    async def aclose(self) -> None:
        await self._client.close()
        if self._control is not None:
            await self._control.close()


# --- requests ---


def to_converse(messages: list[Message], model: str) -> list[dict[str, Any]]:
    converted = []
    for message in messages:
        content = [c for b in message.blocks if (c := _to_block(b, model)) is not None]
        if content:
            converted.append({"role": message.role, "content": content})
    return converted


def _with_cache_points(body: dict[str, Any]) -> dict[str, Any]:
    """Mark the end of the fixed part and of the conversation, so that both are cached."""
    point = {"cachePoint": {"type": "default"}}
    *earlier, last = body["messages"]
    return body | {
        "system": [*body["system"], point],
        "messages": [*earlier, last | {"content": [*last["content"], point]}],
    }


def _to_block(block: Block, model: str) -> dict[str, Any] | None:
    match block:
        case TextBlock():
            return {"text": block.text} if block.text.strip() else None
        case ToolCallBlock():
            return {
                "toolUse": {
                    "toolUseId": safe_call_id(block.id, _CALL_ID),
                    "name": block.name,
                    "input": replay_args(block),
                }
            }
        case ToolResultBlock():
            # Only some models accept a status field, so failures are marked in the text.
            text = f"Error: {block.content}" if block.is_error else block.content
            return {
                "toolResult": {
                    "toolUseId": safe_call_id(block.call_id, _CALL_ID),
                    "content": [{"text": text if text.strip() else "(empty)"}],
                }
            }
        case OpaqueBlock():
            if block.provider == TAG and block.data.get("model") == model:
                return {"reasoningContent": block.data["content"]}
            return None


# --- replies ---


@dataclass
class _Part:
    text: str = ""
    call_id: str | None = None
    name: str = ""
    args: str = ""
    reasoning: str = ""
    signature: str = ""
    redacted: bytes = b""


@dataclass
class _Reply:
    model: str
    parts: dict[int, _Part] = field(default_factory=dict)
    stop: str | None = None
    usage: Usage = field(default_factory=Usage)

    def add(self, name: str, data: dict[str, Any]) -> str:
        """Take in one event. Returns text to show."""
        if name in {"contentBlockStart", "contentBlockDelta"}:
            part = self.parts.setdefault(data.get("contentBlockIndex", 0), _Part())
            if tool := (data.get("start") or {}).get("toolUse"):
                part.call_id, part.name = tool["toolUseId"], tool["name"]
            delta = data.get("delta") or {}
            part.args += (delta.get("toolUse") or {}).get("input") or ""
            reasoning = delta.get("reasoningContent") or {}
            part.reasoning += reasoning.get("text") or ""
            part.signature += reasoning.get("signature") or ""
            part.redacted += base64.b64decode(reasoning.get("redactedContent") or "")
            text: str = delta.get("text") or ""
            part.text += text
            return text
        if name == "messageStop":
            self.stop = data.get("stopReason") or "unknown"
        elif name == "metadata":
            usage = data.get("usage") or {}
            self.usage = Usage(
                input_tokens=usage.get("inputTokens") or 0,
                output_tokens=usage.get("outputTokens") or 0,
                cache_read_tokens=usage.get("cacheReadInputTokens") or 0,
                cache_write_tokens=usage.get("cacheWriteInputTokens") or 0,
            )
        return ""

    def completed(self, *, keep_reasoning: bool) -> ProviderCompleted:
        if self.stop is None:
            raise ProviderError("The model's reply ended early. Try again.")
        blocks: list[Block] = []
        called = False
        for _, part in sorted(self.parts.items()):
            if part.call_id is not None:
                args, invalid = parse_tool_args(part.args)
                blocks.append(
                    ToolCallBlock(id=part.call_id, name=part.name, args=args, invalid_json=invalid)
                )
                called = True
            elif part.text:
                blocks.append(TextBlock(text=part.text))
            elif keep_reasoning and (part.signature or part.redacted):
                # Models that do not sign their reasoning do not want it back.
                content: dict[str, Any] = (
                    {"redactedContent": base64.b64encode(part.redacted).decode()}
                    if part.redacted
                    else {"reasoningText": {"text": part.reasoning, "signature": part.signature}}
                )
                data = {"model": self.model, "content": content}
                blocks.append(OpaqueBlock(provider=TAG, data=data))
        stop = _STOP_REASONS.get(self.stop, StopReason.OTHER)
        if stop is StopReason.END and called:
            stop = StopReason.TOOL_USE
        detail = self.stop if stop is StopReason.OTHER else ""
        message = Message(role="assistant", blocks=tuple(blocks))
        return ProviderCompleted(message, stop, self.usage, detail)


def _as_events(result: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """A whole reply in the form of a streamed one."""
    try:
        content = result["output"]["message"]["content"]
    except (KeyError, TypeError) as exc:
        raise ProviderError("Bedrock sent a reply that could not be read.") from exc
    for index, block in enumerate(content):
        delta: dict[str, Any] = {}
        if tool := block.get("toolUse"):
            yield "contentBlockStart", {"contentBlockIndex": index, "start": {"toolUse": tool}}
            delta = {"toolUse": {"input": json.dumps(tool.get("input") or {})}}
        elif reasoning := block.get("reasoningContent"):
            delta = {"reasoningContent": reasoning.get("reasoningText") or reasoning}
        elif "text" in block:
            delta = {"text": block["text"]}
        yield "contentBlockDelta", {"contentBlockIndex": index, "delta": delta}
    yield "messageStop", {"stopReason": result.get("stopReason")}
    yield "metadata", {"usage": result.get("usage")}


async def _chunks(stream: openai.AsyncStream[object]) -> AsyncIterator[bytes]:
    try:
        async for chunk in stream.response.aiter_bytes():
            yield chunk
    except Exception as exc:  # the HTTP library's own error types
        raise ProviderError("The connection to Bedrock was lost. Try again.") from exc


async def read_events(chunks: AsyncIterator[bytes]) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Decode AWS's binary event stream.

    A frame is: total length, header length, checksum of those two, headers, JSON payload,
    checksum of everything before it. All numbers are 4 bytes, big-endian.
    """
    buffer = b""
    async for chunk in chunks:
        buffer += chunk
        while len(buffer) >= 12:
            total = int.from_bytes(buffer[:4], "big")
            header_length = int.from_bytes(buffer[4:8], "big")
            if (
                zlib.crc32(buffer[:8]) != int.from_bytes(buffer[8:12], "big")
                or not 16 + header_length <= total <= _MAX_FRAME
            ):
                raise ProviderError("Bedrock sent a damaged reply. Try again.")
            if len(buffer) < total:
                break
            frame, buffer = buffer[:total], buffer[total:]
            if zlib.crc32(frame[:-4]) != int.from_bytes(frame[-4:], "big"):
                raise ProviderError("Bedrock sent a damaged reply. Try again.")
            headers = _headers(frame[12 : 12 + header_length])
            try:
                data = json.loads(frame[12 + header_length : -4] or b"{}")
            except ValueError as exc:
                raise ProviderError("Bedrock sent a damaged reply. Try again.") from exc
            if headers.get(":message-type", "event") != "event":
                kind = headers.get(":exception-type") or headers.get(":error-code") or "error"
                text = data.get("message") or headers.get(":error-message") or kind
                raise ProviderError(f"Bedrock stopped the reply: {text}")
            yield headers.get(":event-type", ""), data
    if buffer:
        raise ProviderError("The model's reply ended early. Try again.")


_FIXED_SIZES = {0: 0, 1: 0, 2: 1, 3: 2, 4: 4, 5: 8, 8: 8, 9: 16}


def _headers(raw: bytes) -> dict[str, str]:
    """The text headers. Others are skipped, because no event needs them."""
    found: dict[str, str] = {}
    position = 0
    try:
        while position < len(raw):
            name_end = position + 1 + raw[position]
            name = raw[position + 1 : name_end].decode()
            kind = raw[name_end]
            position = name_end + 1
            if kind in _FIXED_SIZES:
                position += _FIXED_SIZES[kind]
                continue
            size = int.from_bytes(raw[position : position + 2], "big")
            value = raw[position + 2 : position + 2 + size]
            position += 2 + size
            if kind == 7:
                found[name] = value.decode()
    except (IndexError, UnicodeDecodeError) as exc:
        raise ProviderError("Bedrock sent a damaged reply. Try again.") from exc
    return found


# --- errors ---


def _message(exc: openai.OpenAIError) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        text = body.get("message") or body.get("Message")
        if isinstance(text, str):
            return text
    return str(exc)


def _error(exc: openai.OpenAIError) -> ProviderError:
    text = _message(exc)
    match exc:
        case openai.AuthenticationError() | openai.PermissionDeniedError():
            text = f"AWS refused the request. The key may have expired or lack access: {text}"
        case openai.NotFoundError():
            text = f"Bedrock could not find that model in this region: {text}"
        case openai.RateLimitError():
            text = f"Bedrock's rate limit was reached: {text}"
        case openai.APITimeoutError():
            text = "Bedrock took too long to answer. Try again."
        case openai.APIConnectionError():
            text = "Could not connect to Bedrock. Check the region and your network."
        case openai.APIError():
            text = f"Bedrock returned an error: {text}"
        case _:
            text = (
                "No Bedrock API key was found, and AWS credentials could not be used. Run "
                "`dalal configure`, set AWS_BEARER_TOKEN_BEDROCK, or install Dalal with "
                f'`--with "openai[bedrock]"` to use an AWS profile. ({text})'
            )
    return ProviderError(text)
