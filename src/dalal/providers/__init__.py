"""Model providers."""

from __future__ import annotations

from typing import Protocol

from dalal.core.ports import ModelInfo, Provider


class ModelProvider(Provider, Protocol):
    """What the adapters offer beyond the core contract."""

    model: str

    async def list_models(self) -> list[ModelInfo]: ...

    async def aclose(self) -> None: ...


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
    # Imported on demand: each SDK takes a noticeable time to load.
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
    if kind == "bedrock":
        from dalal.providers.bedrock import BedrockProvider

        return BedrockProvider(model, api_key, base_url=base_url, max_tokens=max_tokens)
    raise ValueError(f"unknown provider: {kind}")
