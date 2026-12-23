"""Slow libraries load in the background, and only when they are needed."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from typing import Any

import pytest

from dalal import providers
from dalal.core.messages import Message
from dalal.core.ports import ProviderError
from dalal.loading import finished, in_background
from tests.fakes import FakeProvider, reply


def test_starting_does_not_load_them() -> None:
    code = (
        "import sys, dalal.cli.app; "
        "print([m for m in ('mcp', 'mcp_types', 'anthropic', 'openai', 'keyring', 'markdown_it')"
        " if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


class Built(FakeProvider):
    model = "m"
    shut = False

    async def list_models(self) -> list[Any]:
        return []

    async def aclose(self) -> None:
        self.shut = True


async def test_a_provider_is_built_once_and_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[Built] = []
    threads: list[str] = []

    def build(kind: str, **options: Any) -> Built:
        threads.append(threading.current_thread().name)
        made.append(Built([reply("hi")]))
        return made[-1]

    monkeypatch.setattr(providers, "build_provider", build)
    provider = providers.create_provider("anthropic", model="m", api_key="k", base_url="u")
    assert provider.model == "m" and made == []
    await provider.aclose()  # never used, so there is nothing to close
    providers.prepare(provider)
    events = [e async for e in provider.stream("s", [Message.user("x")], [])]
    assert await provider.list_models() == [] and events
    assert threads == ["dalal-loading"]
    await provider.aclose()
    assert made[0].shut
    with pytest.raises(ValueError, match="unknown provider"):
        providers.create_provider("nope", model="m", api_key="k", base_url="u")


async def test_a_failure_while_building_reaches_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(kind: str, **options: Any) -> Built:
        raise ProviderError("sign in first")

    monkeypatch.setattr(providers, "build_provider", build)
    provider = providers.create_provider("bedrock", model="m", api_key=None, base_url="u")
    for _ in range(2):
        with pytest.raises(ProviderError, match="sign in"):
            await provider.list_models()
    await provider.aclose()


async def test_giving_up_waiting_does_not_stop_the_work() -> None:
    go = threading.Event()
    future = in_background(lambda: go.wait(5))
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(finished(future), 0.05)
    go.set()
    assert await finished(future) is True
