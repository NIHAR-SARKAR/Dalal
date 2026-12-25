"""Keeps a typed key: in the system's keyring, or in a file if the user agrees.

Also asks for the keyring's password, where no desktop does."""

from __future__ import annotations

import asyncio

from dalal.cli.commands.setup import Setup
from dalal.cli.prompts import Cancelled, confirm
from dalal.storage.config import Settings
from dalal.storage.secrets import SecretStoreError, key_account
from dalal.storage.unlock import Keyring, keyring_state, open_keyring

_TRIES = 3


async def keep_key(setup: Setup, settings: Settings, key: str) -> bool:
    """False if the key is only known until Dalal closes."""
    return await keep_secret(setup, key_account(settings), key)


async def keep_secret(setup: Setup, account: str, key: str) -> bool:
    """The same for any secret, under the name `account`."""
    file = setup.key_file
    await open_keyring_for(setup, account, create=True)
    try:
        setup.store.set(account, key)
        if setup.keys_in_file:
            _say_saved(setup)
        return True
    except SecretStoreError as exc:
        if setup.store.available():  # otherwise the question for the key said so
            setup.note(f"{exc}.", "warning")
    if not file.exists() and not await _agrees_to_file(setup):
        return False
    try:
        file.set(account, key)
    except SecretStoreError as exc:
        setup.note(f"{exc}.", "error", setup.glyphs.cross)
        return False
    _say_saved(setup)
    return True


async def _agrees_to_file(setup: Setup) -> bool:
    try:
        return await confirm(
            setup.prompts,
            "Save the key in a file?",
            help=f"{setup.key_file.path}. Only your account can read it, but it is not encrypted.",
        )
    except Cancelled:
        return False


def _say_saved(setup: Setup) -> None:
    setup.note(f"Key saved in {setup.key_file.path}", "primary", setup.glyphs.tick)


async def open_system_keyring(setup: Setup, settings: Settings, *, create: bool) -> None:
    """Unlock it, and with `create` also set it up. Esc goes on without it.

    Not needed if this model's key is in the file.
    """
    await open_keyring_for(setup, key_account(settings), create=create)


async def open_keyring_for(setup: Setup, account: str, *, create: bool) -> None:
    if setup.keys_in_file or setup.key_file.has(account):
        return
    state = await asyncio.to_thread(keyring_state)
    try:
        if state is Keyring.LOCKED:
            await _unlock(setup)
        elif state is Keyring.NEW and create:
            await _create(setup)
    except Cancelled:
        setup.note("The keyring stays locked for now.", "warning")


async def _unlock(setup: Setup) -> None:
    for _ in range(_TRIES):
        password = await setup.prompts.text(
            "Keyring password",
            help="It opens the API keys saved on this computer. Asked once after each restart.",
            hidden=True,
            check=_not_empty,
        )
        with setup.busy("Opening the keyring"):
            opened = await asyncio.to_thread(open_keyring, password)
        if opened:
            return
        setup.note("That did not open the keyring.", "error", setup.glyphs.cross)


async def _create(setup: Setup) -> None:
    setup.note("This system's keyring keeps your API keys encrypted. It needs a password first.")
    password = await setup.prompts.text(
        "New keyring password",
        help="You type it once after each restart. If you forget it, enter your API keys again.",
        hidden=True,
        check=_not_empty,
    )
    await setup.prompts.text(
        "The same password again",
        hidden=True,
        check=lambda again: None if again == password else "The two are not the same.",
    )
    with setup.busy("Creating the keyring"):
        opened = await asyncio.to_thread(open_keyring, password)
    if not opened:
        setup.note("The keyring could not be created.", "error", setup.glyphs.cross)


def _not_empty(answer: str) -> str | None:
    return None if answer else "Enter a password."
