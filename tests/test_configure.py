"""`dalal configure`, with scripted answers."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from dalal.cli.commands import configure as steps
from dalal.cli.commands.servers import add_server, remove_server
from dalal.cli.commands.services import CUSTOM, current_service, services
from dalal.cli.commands.settings import configure
from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled
from dalal.cli.theme import DARK, UNICODE
from dalal.core.messages import Message
from dalal.core.ports import ModelInfo, ProviderCompleted, ProviderError, ProviderEvent, StopReason
from dalal.storage import config as cfg
from dalal.storage.config import merge
from dalal.storage.secrets import (
    SecretStoreError,
    SessionKeys,
    find_api_key,
)
from tests.fakes import ScriptedPrompts
from tests.test_cli_render import make_console, output
from tests.test_storage import MemoryStore

SERVER = str(Path(__file__).with_name("mcp_server.py"))


class NoKeyring(MemoryStore):
    def set(self, account: str, secret: str) -> None:
        raise SecretStoreError("This system has no keyring")

    def available(self) -> bool:
        return False


class Rig:
    def __init__(
        self,
        path: Path,
        *answers: Any,
        models: list[ModelInfo] | None = None,
        store: Any = None,
        env: Mapping[str, str] | None = None,
        failure: str = "",
        **saved: Any,
    ) -> None:
        self.path = path / "config.yaml"
        if saved:
            cfg.save_user_config(self.path, saved)
        self.prompts = ScriptedPrompts(*answers)
        self.store: Any = store or MemoryStore()
        self.models, self.failure = models, failure
        self.made: list[dict[str, Any]] = []
        self.tested: list[str] = []
        self.console = make_console(width=200)
        self.setup = Setup(
            self.console, DARK, UNICODE, self.prompts, False, self.path, env or {}, self.store, self
        )

    def __call__(self, kind: str, **options: Any) -> Any:
        self.made.append({"kind": kind, **options})
        return _Client(self, options["model"])

    async def choose_model(self) -> dict[str, Any]:
        await steps.choose_model(self.setup)
        return self.saved()

    def saved(self) -> dict[str, Any]:
        assert self.prompts.answers == []
        return cfg.read_config(self.path)

    @property
    def text(self) -> str:
        return output(self.console)


class _Client:
    def __init__(self, rig: Rig, model: str) -> None:
        self._rig, self.model = rig, model

    async def list_models(self) -> list[ModelInfo]:
        if self._rig.models is None:
            raise ProviderError("offline")
        return self._rig.models

    async def stream(self, *_: Any, **__: Any) -> AsyncIterator[ProviderEvent]:
        self._rig.tested.append(self.model)
        if self._rig.failure:
            raise ProviderError(self._rig.failure)
        yield ProviderCompleted(Message(role="assistant", blocks=()), StopReason.END)

    async def aclose(self) -> None: ...


# --- models ---


async def test_anthropic(tmp_path: Path) -> None:
    models = [ModelInfo("m-one", 1000, 100), ModelInfo("m-two", 2000, 128_000)]
    rig = Rig(
        tmp_path,
        *("Anthropic", "", "the-secret-key", "m-two", "Yes"),
        models=models,
        theme="light",
        mode="approve",
    )
    assert await rig.choose_model() == {
        "theme": "light",
        "mode": "approve",
        "provider": "anthropic",
        "model": "m-two",
        "context_window": 2000,
        "max_tokens": 64_000,
        "profiles": {
            "Anthropic": {
                "provider": "anthropic",
                "model": "m-two",
                "context_window": 2000,
                "max_tokens": 64_000,
            }
        },
    }
    assert rig.prompts.refused == ["This service needs a key."]
    assert rig.store.entries == {"anthropic@https://api.anthropic.com": "the-secret-key"}
    assert rig.made[0]["api_key"] == "the-secret-key" and rig.tested == ["m-two"]
    assert "the-secret-key" not in rig.text + rig.path.read_text()


async def test_named_service(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        *("OpenRouter", "vendor/any", "128k", "No"),
        models=[ModelInfo("vendor/listed")],
        env={"OPENROUTER_API_KEY": "from-env", "OPENAI_API_KEY": "not-this"},
    )
    saved = await rig.choose_model()
    assert saved["base_url"] == "https://openrouter.ai/api/v1"
    assert saved["api_key_env"] == "OPENROUTER_API_KEY" and rig.made[0]["api_key"] == "from-env"
    assert (saved["model"], saved["context_window"]) == ("vendor/any", 128_000)
    assert rig.tested == [] and "Using the API key in OPENROUTER_API_KEY" in rig.text


async def test_local_server_needs_no_key(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "Ollama", "localhost:9/v1", "", "my-model", "x", "8,192", "No")
    saved = await rig.choose_model()
    assert "offline" in rig.text and rig.made[0]["api_key"] is None
    assert saved["base_url"] == "http://localhost:9/v1"
    assert (saved["model"], saved["context_window"]) == ("my-model", 8192)
    assert len(rig.prompts.refused) == 2


async def test_changing_the_model_keeps_the_rest(tmp_path: Path) -> None:
    """Enter all the way through keeps what was there."""
    before: dict[str, Any] = {
        "provider": "azure",
        "base_url": "https://r.openai.azure.com",
        "api": "chat",
        "model": "deployed",
        "context_window": 5000,
        "mode": "smart",
    }
    store = MemoryStore(**{"azure@https://r.openai.azure.com": "stored"})
    rig = Rig(tmp_path, None, "", None, "", "", "", "Yes", "", store=store, **before)
    saved = await rig.choose_model()
    assert saved.pop("profiles") == {"Azure": {k: v for k, v in before.items() if k != "mode"}}
    assert saved == before
    assert rig.made[-1]["api_key"] == "stored" and rig.made[-1]["api"] == "chat"


@pytest.mark.parametrize(
    ("kind", "api"), [("OpenAI", "responses"), ("Claude", "messages"), ("Any other", "chat")]
)
async def test_azure(tmp_path: Path, kind: str, api: str) -> None:
    pasted = "r.openai.azure.com/openai/deployments/d?api-version=1"
    rig = Rig(tmp_path, "Azure", "", "ftp://x", pasted, kind, "the-secret-key", "mine", "", "Yes")
    saved = await rig.choose_model()
    assert saved["base_url"] == "https://r.openai.azure.com/openai/deployments/d"
    assert (saved["provider"], saved["api"], saved["model"]) == ("azure", api, "mine")
    assert rig.made[-1]["api"] == api and len(rig.prompts.refused) == 2
    assert rig.store.entries == {"azure@https://r.openai.azure.com": "the-secret-key"}


async def test_bedrock(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        *("Amazon Bedrock", "nowhere", "eu-south-2", "", "global.x", "", "Yes"),
        models=[ModelInfo("global.x")],
        env={"AWS_REGION": "ap-east-1"},
    )
    saved = await rig.choose_model()
    assert rig.prompts.offered[1][0] == "ap-east-1"
    assert saved["base_url"] == "https://bedrock-runtime.eu-south-2.amazonaws.com"
    assert saved["model"] == "global.x" and "api" not in saved and rig.made[0]["api_key"] is None


async def test_without_a_keyring_the_key_is_not_written_unasked(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        *("Another server", "https://x.example/v1", "the-secret-key", "No", "m", "", "No"),
        store=NoKeyring(),
    )
    saved = await rig.choose_model()
    assert "the-secret-key" not in rig.path.read_text() + rig.text
    assert saved["api_key_env"] == "DALAL_API_KEY" and "DALAL_API_KEY" in rig.text
    assert "works only until you leave Dalal" in rig.text


@pytest.mark.parametrize("store", [NoKeyring(), MemoryStore()])
async def test_a_missing_key_is_asked_for(tmp_path: Path, store: MemoryStore) -> None:
    keys = SessionKeys(store)
    settings = merge({"provider": "anthropic", "model": "m"})
    offer = ["No"] if isinstance(store, NoKeyring) else []
    rig = Rig(tmp_path, "", "the-secret-key", *offer, store=keys)
    await steps.ask_missing_key(rig.setup, settings)  # an empty answer is not accepted
    assert find_api_key(settings, {}, keys) == "the-secret-key"
    assert "the-secret-key" not in rig.text and not rig.path.exists()
    assert ("ANTHROPIC_API_KEY" in rig.text) is isinstance(store, NoKeyring)


async def test_failed_test_message(tmp_path: Path) -> None:
    start = ("Anthropic", "the-secret-key", "m", "", "Yes")
    broken: dict[str, Any] = {"failure": "no tools: the-secret-key", "models": [ModelInfo("m")]}
    rig = Rig(tmp_path, *start, "No", **broken)
    with pytest.raises(Cancelled):
        await rig.choose_model()
    assert "no tools: [redacted]" in rig.text and not rig.path.exists()
    assert (await Rig(tmp_path, *start, "Yes", **broken).choose_model())["model"] == "m"


def test_services_are_usable_and_recognised() -> None:
    names = [s.name for s in services()]
    assert len(names) == len(set(names))
    for service in services():
        address = service.base_url or "https://r.openai.azure.com"
        if service.provider == "bedrock":
            address = "https://bedrock-runtime.us-east-1.amazonaws.com"
        elif service.provider == "anthropic":
            address = "https://api.anthropic.com"
        elif service is CUSTOM:
            address = "https://unknown.example/v1"
        settings = cfg.merge({"provider": service.provider, "base_url": address})
        settings.check_provider()
        assert current_service(settings) == service


# --- the menu, MCP servers and chat settings ---


async def test_settings_are_saved_together(tmp_path: Path) -> None:
    rig = Rig(
        tmp_path,
        *(("When to ask first", "auto"), ("Colours", "light")),
        *("Model and provider", Cancelled),  # Esc in a question goes back, and nothing is lost
        *(("Token use", "low"), ("Animations", "off"), ("Steps in one turn", "60"), "Done"),
        mode="smart",
    )
    await configure(rig.setup)
    assert rig.saved() == {
        "mode": "auto",
        "theme": "light",
        "tokens": "low",
        "animations": False,
        "max_turns": 60,
    }
    assert "anything your account can" in rig.text
    assert "Saved. 60 steps in one turn, low token use, auto mode" in rig.text


async def test_ctrl_c_saves_nothing(tmp_path: Path) -> None:
    rig = Rig(tmp_path, ("Colours", "light"), Cancelled)
    await configure(rig.setup)
    assert rig.saved() == {} and "Nothing was changed" in rig.text


async def test_add_toggle_and_remove_a_server(tmp_path: Path) -> None:
    command = f'"{sys.executable}" "{SERVER}" stdio'
    rig = Rig(
        tmp_path,
        *("Add or remove", "Add an MCP server"),
        *("A command on this computer", "bad__name", "calc"),
        *('"open', command, "not-a-name", "SOME_TOKEN", "0", "30", "No"),
        *("Add or remove", "Remove an MCP server", "calc", "No"),
        *(("calc", "off"), ("docs", "off"), "Done"),
        env={"SOME_TOKEN": "the-secret-value"},
        extensions={"docs": {"type": "http", "url": "https://a/mcp"}},
    )
    await configure(rig.setup)
    servers = rig.saved()["extensions"]
    assert servers["calc"] == {
        "type": "stdio",
        "command": sys.executable,
        "args": [SERVER, "stdio"],
        "env": {"SOME_TOKEN": "${SOME_TOKEN}"},
        "timeout": 30.0,
        "trusted": False,
        "enabled": False,
    }
    assert servers["docs"]["enabled"] is False and len(rig.prompts.refused) == 4
    assert "calc works. It has 5 tools." in rig.text and "add, " in rig.text
    assert "the-secret-value" not in rig.text + rig.path.read_text()


async def test_a_server_that_fails(tmp_path: Path) -> None:
    def rig(*after: Any) -> Rig:
        return Rig(
            tmp_path,
            *("A remote address", "web", "http://127.0.0.1:9/mcp"),
            *("Yes, a bearer token", "WEB_TOKEN", "5", "No"),
            *after,
        )

    dropped = rig("Forget it")
    with pytest.raises(Cancelled):
        await add_server(dropped.setup)
    assert dropped.saved() == {} and "WEB_TOKEN is not set" in dropped.text
    kept = rig("Save it anyway")
    await add_server(kept.setup)
    text = yaml.safe_dump(kept.saved())
    assert "Bearer ${WEB_TOKEN}" in text


async def test_removing_the_last_server(tmp_path: Path) -> None:
    server = {"type": "http", "url": "https://a/mcp"}
    rig = Rig(tmp_path, "docs", "Yes", extensions={"docs": server})
    await remove_server(rig.setup)
    assert rig.saved() == {}


# --- saved models ---


async def test_saved_models(tmp_path: Path) -> None:
    """The model from before is kept, names are suggested, and one can be switched and dropped."""
    first: dict[str, Any] = {"provider": "anthropic", "model": "old", "context_window": 9}
    store = MemoryStore(**{"anthropic@https://api.anthropic.com": "k"})
    rig = Rig(
        tmp_path,
        *("Model and provider", "Ollama", "", "small", "", "No", ""),
        *("Model and provider", "Ollama", "", "large", "", "No", ""),
        *("Model and provider", "Ollama", "", "third", "", "No", "Anthropic", "No", "Mine"),
        *("Saved models", "Anthropic"),
        *("Saved models", "Forget one of these", "Ollama", "Yes"),
        "Done",
        store=store,
        **first,
    )
    await configure(rig.setup)
    saved = rig.saved()
    assert list(saved["profiles"]) == ["Anthropic", "Ollama large", "Mine"]
    assert saved["profiles"]["Mine"]["model"] == "third"
    # Nothing of Ollama is left behind, or its address would get the other key.
    assert {k: v for k, v in saved.items() if k != "profiles"} == first


async def test_a_project_cannot_add_saved_models(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    assert cfg.read_profiles(config) == {}
    cfg.save_user_config(config, {"profiles": {"mine": {"provider": "anthropic", "model": "m"}}})
    assert list(cfg.read_profiles(config)) == ["mine"]
    with pytest.raises(cfg.ConfigError):
        cfg.parse_config("profiles: {x: {provider: anthropic, api_key: secret}}", "file")
