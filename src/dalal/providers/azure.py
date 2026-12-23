"""Microsoft Azure: Azure OpenAI, Azure AI Foundry and Azure AI (Cognitive) Services.

One resource serves three kinds of model over three APIs. The name of a deployment does not say
which kind it is, so the `api` setting does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import urlsplit, urlunsplit

from dalal.core.messages import Message
from dalal.core.ports import ModelInfo, ProviderError, ProviderEvent, ToolSpec
from dalal.providers import ModelProvider

TAG = "azure"
# Whatever people paste from the portal, these start the part that depends on the API.
_API_PATHS = ("/openai", "/anthropic", "/api/projects", "/models")


def endpoint(base_url: str, api: str) -> str:
    """The address of one API, from any address the Azure portal shows for a resource."""
    parts = urlsplit(base_url)
    path = parts.path.rstrip("/")
    for marker in _API_PATHS:
        position = f"{path}/".find(f"{marker}/")
        if position >= 0:
            path = path[:position]
    path += "/anthropic" if api == "messages" else "/openai/v1"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def create_azure(
    model: str, api_key: str | None, *, base_url: str, max_tokens: int | None, api: str | None
) -> ModelProvider:
    api = api or "responses"
    address = endpoint(base_url, api)
    inner: ModelProvider
    if api == "messages":
        from anthropic import AsyncAnthropicFoundry

        from dalal.providers.anthropic import AnthropicProvider

        inner = AnthropicProvider(
            model,
            api_key or "",
            base_url=address,
            max_tokens=max_tokens,
            service="Azure",
            client=AsyncAnthropicFoundry(api_key=api_key or "not-needed", base_url=address),
        )
    elif api == "chat":
        from dalal.providers.openai_compat import OpenAICompatProvider

        inner = OpenAICompatProvider(model, api_key, base_url=address, max_tokens=max_tokens)
    else:
        from dalal.providers.openai_responses import OpenAIResponsesProvider

        inner = OpenAIResponsesProvider(
            model, api_key, base_url=address, max_tokens=max_tokens, tag=TAG
        )
    return AzureProvider(inner)


class AzureProvider:
    def __init__(self, inner: ModelProvider) -> None:
        self.model = inner.model
        self._inner = inner

    def stream(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        allow_tools: bool = True,
    ) -> AsyncIterator[ProviderEvent]:
        return self._inner.stream(system, messages, tools, allow_tools=allow_tools)

    async def list_models(self) -> list[ModelInfo]:
        # A key gives no access to the list of deployments, which is what `model` must name.
        raise ProviderError("Azure does not list deployments. Copy the name from the portal.")

    async def aclose(self) -> None:
        await self._inner.aclose()
