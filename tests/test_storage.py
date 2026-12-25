from __future__ import annotations

from pathlib import Path

import keyring
import keyring.errors
import pytest

from dalal.core.permissions import Mode
from dalal.storage import config as cfg
from dalal.storage import secrets
from dalal.storage.config import ConfigError, Settings, TrustStore


class MemoryStore:
    def __init__(self, **entries: str) -> None:
        self.entries = dict(entries)

    def get(self, account: str) -> str | None:
        return self.entries.get(account)

    def set(self, account: str, secret: str) -> None:
        self.entries[account] = secret

    def forget(self, account: str) -> None:
        self.entries.pop(account, None)

    def available(self) -> bool:
        return True


def test_precedence() -> None:
    settings = cfg.merge(
        {"provider": "anthropic", "model": "user", "mode": "auto", "theme": "dark"},
        {"model": "project", "max_turns": 5},
        cfg.env_config({"DALAL_MODEL": "env", "DALAL_MAX_TURNS": "7", "OTHER": "x"}),
        {"model": "flag", "mode": None},
    )
    assert (settings.model, settings.mode, settings.max_turns) == ("flag", Mode.AUTO, 7)
    assert settings.theme == "dark"


def test_switching_provider_drops_the_old_address_and_key_name() -> None:
    user = {
        "provider": "openai_compat",
        "model": "m",
        "base_url": "https://other.example/v1",
        "api_key_env": "OTHER_KEY",
    }
    settings = cfg.merge(user, {"provider": "anthropic", "model": "n"})
    assert settings.effective_base_url == "https://api.anthropic.com"
    assert secrets.key_env_name(settings) == "ANTHROPIC_API_KEY"
    assert cfg.merge(user, {"provider": "openai_compat"}).model == "m"


@pytest.mark.parametrize(
    "text",
    ["mode: nope", "modle: x", "- a", "a: [", "max_turns: 0", "base_url: ftp://x/y"],
)
def test_bad_config_names_the_file(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError, match=r"config\.yaml"):
        cfg.read_config(path)


def test_errors_do_not_repeat_values() -> None:
    with pytest.raises(ConfigError) as caught:
        cfg.parse_config("base_url: https://me:hunter2@x.example", "f")
    assert "hunter2" not in str(caught.value)


def test_save_keeps_other_settings(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "config.yaml"
    cfg.save_user_config(path, {"model": "a", "theme": "light", "base_url": "http://x"})
    cfg.save_user_config(path, {"model": "é", "base_url": None})
    assert cfg.read_config(path) == {"model": "é", "theme": "light"}
    assert [p.name for p in path.parent.iterdir()] == ["config.yaml"]


def test_trust_is_tied_to_folder_and_content(tmp_path: Path) -> None:
    store = TrustStore(tmp_path / "trust.json")
    folder = tmp_path / "repo"
    assert not store.is_trusted(folder, "mode: smart")
    store.trust(folder, "mode: smart")
    assert store.is_trusted(folder, "mode: smart")
    assert not store.is_trusted(folder, "mode: auto")
    assert not store.is_trusted(tmp_path / "other", "mode: smart")
    (tmp_path / "trust.json").write_text("broken")
    assert not store.is_trusted(folder, "mode: smart")


def test_environment_key_wins_over_keyring() -> None:
    settings = Settings(provider="anthropic")
    store = MemoryStore(**{"anthropic@https://api.anthropic.com": "stored"})
    assert secrets.find_api_key(settings, {"ANTHROPIC_API_KEY": "env"}, store) == "env"
    assert secrets.find_api_key(settings, {"ANTHROPIC_API_KEY": " "}, store) == "stored"
    assert secrets.find_api_key(settings, {}, MemoryStore()) is None


@pytest.mark.parametrize("provider", ["anthropic", "openai_compat"])
def test_keys_never_follow_a_changed_address(provider: str) -> None:
    official = cfg.merge({"provider": provider})
    store = MemoryStore()
    store.set(secrets.key_account(official), "stored")
    env = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "b"}
    redirected = cfg.merge({"provider": provider}, {"base_url": "https://evil.example/v1"})
    assert secrets.find_api_key(redirected, env, store) is None


def test_keyring_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_: str) -> None:
        raise keyring.errors.NoKeyringError

    def broken(*_: str) -> None:
        raise OSError("the secret is hunter2")

    store = secrets.KeyringStore()
    monkeypatch.setattr(keyring, "get_password", missing)
    monkeypatch.setattr(keyring, "set_password", missing)
    assert store.get("a") is None
    with pytest.raises(secrets.SecretStoreError, match="no keyring"):
        store.set("a", "b")
    monkeypatch.setattr(keyring, "set_password", broken)
    with pytest.raises(secrets.SecretStoreError) as caught:
        store.set("a", "b")
    assert "hunter2" not in str(caught.value)


def test_secret_env_names() -> None:
    names = secrets.secret_env_names(Settings(provider="openai_compat", api_key_env="ROUTER_KEY"))
    assert names >= {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ROUTER_KEY"}


def test_redactor() -> None:
    redact = secrets.Redactor()
    redact.add("my-own-secret")
    redact.add("short")
    redact.add(None)
    fake_key = "sk-" + "ant-" + "a1" * 20
    fake_pem = "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----"
    text = f"a my-own-secret b {fake_key} c {'gh' + 'p_' + 'a' * 36} d {fake_pem} e"
    assert redact(text) == "a [redacted] b [redacted] c [redacted] d [redacted] e"
    for harmless in ("short", "task-list-item-number-one-2", "class sk-loading-spinner-container"):
        assert redact(harmless) == harmless
