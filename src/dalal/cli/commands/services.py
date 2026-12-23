"""The services that setup offers by name. Most speak OpenAI's API at their own address."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from dalal.storage.config import BUILTIN_PROVIDERS, PROVIDERS, Settings


@dataclass(frozen=True)
class Service:
    name: str
    hint: str
    provider: str
    base_url: str | None = None
    """Its fixed address. None means the provider's own, or one that has to be asked for."""
    key_env: str | None = None
    local: bool = False
    """Runs on the user's computer: no key, and the port may differ."""


def _compatible(
    name: str, hint: str, url: str, key_env: str | None = None, *, local: bool = False
) -> Service:
    return Service(name, hint, "openai_compat", url, key_env, local)


CUSTOM = Service("Another server", "any OpenAI-compatible address", "openai_compat")

_SERVICES = (
    Service("Anthropic", "Claude models", "anthropic"),
    _compatible("OpenAI", "GPT models", "https://api.openai.com/v1"),
    Service("Azure", "GPT, Claude, Mistral, Grok and others you deployed", "azure"),
    Service("Amazon Bedrock", "Claude, Nova, Llama and others on AWS", "bedrock"),
    _compatible(
        "Google Gemini",
        "Gemini models, with an AI Studio key",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY",
    ),
    _compatible(
        "OpenRouter",
        "hundreds of models with one key",
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
    ),
    _compatible("Mistral", "Mistral models", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    _compatible("DeepSeek", "DeepSeek models", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    _compatible("xAI", "Grok models", "https://api.x.ai/v1", "XAI_API_KEY"),
    _compatible("Groq", "open models, very fast", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    _compatible("Together AI", "open models", "https://api.together.xyz/v1", "TOGETHER_API_KEY"),
    _compatible("Hugging Face", "open models", "https://router.huggingface.co/v1", "HF_TOKEN"),
    _compatible("Ollama", "models on this computer", "http://localhost:11434/v1", local=True),
    _compatible("LM Studio", "models on this computer", "http://localhost:1234/v1", local=True),
)


def services() -> list[Service]:
    added = [
        Service(name, "from a plugin", name) for name in PROVIDERS if name not in BUILTIN_PROVIDERS
    ]
    return [*_SERVICES, *added, CUSTOM]


def current_service(settings: Settings) -> Service | None:
    """The service that the settings point at."""
    if settings.provider is None:
        return None
    address = settings.effective_base_url
    same = [s for s in services() if s.provider == settings.provider]
    return next((s for s in same if s.base_url in (None, address) and s is not CUSTOM), CUSTOM)


def service_name(settings: Settings) -> str:
    """What to call it on screen: a name people know, or else the server's address."""
    service = current_service(settings)
    if service is None:
        return "no provider"
    if service is CUSTOM:
        return urlsplit(settings.effective_base_url).netloc
    return service.name
