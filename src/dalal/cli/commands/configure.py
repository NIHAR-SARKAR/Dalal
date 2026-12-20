"""`dalal configure`: choose a provider, store a key and pick a model."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from rich.console import Console

from dalal.core.ports import ModelInfo, ProviderError
from dalal.providers import ModelProvider
from dalal.storage.config import DEFAULT_BASE_URLS, merge, read_config, save_user_config
from dalal.storage.secrets import (
    SecretStore,
    SecretStoreError,
    find_api_key,
    key_account,
    key_env_name,
)

AskText = Callable[[str, bool], Awaitable[str]]
"""Asks a question. The second argument hides what is typed."""
MakeProvider = Callable[..., ModelProvider]

_CHOICES = {"1": "anthropic", "2": "openai_compat"}
_SHOWN = 30
_MAX_TOKENS = 64_000


async def configure(
    *,
    console: Console,
    ask: AskText,
    config_path: Path,
    env: Mapping[str, str],
    store: SecretStore,
    make_provider: MakeProvider,
) -> None:
    current = merge(read_config(config_path))
    console.print("Provider:\n  1. Anthropic\n  2. OpenAI or a compatible server", markup=False)
    provider = await _choose(ask, "Choose 1 or 2: ", _CHOICES)

    base_url: str | None = None
    if provider == "openai_compat":
        default = DEFAULT_BASE_URLS[provider]
        base_url = (await ask(f"Server address [{default}]: ", False)).strip() or None
    changes: dict[str, Any] = {"provider": provider, "base_url": base_url, "api_key_env": None}
    settings = merge(changes)  # also validates the address

    api_key = await _get_key(console, ask, changes, env, store)
    settings = merge(changes)
    client = make_provider(
        provider, model="", api_key=api_key, base_url=settings.effective_base_url
    )
    models: list[ModelInfo] = []
    try:
        models = await client.list_models()
    except ProviderError as exc:
        console.print(f"Could not list models: {exc}", style="warning", markup=False)
    finally:
        await client.aclose()

    model = await _choose_model(console, ask, models)
    changes |= {
        "model": model.id,
        "context_window": model.context_window,
        "max_tokens": min(model.max_output_tokens, _MAX_TOKENS)
        if model.max_output_tokens
        else None,
        "mode": str(current.mode),
    }
    if model.context_window is None:
        answer = await _number(ask, "Context window in tokens, if you know it [skip]: ")
        changes["context_window"] = answer
    save_user_config(config_path, changes)
    console.print(f"Saved {config_path}", style="primary", markup=False)


async def _get_key(
    console: Console,
    ask: AskText,
    changes: dict[str, Any],
    env: Mapping[str, str],
    store: SecretStore,
) -> str | None:
    settings = merge(changes)
    name = key_env_name(settings)
    if name and env.get(name, "").strip():
        console.print(f"Using the key in {name}.", style="muted", markup=False)
        return env[name].strip()

    try:
        existing = find_api_key(settings, env, store)
    except SecretStoreError as exc:
        console.print(str(exc), style="warning", markup=False)
        existing = None
    hint = "keep the stored key" if existing else "none"
    typed = (await ask(f"API key (hidden) [{hint}]: ", True)).strip()
    if not typed:
        return existing
    try:
        store.set(key_account(settings), typed)
        console.print("Stored the key in the system keyring.", style="muted")
    except SecretStoreError as exc:
        # Never fall back to writing the key to a file.
        if name is None:
            name = "DALAL_API_KEY"
            changes["api_key_env"] = name
        console.print(
            f"{exc}, so the key was not saved. Set {name} before you start dalal.",
            style="warning",
            markup=False,
        )
    return typed


async def _choose(ask: AskText, question: str, choices: Mapping[str, str]) -> str:
    while True:
        answer = (await ask(question, False)).strip().lower()
        if answer in choices:
            return choices[answer]


async def _choose_model(console: Console, ask: AskText, models: list[ModelInfo]) -> ModelInfo:
    for number, model in enumerate(models[:_SHOWN], 1):
        console.print(f"  {number}. {model.id}", markup=False, highlight=False)
    if len(models) > _SHOWN:
        console.print(f"  and {len(models) - _SHOWN} more; type the id", style="muted")
    question = "Model number or id: " if models else "Model id: "
    while True:
        answer = (await ask(question, False)).strip()
        if answer.isdecimal() and 1 <= int(answer) <= min(len(models), _SHOWN):
            return models[int(answer) - 1]
        if answer and not answer.isdecimal():
            return next((m for m in models if m.id == answer), ModelInfo(answer))


async def _number(ask: AskText, question: str) -> int | None:
    while True:
        answer = (await ask(question, False)).strip().replace(",", "").replace("_", "")
        if not answer:
            return None
        if answer.isdecimal() and int(answer) > 0:
            return int(answer)
