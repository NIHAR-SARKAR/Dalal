"""Adapter for OpenAI Chat Completions and servers that imitate it."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import openai

from dalal.core.messages import (
    Block,
    Message,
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
    ProviderRefused,
    ProviderTextDelta,
    StopReason,
    ToolSpec,
)
from dalal.providers.common import parse_tool_args, replay_args

BASE_URL = "https://api.openai.com/v1"

_STOP_REASONS = {
    "stop": StopReason.END,
    "tool_calls": StopReason.TOOL_USE,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}


@dataclass
class _PartialCall:
    id: str
    name: str = ""
    args: str = ""


class OpenAICompatProvider:
    def __init__(
        self,
        model: str,
        api_key: str | None,
        *,
        base_url: str = BASE_URL,
        max_tokens: int | None = None,
        client: openai.AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self._max_tokens = max_tokens
        self._first_party = base_url.rstrip("/") == BASE_URL
        # Local servers need no key, but the SDK insists on one.
        self._client = client or openai.AsyncOpenAI(
            api_key=api_key or "not-needed", base_url=base_url
        )

    async def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        request: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai(system, messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]
            if not allow_tools:
                request["tool_choice"] = "none"
        if self._max_tokens:
            # OpenAI replaced max_tokens; most compatible servers only know the old name.
            name = "max_completion_tokens" if self._first_party else "max_tokens"
            request[name] = self._max_tokens

        text: list[str] = []
        refusal: list[str] = []
        calls: list[_PartialCall] = []
        slots: dict[int, _PartialCall] = {}
        finish: str | None = None
        usage = Usage()
        try:
            async with await self._client.chat.completions.create(**request) as stream:
                async for chunk in stream:
                    if chunk.usage is not None:
                        usage = _usage(chunk.usage)
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish = choice.finish_reason or finish
                    delta = choice.delta
                    if delta is None:
                        continue
                    if said := _text(delta.content):
                        text.append(said)
                        yield ProviderTextDelta(said)
                    if delta.refusal:
                        refusal.append(delta.refusal)
                    for part in delta.tool_calls or ():
                        call = slots.get(part.index)
                        # Some servers give every call index 0 and only change the id.
                        if call is None or (part.id and part.id != call.id and call.name):
                            call = _PartialCall(part.id or f"call_{uuid.uuid4().hex}")
                            slots[part.index] = call
                            calls.append(call)
                        if part.function is not None:
                            call.name += part.function.name or ""
                            call.args += part.function.arguments or ""
        except openai.APIError as exc:
            raise api_error(exc) from exc
        except ValueError as exc:
            raise ProviderError("The server sent a reply that could not be read.") from exc

        if finish is None:
            raise ProviderError("The model's reply ended early. Try again.")
        blocks: list[Block] = [TextBlock(text="".join(text))] if text else []
        used: set[str] = set()
        for call in calls:
            if call.id in used:
                call.id = f"call_{uuid.uuid4().hex}"
            used.add(call.id)
            args, invalid = parse_tool_args(call.args)
            blocks.append(
                ToolCallBlock(id=call.id, name=call.name, args=args, invalid_json=invalid)
            )
        stop = _STOP_REASONS.get(finish, StopReason.OTHER)
        if stop is StopReason.END and calls:
            stop = StopReason.TOOL_USE  # several servers say "stop" here
        if refusal and not calls:
            stop = StopReason.REFUSAL
        detail = "".join(refusal) or (finish if stop is StopReason.OTHER else "")
        yield ProviderCompleted(
            Message(role="assistant", blocks=tuple(blocks)), stop, usage, detail
        )

    async def list_models(self) -> list[ModelInfo]:
        try:
            return [ModelInfo(m.id) async for m in self._client.models.list()]
        except openai.APIError as exc:
            raise api_error(exc) from exc

    async def aclose(self) -> None:
        await self._client.close()


def to_openai(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        for block in message.blocks:
            if isinstance(block, ToolResultBlock):
                content = f"Error: {block.content}" if block.is_error else block.content
                converted.append(
                    {"role": "tool", "tool_call_id": block.call_id, "content": content}
                )
        entry: dict[str, Any] = {"role": message.role}
        if message.text and message.role == "user" and converted[-1]["role"] == "tool":
            # The answer to the results was cut off. Mistral insists that there is one.
            converted.append({"role": "assistant", "content": "(I was interrupted.)"})
        if message.text:
            entry["content"] = message.text
        if message.tool_calls:
            entry.setdefault("content", None)
            entry["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(replay_args(call))},
                }
                for call in message.tool_calls
            ]
        if len(entry) > 1:
            converted.append(entry)
    return converted


def _text(content: Any) -> str:
    """Mistral's models send a list of parts, not a string, when they refer to a tool result."""
    if isinstance(content, list):
        parts = (part.get("text") for part in content if isinstance(part, dict))
        return "".join(part for part in parts if isinstance(part, str))
    return content or ""


def _usage(usage: Any) -> Usage:
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens or 0) if details is not None else 0
    return Usage(
        input_tokens=max(0, (usage.prompt_tokens or 0) - cached),
        output_tokens=usage.completion_tokens or 0,
        cache_read_tokens=cached,
    )


def api_error(exc: openai.APIError) -> ProviderError:
    if "content_filter" in f"{exc.code} {exc.body}":
        return ProviderRefused(
            "The filter of the model's service stopped this. It takes something in this chat for "
            "an attack or for forbidden content."
        )
    match exc:
        case openai.AuthenticationError():
            text = "The server rejected the API key. Run `dalal configure` to set a new one."
        case openai.PermissionDeniedError():
            text = f"This API key may not do that: {exc.message}"
        case openai.NotFoundError():
            text = f"The server could not find that model or address: {exc.message}"
        case openai.RateLimitError():
            text = f"The server's rate limit or quota was reached: {exc.message}"
        case openai.APITimeoutError():
            text = "The server took too long to answer. Try again."
        case openai.APIConnectionError():
            text = "Could not connect to the server. Check base_url and your network."
        case _:
            text = f"The server returned an error: {exc.message}"
    return ProviderError(text)
