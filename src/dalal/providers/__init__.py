"""Model providers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future
from typing import Protocol

from dalal.core.messages import Message
from dalal.core.ports import ModelInfo, Provider, ProviderEvent, ToolSpec
from dalal.loading import finished, in_background

_KINDS = ("anthropic", "openai_compat", "azure", "bedrock")


class ModelProvider(Provider, Protocol):
    """What the adapters offer beyond the core contract."""

    model: str

    async def list_models(self) -> list[ModelInfo]: ...

    async def aclose(self) -> None: ...


class _Deferred:
    """Stands in for a provider until its library is loaded, which can take seconds."""

    def __init__(self, model: str, build: Callable[[], ModelProvider]) -> None:
        self.model = model
        self._build = build
        self._built: Future[ModelProvider] | None = None

    def prepare(self) -> Future[ModelProvider]:
        if self._built is None:
            self._built = in_background(self._build)
        return self._built

    async def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        provider = await finished(self.prepare())
        events = provider.stream(system, messages, tools, allow_tools=allow_tools)
        try:
            async for event in events:
                yield event
        finally:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()

    async def list_models(self) -> list[ModelInfo]:
        return await (await finished(self.prepare())).list_models()

    async def aclose(self) -> None:
        # One that is still loading has made no connections.
        if self._built is not None and self._built.done() and self._built.exception() is None:
            await self._built.result().aclose()


def prepare(provider: ModelProvider) -> None:
    """Start loading what a provider needs, before the first message does."""
    if isinstance(provider, _Deferred):
        provider.prepare()


def create_provider(
    kind: str,
    *,
    model: str,
    api_key: str | None,
    base_url: str,
    max_tokens: int | None = None,
    api: str | None = None,
) -> ModelProvider:
    """`api` picks between the APIs that one server offers. None means the usual one."""
    if kind not in _KINDS:
        raise ValueError(f"unknown provider: {kind}")
    return _Deferred(
        model,
        lambda: build_provider(
            kind, model=model, api_key=api_key, base_url=base_url, max_tokens=max_tokens, api=api
        ),
    )


def build_provider(
    kind: str,
    *,
    model: str,
    api_key: str | None,
    base_url: str,
    max_tokens: int | None,
    api: str | None,
) -> ModelProvider:
    if kind == "anthropic":
        from dalal.providers.anthropic import AnthropicProvider

        return AnthropicProvider(model, api_key or "", base_url=base_url, max_tokens=max_tokens)
    if kind == "openai_compat":
        from dalal.providers.openai_compat import BASE_URL, OpenAICompatProvider

        # OpenAI's own newest models use tools only through the Responses API.
        if (api or ("responses" if base_url == BASE_URL else "chat")) == "responses":
            from dalal.providers.openai_responses import OpenAIResponsesProvider

            return OpenAIResponsesProvider(model, api_key, base_url=base_url, max_tokens=max_tokens)

        return OpenAICompatProvider(model, api_key, base_url=base_url, max_tokens=max_tokens)
    if kind == "azure":
        from dalal.providers.azure import create_azure

        return create_azure(model, api_key, base_url=base_url, max_tokens=max_tokens, api=api)
    from dalal.providers.bedrock import BedrockProvider

    return BedrockProvider(model, api_key, base_url=base_url, max_tokens=max_tokens)
