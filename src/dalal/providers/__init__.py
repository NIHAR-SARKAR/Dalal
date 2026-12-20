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
    kind: str, *, model: str, api_key: str | None, base_url: str, max_tokens: int | None = None
) -> ModelProvider:
    # Imported on demand: each SDK takes a noticeable time to load.
    if kind == "anthropic":
        from dalal.providers.anthropic import AnthropicProvider

        return AnthropicProvider(model, api_key or "", base_url=base_url, max_tokens=max_tokens)
    if kind == "openai_compat":
        from dalal.providers.openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(model, api_key, base_url=base_url, max_tokens=max_tokens)
    raise ValueError(f"unknown provider: {kind}")
