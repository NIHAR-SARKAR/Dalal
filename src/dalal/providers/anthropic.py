"""Anthropic Messages API adapter."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import anthropic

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

PROVIDER = "anthropic"
BASE_URL = "https://api.anthropic.com"
DEFAULT_MAX_TOKENS = 32_000
_CALL_ID = re.compile(r"[A-Za-z0-9_-]+")

_STOP_REASONS = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
    "model_context_window_exceeded": StopReason.CONTEXT_FULL,
}


class AnthropicProvider:
    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        base_url: str = BASE_URL,
        max_tokens: int | None = None,
        service: str = "Anthropic",
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self.model = model
        self._max_tokens = max_tokens or DEFAULT_MAX_TOKENS
        # Proxies and compatible servers may reject newer request fields.
        self._first_party = base_url.rstrip("/") == BASE_URL
        self._caching = self._first_party or service == "Azure"
        self._service = service
        self._tag = PROVIDER if service == "Anthropic" else service.lower()
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key, base_url=base_url)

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
            "max_tokens": self._max_tokens,
            "system": system,
            "messages": to_anthropic(messages, self._tag),
        }
        if tools:
            request["tools"] = [self._tool(tool) for tool in tools]
            if not allow_tools:
                request["tool_choice"] = {"type": "none"}
        if self._caching:
            request["cache_control"] = {"type": "ephemeral"}

        raw_args: dict[int, str] = {}
        try:
            async with self._client.messages.stream(**request) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield ProviderTextDelta(event.text)
                    elif (
                        event.type == "content_block_delta"
                        and event.delta.type == "input_json_delta"
                    ):
                        raw_args[event.index] = (
                            raw_args.get(event.index, "") + event.delta.partial_json
                        )
                final = await stream.get_final_message()
        except anthropic.APIError as exc:
            raise _error(exc, self._service) from exc
        except ValueError as exc:
            # The SDK gives up on tool arguments it cannot parse at all.
            raise ProviderError("The model sent a malformed tool call. Try again.") from exc

        blocks = [
            _from_anthropic(b, raw_args.get(i), self._tag) for i, b in enumerate(final.content)
        ]
        stop = _STOP_REASONS.get(final.stop_reason or "", StopReason.OTHER)
        if stop is StopReason.END and any(isinstance(b, ToolCallBlock) for b in blocks):
            stop = StopReason.OTHER
        detail = ""
        if final.stop_details is not None:
            parts = (final.stop_details.category, final.stop_details.explanation)
            detail = ": ".join(p for p in parts if p)
        elif stop is StopReason.OTHER:
            detail = final.stop_reason or ""
        usage = final.usage
        yield ProviderCompleted(
            Message(role="assistant", blocks=tuple(blocks)),
            stop,
            Usage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_input_tokens or 0,
                cache_write_tokens=usage.cache_creation_input_tokens or 0,
            ),
            detail,
        )

    async def list_models(self) -> list[ModelInfo]:
        try:
            return [
                ModelInfo(m.id, m.max_input_tokens, m.max_tokens)
                async for m in self._client.models.list()
            ]
        except anthropic.APIError as exc:
            raise _error(exc, self._service) from exc

    async def aclose(self) -> None:
        await self._client.close()

    def _tool(self, spec: ToolSpec) -> dict[str, Any]:
        tool: dict[str, Any] = {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema,
        }
        if self._first_party:
            # Arguments then arrive unchecked, which is why parse_tool_args is strict.
            tool["eager_input_streaming"] = True
        return tool


def to_anthropic(messages: list[Message], tag: str = PROVIDER) -> list[dict[str, Any]]:
    converted = []
    for message in messages:
        content = [c for b in message.blocks if (c := _to_block(b, tag)) is not None]
        if content:
            converted.append({"role": message.role, "content": content})
    return converted


def _to_block(block: Block, tag: str) -> dict[str, Any] | None:
    match block:
        case TextBlock():
            return {"type": "text", "text": block.text} if block.text else None
        case ToolCallBlock():
            return {
                "type": "tool_use",
                "id": safe_call_id(block.id, _CALL_ID),
                "name": block.name,
                "input": replay_args(block),
            }
        case ToolResultBlock():
            return {
                "type": "tool_result",
                "tool_use_id": safe_call_id(block.call_id, _CALL_ID),
                "content": block.content or "(empty)",
                "is_error": block.is_error,
            }
        case OpaqueBlock():
            return dict(block.data) if block.provider == tag else None


def _from_anthropic(block: Any, raw_args: str | None, tag: str) -> Block:
    if block.type == "text":
        return TextBlock(text=block.text)
    if block.type == "tool_use":
        if raw_args is None:
            return ToolCallBlock(id=block.id, name=block.name, args=dict(block.input))
        args, invalid = parse_tool_args(raw_args)
        return ToolCallBlock(id=block.id, name=block.name, args=args, invalid_json=invalid)
    # Thinking blocks are signed: the API needs them back exactly as sent.
    return OpaqueBlock(provider=tag, data=json.loads(json.dumps(block.to_dict())))


def _error(exc: anthropic.APIError, service: str) -> ProviderError:
    match exc:
        case anthropic.AuthenticationError():
            text = f"{service} rejected the API key. Run `dalal configure` to set a new one."
        case anthropic.PermissionDeniedError():
            text = f"This API key may not do that: {exc.message}"
        case anthropic.NotFoundError():
            text = f"{service} could not find that model or address: {exc.message}"
        case anthropic.RateLimitError():
            text = f"{service}'s rate limit was reached. Wait a moment and try again."
        case anthropic.APITimeoutError():
            text = f"{service} took too long to answer. Try again."
        case anthropic.APIConnectionError():
            text = f"Could not connect to {service}. Check your network."
        case _:
            text = f"{service} returned an error: {exc.message}"
    return ProviderError(text)
