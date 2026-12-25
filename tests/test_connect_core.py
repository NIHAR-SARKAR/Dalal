"""The parts of Dalal Connect that no chat app is needed for."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from dalal.connect.access import Access, RateLimit, talk_key
from dalal.connect.commands import Commands
from dalal.connect.config import NAMES, ConnectSettings
from dalal.connect.media import INBOX, SendFile, fetch_all, safe_name, write_stream
from dalal.connect.models import (
    Address,
    Capability,
    ConnectError,
    InboundMessage,
    MessageAttachment,
    SetupError,
    action_command,
)
from dalal.connect.packages import PACKAGES, install, install_command
from dalal.connect.registry import adapter_class
from dalal.connect.store import ConnectStore, Refused, Talk
from dalal.connect.text import split, split_plain, to_html, to_plain, to_whatsapp, utf8, utf16
from dalal.core.permissions import Mode
from dalal.core.ports import ToolInputError
from tests.connect_rig import OWNER, STRANGER, settings_with

ME = Address("telegram", "bot", "5", "", OWNER)


# --- settings ---


def test_nobody_is_allowed_at_first() -> None:
    settings = ConnectSettings()
    assert settings.active() == []
    assert all(settings.channel(name).allowed_users == [] for name in NAMES)


@pytest.mark.parametrize(
    ("channel", "problem"),
    [
        ({"telegram": {"allowed_users": ["@alice"]}}, "number"),
        ({"telegram": {"permission_mode": "admin"}}, "terminal"),
        ({"telegram": {"user_modes": {"1": "admin"}}}, "terminal"),
        ({"telegram": {"token": "123:secret"}}, "Extra"),
        ({"whatsapp": {"bridge_url": "http://example.com"}}, "https"),
        ({"line": {"allowed_users": ["bob"]}}, "LINE ids"),
        ({"irc": {"channels": ["dalal"]}}, "channel such as"),
        ({"irc": {"nickname": "a b"}}, "nickname"),
        ({"irc": {"nickname": "bot\r\nQUIT"}}, "nickname"),
        ({"irc": {"username": "a b"}}, "username"),
        ({"whatsapp": {"api_version": "v23.0/../x"}}, "api_version"),
    ],
)
def test_wrong_settings_say_what_is_wrong(channel: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        ConnectSettings.model_validate({"channels": channel})


def test_ids_may_be_written_as_numbers() -> None:
    channels = {"telegram": {"allowed_users": [12]}, "whatsapp": {"allowed_users": ["+49 170 12"]}}
    settings = ConnectSettings.model_validate({"channels": channels})
    assert settings.channel("telegram").allowed_users == ["12"]
    assert settings.channel("whatsapp").allowed_users == ["4917012"]


# --- text ---


@pytest.mark.parametrize("limit", [60, 200])
def test_parts_fit_and_code_stays_code(limit: int) -> None:
    code = "\n".join(f"line {n} = {n}" for n in range(60))
    parts = split(f"Before\n```python\n{code}\n```\nAfter {'word ' * 80}", limit)
    assert all(len(part) <= limit for part in parts)
    assert all(part.count("```") % 2 == 0 for part in parts)
    joined = "\n".join(parts)
    assert all(f"line {n} = {n}" in joined for n in range(60))
    assert joined.count("word") == 80


def test_sizes_are_those_of_the_app() -> None:
    assert (utf16("😀"), utf8("😀")) == (2, 4)
    assert all(utf8(part) <= 50 for part in split("😀" * 100, 50, utf8))
    assert split("\n", 10) == []


def test_a_question_is_cut_without_losing_a_character() -> None:
    text = "rm  -rf\t'a  b'\n\n" + "x" * 90 + "\n  end"
    parts = split_plain(text, 30)
    assert all(len(p) <= 30 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_formats() -> None:
    text = "# Title\n**bold** <b> `a<b*c*` [site](https://x.org/?a=1&b=2)\n```py\nif a < b:\n```"
    shown = to_html(text)
    assert "<b>Title</b>" in shown and "<b>bold</b> &lt;b&gt;" in shown
    assert "<code>a&lt;b*c*</code>" in shown and "<pre>if a &lt; b:</pre>" in shown
    assert '<a href="https://x.org/?a=1&amp;b=2">site</a>' in shown
    assert to_whatsapp("**b** `x**y**`") == "*b* `x**y**`"
    assert to_plain(text).startswith("Title\nbold <b> a<b*c* site (https://x.org")


# --- who may do what ---


def message(user: str = OWNER, **fields: Any) -> InboundMessage:
    given = {"channel": "telegram", "account_id": "b", "user_id": user, "chat_id": user}
    return InboundMessage.model_validate({**given, "message_id": "1", **fields})


def test_only_listed_people_and_groups() -> None:
    access = Access(settings_with(allowed_groups=["-5"]))
    assert access.problem(message()) is None
    assert access.problem(message(STRANGER)) == "the user is not allowed"
    assert access.problem(message(STRANGER, username=OWNER)) is not None
    assert access.problem(message("")) is not None
    assert access.problem(message(chat_id="-5", is_group=True)) is None
    assert access.problem(message(chat_id="-6", is_group=True)) == "the group is not allowed"
    assert Access(settings_with(enabled=False)).problem(message()) is not None


def test_places_of_discord_and_irc() -> None:
    channels = {
        "discord": {"enabled": True, "allowed_users": ["77777"], "allowed_guilds": [88888]},
        "irc": {"enabled": True, "allowed_users": ["Ann"], "channels": ["#Team"]},
    }
    access = Access(ConnectSettings.model_validate({"channels": channels}))
    there = message("77777", channel="discord", is_group=True, metadata={"guild_id": "88888"})
    assert access.problem(there) is None
    there.metadata["guild_id"] = "99999"
    assert access.problem(there) is not None
    assert access.problem(message("ann", channel="irc", is_group=True, chat_id="#team")) is None
    assert access.problem(message("ann", channel="irc", is_group=True, chat_id="#else")) is not None


def test_a_mode_is_never_looser_than_allowed() -> None:
    access = Access(settings_with(user_modes={OWNER: "auto"}, permission_mode="approve"))
    assert access.mode(ME, "") is Mode.AUTO and access.mode(ME, "chat") is Mode.CHAT
    other = Address("telegram", "bot", "5", "", "1002")
    assert (
        access.mode(other, "auto") is Mode.APPROVE and access.mode(other, "admin") is Mode.APPROVE
    )


def test_commands_of_one_user() -> None:
    access = Access(settings_with(user_commands={OWNER: ["status"]}))
    assert access.may_use(ME, "status") and access.may_use(ME, "reject")
    assert not access.may_use(ME, "model")


def test_scopes_keep_people_apart() -> None:
    a = Address("telegram", "b", "chat", "t1", "ann")
    b = Address("telegram", "b", "chat", "t1", "bob")
    elsewhere = Address("telegram", "b", "chat", "t2", "ann")
    assert talk_key(a, "user_chat") not in (
        talk_key(b, "user_chat"),
        talk_key(elsewhere, "user_chat"),
    )
    assert talk_key(a, "chat") == talk_key(b, "chat") == talk_key(elsewhere, "chat")
    assert talk_key(a, "thread") == talk_key(b, "thread") != talk_key(elsewhere, "thread")
    assert talk_key(a, "user") == talk_key(elsewhere, "user") != talk_key(b, "user")


def test_rate_limit() -> None:
    now = [0.0]
    limit = RateLimit(2, 10, lambda: now[0])
    assert [limit.allows("a") for _ in range(3)] == [True, True, False]
    assert limit.allows("b")
    now[0] = 11
    assert limit.allows("a")


# --- commands and buttons ---


def test_reading_commands() -> None:
    assert Commands.read("/Task@my_bot add x\ny", "/") == ("task", "add x\ny")
    assert Commands.read("!help", "!") == ("help", "")
    assert Commands.read("/etc/hosts is broken", "/") is None
    assert Commands.read("help", "/") is None


def test_buttons_can_only_answer_questions() -> None:
    assert action_command("approve:0123abcd", "/") == "/approve 0123abcd"
    for data in ("new:0123abcd", "approve:0123abcd\n/new", "approve:../x", "/approve 0123abcd"):
        assert action_command(data, "/") is None


# --- storage ---


def test_store(tmp_path: Path) -> None:
    store = ConnectStore(tmp_path / "c.db")
    assert store.claim("m", 1) and not store.claim("m", 2)
    store.save_talk("k", Talk("s1"), 1)
    store.save_talk("k", Talk("s2", "chat", "p"), 2)
    again = ConnectStore(tmp_path / "c.db")
    assert again.talk("k") == Talk("s2", "chat", "p") and again.chats("k") == ["s2", "s1"]
    assert again.chats("other") == [] and not again.claim("m", 3)
    store.link_task("t", ME)
    store.told("t", "r")
    assert store.tasks() == {"t": (ME, "r")}
    for n in range(60):
        store.refuse(Refused("irc", str(n), "x", "", "no", n))
    assert len(store.refused()) == 50 and store.refused()[0].user == "59"


def test_one_gateway_at_a_time(tmp_path: Path) -> None:
    store = ConnectStore(tmp_path / "c.db")
    assert store.begin("a", {}, 100) and not store.begin("b", {}, 105)
    store.order("restart irc")
    assert store.beat("a", {"n": 1}, 106) == ["restart irc"] and store.beat("a", {}, 107) == []
    assert store.begin("b", {}, 200)  # the first one was silent for too long
    assert store.beat("a", {}, 201) is None


# --- files ---


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("../../.dalal/config.yaml", "config.yaml"),
        ("C:\\x\\con.txt", "_con.txt"),
        ("..", "file"),
        ("a\nb?.txt", "a_b_.txt"),
    ],
)
def test_names_lead_nowhere(name: str, safe: str) -> None:
    assert safe_name(name) == safe


async def test_attachments_are_saved_or_refused(tmp_path: Path) -> None:
    async def chunks(size: int) -> Any:
        for _ in range(size):
            yield b"x" * 10

    def file(name: str, size: int, said: int | None = None) -> MessageAttachment:
        return MessageAttachment(
            kind="document",
            name=name,
            size=said,
            fetch=lambda p: write_stream(chunks(size), p, 100),
        )

    good, big, liar = file("a.txt", 5), file("b.txt", 1, 999), file("c.txt", 50, 5)
    problems = await fetch_all(message(attachments=[good, big, liar]), tmp_path, 100)
    assert good.path is not None and good.path.read_bytes() == b"x" * 50
    assert big.path is None and liar.path is None and len(problems) == 2
    saved = sorted(p.name for p in (tmp_path / INBOX).iterdir())
    assert len(saved) == 2 and saved[0] == ".gitignore"


async def test_send_file_stays_in_the_folder(tmp_path: Path) -> None:
    sent: list[Path] = []

    async def send(path: Path, caption: str) -> None:
        sent.append(path)

    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "r.txt").write_text("r")
    (tmp_path / "secret.txt").write_text("s")
    tool = SendFile(folder, send)
    assert not (await tool.check("send_file", {"path": "r.txt"})).outside_paths
    assert not (await tool.call("send_file", {"path": "r.txt"})).is_error and len(sent) == 1
    assert (await tool.check("send_file", {"path": "../secret.txt"})).outside_paths
    with pytest.raises(ToolInputError, match="outside"):
        await tool.call("send_file", {"path": "../secret.txt"})
    with pytest.raises(ToolInputError, match="no file"):
        await tool.check("send_file", {"path": "nope"})


# --- every adapter keeps the contract ---


@pytest.mark.parametrize("name", NAMES)
def test_adapters(name: str) -> None:
    kind = adapter_class(name)
    assert kind.name == name and not getattr(kind, "__abstractmethods__", None)
    with pytest.raises(ConnectError, match="Unknown chat app"):
        adapter_class("fax")
    assert Capability.TEXT in Capability


def test_packages_are_those_of_the_extras() -> None:
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    extras = tomllib.loads(text)["project"]["optional-dependencies"]
    for name in NAMES:
        wanted = extras["connect"] if extras[name] == ["dalal-agent[connect]"] else extras[name]
        assert list(PACKAGES[name]) == wanted


def test_installing_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    given: dict[str, Any] = {}
    code = 0

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        given.update(options, command=command)
        return subprocess.CompletedProcess(command, code, "", "no network")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("UV_INDEX_X_PASSWORD", "x")
    monkeypatch.setattr(shutil, "which", lambda name: "uv")
    install("telegram")
    assert given["command"][:5] == ["uv", "pip", "install", "--python", sys.executable]
    assert given["cwd"] == sys.prefix  # a project cannot choose where packages come from
    assert "ANTHROPIC_API_KEY" not in given["env"] and "UV_INDEX_X_PASSWORD" in given["env"]
    code = 1
    with pytest.raises(SetupError, match="no network"):
        install("telegram")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert install_command("telegram") is None


def test_the_documented_settings_are_real() -> None:
    folder = Path(__file__).parents[1] / "docs" / "connect"
    text = (folder / "configuration.md").read_text(encoding="utf-8")
    shown = yaml.safe_load(text.split("```yaml\n")[1].split("```")[0])["connect"]
    settings = ConnectSettings.model_validate(shown)
    assert settings.active() == ["telegram"] and list(shown["channels"]) == list(NAMES)
    usual = ConnectSettings()
    assert (settings.defaults, settings.webhook) == (usual.defaults, usual.webhook)
    for name in NAMES:  # apart from who and where, it shows the usual values
        given, normal = settings.channel(name).model_dump(), usual.channel(name).model_dump()
        different = {key for key in given if given[key] != normal[key]}
        assert different <= {"enabled", "allowed_users", "allowed_groups", "allowed_guilds"} | {
            "server",
            "channels",
        }
    for page in folder.glob("*.md"):
        for link in re.findall(r"\]\(([^)#]+\.md)", page.read_text(encoding="utf-8")):
            assert (page.parent / link).exists(), f"{page.name}: {link}"
