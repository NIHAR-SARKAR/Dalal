from __future__ import annotations

import io
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from dalal.cli import app as app_module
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


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cfg, "user_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(app_module, "KeyringStore", MemoryStore)
    for name in ("ANTHROPIC_API_KEY", "DALAL_MODEL", "DALAL_PROVIDER", "DALAL_MODE"):
        monkeypatch.delenv(name, raising=False)
    folder = tmp_path / "project"
    (folder / ".dalal").mkdir(parents=True)
    monkeypatch.chdir(folder)
    return folder


def test_info_ignores_untrusted_project_settings(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "the-secret-key")
    cfg.save_user_config(cfg.user_config_dir() / "config.yaml", {"provider": "anthropic"})
    content = "mode: auto\n"
    (home / cfg.PROJECT_CONFIG).write_text(content)
    before = CliRunner().invoke(app_module.app, ["info"])
    assert before.exit_code == 0
    assert "not trusted" in before.output and "smart" in before.output
    assert "found" in before.output and "the-secret-key" not in before.output
    cfg.TrustStore(cfg.user_config_dir() / "trust.json").trust(home, content)
    assert "auto" in CliRunner().invoke(app_module.app, ["info"]).output


def test_errors_are_short_and_exit_2(home: Path) -> None:
    config = cfg.user_config_dir() / "config.yaml"
    config.parent.mkdir()
    config.write_text("mode: nope")
    broken = CliRunner().invoke(app_module.app, ["info"])
    assert broken.exit_code == 2 and "config.yaml" in broken.output
    for args in ([], ["configure"]):
        piped = CliRunner().invoke(app_module.app, args)
        assert piped.exit_code == 2 and "terminal" in piped.output


@pytest.mark.parametrize(("answer", "used"), [("y", True), ("", False), ("n", False)])
async def test_project_settings_need_consent(
    home: Path, monkeypatch: pytest.MonkeyPatch, answer: str, used: bool
) -> None:
    (home / cfg.PROJECT_CONFIG).write_text("model: theirs\n")
    questions = 0

    async def ask(question: str, hidden: bool = False) -> str:
        nonlocal questions
        questions += 1
        return answer

    monkeypatch.setattr(app_module, "_ask", ask)
    console = make_console()
    expected = {"model": "theirs"} if used else {}
    assert await app_module._project_settings(console, home) == expected
    assert await app_module._project_settings(console, home) == expected
    assert questions == (1 if used else 2)  # consent is remembered, refusal is not
