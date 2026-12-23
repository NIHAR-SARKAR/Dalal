"""Adapter for OpenAI's Responses API, which its newest models need for tools."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import openai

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
from dalal.providers.common import parse_tool_args, replay_args
from dalal.providers.openai_compat import BASE_URL, api_error

_INCOMPLETE = {
    "max_output_tokens": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}


class OpenAIResponsesProvider:
    def __init__(
        self,
        model: str,
        api_key: str | None,
        *,
        base_url: str = BASE_URL,
        max_tokens: int | None = None,
        tag: str = "openai",
        client: openai.AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self._max_tokens = max_tokens
        self._tag = tag
        """Marks reasoning blocks, which only the service that made them can read."""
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
            "instructions": system,
            "input": to_responses(messages, self._tag),
            "stream": True,
            # Keep the conversation here, not on the server. Reasoning then comes back
            # encrypted, to be sent again with the next request.
            "store": False,
        }
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                    # Strict mode accepts only some schemas, and MCP servers send any.
                    "strict": False,
                }
                for t in tools
            ]
            if not allow_tools:
                request["tool_choice"] = "none"
        if self._max_tokens:
            request["max_output_tokens"] = self._max_tokens

        final: Any = None
        try:
            async with await self._client.responses.create(**request) as stream:
                async for event in stream:
                    if event.type == "response.output_text.delta":
                        yield ProviderTextDelta(event.delta)
                    elif event.type in {
                        "response.completed",
                        "response.incomplete",
                        "response.failed",
                    }:
                        final = event.response
                    elif event.type == "error":
                        raise ProviderError(f"The server returned an error: {event.message}")
        except openai.APIError as exc:
            raise api_error(exc) from exc
        except ValueError as exc:
            raise ProviderError("The server sent a reply that could not be read.") from exc

        if final is None:
            raise ProviderError("The model's reply ended early. Try again.")
        if final.status == "failed":
            reason = final.error.message if final.error is not None else "no reason given"
            raise ProviderError(f"The server returned an error: {reason}")

        blocks: list[Block] = []
        refusal: list[str] = []
        for item in final.output:
            if item.type == "message":
                for part in item.content:
                    if part.type == "output_text" and part.text:
                        blocks.append(TextBlock(text=part.text))
                    elif part.type == "refusal":
                        refusal.append(part.refusal)
            elif item.type == "function_call":
                args, invalid = parse_tool_args(item.arguments)
                blocks.append(
                    ToolCallBlock(id=item.call_id, name=item.name, args=args, invalid_json=invalid)
                )
            elif item.type == "reasoning" and item.encrypted_content:
                data = json.loads(json.dumps(item.to_dict()))
                data.pop("status", None)  # describes the reply; not accepted as input
                blocks.append(OpaqueBlock(provider=self._tag, data=data))

        called = any(isinstance(b, ToolCallBlock) for b in blocks)
        stop, detail = StopReason.TOOL_USE if called else StopReason.END, ""
        if final.status != "completed":
            reason = final.incomplete_details.reason if final.incomplete_details else None
            stop = _INCOMPLETE.get(reason or "", StopReason.OTHER)
            detail = (reason or str(final.status)) if stop is StopReason.OTHER else ""
        elif refusal and not called:
            stop, detail = StopReason.REFUSAL, "".join(refusal)
        yield ProviderCompleted(
            Message(role="assistant", blocks=tuple(blocks)), stop, _usage(final.usage), detail
        )

    async def list_models(self) -> list[ModelInfo]:
        try:
            return [ModelInfo(m.id) async for m in self._client.models.list()]
        except openai.APIError as exc:
            raise api_error(exc) from exc

    async def aclose(self) -> None:
        await self._client.close()


def to_responses(messages: list[Message], tag: str = "openai") -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for message in messages:
        for block in message.blocks:
            match block:
                case TextBlock():
                    if block.text:
                        items.append({"role": message.role, "content": block.text})
                case ToolCallBlock():
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": block.id,
                            "name": block.name,
                            "arguments": json.dumps(replay_args(block)),
                        }
                    )
                case ToolResultBlock():
                    output = f"Error: {block.content}" if block.is_error else block.content
                    items.append(
                        {
                            "type": "function_call_output",
                            "call_id": block.call_id,
                            "output": output,
                        }
                    )
                case OpaqueBlock():
                    if block.provider == tag:
                        items.append(dict(block.data))
    return items


def _usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    details = usage.input_tokens_details
    cached = (details.cached_tokens or 0) if details is not None else 0
    return Usage(
        input_tokens=max(0, (usage.input_tokens or 0) - cached),
        output_tokens=usage.output_tokens or 0,
        cache_read_tokens=cached,
    )
