from __future__ import annotations

import io
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from dalal.cli.commands.configure import configure
from dalal.core.ports import ModelInfo, ProviderError
from dalal.storage import config as cfg
from dalal.storage.secrets import SecretStoreError
from tests.test_cli_render import make_console
from tests.test_storage import MemoryStore


class ListingProvider:
    model = ""

    def __init__(self, models: list[ModelInfo] | None) -> None:
        self._models = models

    async def list_models(self) -> list[ModelInfo]:
        if self._models is None:
            raise ProviderError("offline")
        return self._models

    async def aclose(self) -> None: ...


class NoKeyring(MemoryStore):
    def set(self, account: str, secret: str) -> None:
        raise SecretStoreError("This system has no keyring")


async def run_configure(
    path: Path,
    answers: list[str],
    *,
    models: list[ModelInfo] | None = None,
    store: MemoryStore | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    made: dict[str, Any] = {}
    hidden: list[bool] = []

    def make(kind: str, **options: Any) -> Any:
        made.update(options, kind=kind)
        return ListingProvider(models)

    async def ask(question: str, hide: bool) -> str:
        if "API key" in question:
            hidden.append(hide)
        return answers.pop(0)

    console = make_console()
    await configure(
        console=console,
        ask=ask,
        config_path=path,
        env=env or {},
        store=store or MemoryStore(),
        make_provider=make,
    )
    assert answers == [] and all(hidden)
    assert isinstance(console.file, io.StringIO)
    return cfg.read_config(path), made, console.file.getvalue()


async def test_configure_anthropic(tmp_path: Path) -> None:
    store = MemoryStore()
    models = [ModelInfo("m-one", 1000, 100), ModelInfo("m-two", 2000, 128_000)]
    path = tmp_path / "config.yaml"
    path.write_text("theme: light\nmode: approve\n")
    saved, made, text = await run_configure(
        path, ["x", "1", "the-secret-key", "9", "2"], models=models, store=store
    )
    assert saved == {
        "theme": "light",
        "mode": "approve",
        "provider": "anthropic",
        "model": "m-two",
        "context_window": 2000,
        "max_tokens": 64_000,
    }
    assert store.entries == {"anthropic@https://api.anthropic.com": "the-secret-key"}
    assert made["api_key"] == "the-secret-key"
    assert "the-secret-key" not in text + path.read_text()


async def test_configure_local_server_without_a_key(tmp_path: Path) -> None:
    saved, made, text = await run_configure(
        tmp_path / "c.yaml", ["2", "http://localhost:11434/v1", "", "my-model", "8,192"]
    )
    assert "offline" in text
    assert made["api_key"] is None
    assert saved["base_url"] == "http://localhost:11434/v1"
    assert (saved["model"], saved["context_window"]) == ("my-model", 8192)


async def test_configure_never_writes_the_key_when_there_is_no_keyring(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    saved, _, text = await run_configure(
        path, ["2", "https://x.example/v1", "the-secret-key", "m", ""], store=NoKeyring()
    )
    assert "the-secret-key" not in path.read_text() + text
    assert saved["api_key_env"] == "DALAL_API_KEY" and "Set DALAL_API_KEY" in text


async def test_configure_uses_the_environment_key(tmp_path: Path) -> None:
    _, made, text = await run_configure(
        tmp_path / "c.yaml", ["1", "m", ""], env={"ANTHROPIC_API_KEY": "from-env"}
    )
    assert made["api_key"] == "from-env" and "ANTHROPIC_API_KEY" in text


@pytest.mark.parametrize(("choice", "api"), [("1", "responses"), ("2", "messages"), ("3", "chat")])
async def test_configure_azure(tmp_path: Path, choice: str, api: str) -> None:
    store = MemoryStore()
    pasted = "r.openai.azure.com/openai/deployments/d?api-version=1"
    saved, made, _ = await run_configure(
        tmp_path / "c.yaml",
        ["3", " ", "ftp://x", pasted, choice, "the-secret-key", "my-deployment", ""],
        store=store,
    )
    assert saved["base_url"] == "https://r.openai.azure.com/openai/deployments/d"
    assert (saved["provider"], saved["api"], saved["model"]) == ("azure", api, "my-deployment")
    assert made["api"] == api
    assert store.entries == {"azure@https://r.openai.azure.com": "the-secret-key"}


async def test_configure_bedrock(tmp_path: Path) -> None:
    saved, made, _ = await run_configure(
        tmp_path / "c.yaml",
        ["4", "nowhere", "", "", "1", ""],
        models=[ModelInfo("global.x")],
        env={"AWS_REGION": "eu-west-1"},
    )
    assert saved["base_url"] == "https://bedrock-runtime.eu-west-1.amazonaws.com"
    assert saved["model"] == "global.x" and "api" not in saved and made["api_key"] is None
